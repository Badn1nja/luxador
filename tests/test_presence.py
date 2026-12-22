"""ROOM > PRESENCE > ZONE tracker, and controller-conflict guard."""

from datetime import datetime, timedelta

from lantern.ha_bridge import classify_context
from lantern.echo import EchoStore
from lantern.parser import load_room_yaml
from lantern.presence import PresenceTracker

ROOM_YAML = """
room: test
presence:
  sensors: [binary_sensor.room_motion]
  clear_delay_seconds: 60
  zones:
    desk:
      presence: [binary_sensor.desk_zone]
      signals:
        laptop: { entity: sensor.laptop_watts, above: 20 }
    sofa:
      presence: binary_sensor.sofa_zone
      signals:
        tv: { entity: media_player.tv, states: [playing] }
bulbs:
  lamp: light.lamp
rules:
  - "lamp :: state(working) :: 70% :: sun"
  - "lamp :: any :: 30% :: sun"
"""


def _states(desk=False, sofa=False, motion=False, tv="off", watts=65):
    on = lambda b: {"state": "on" if b else "off"}
    return {
        "binary_sensor.desk_zone": on(desk),
        "binary_sensor.sofa_zone": on(sofa),
        "binary_sensor.room_motion": on(motion),
        "media_player.tv": {"state": tv},
        "sensor.laptop_watts": {"state": str(watts)},
    }


def test_zone_config_shorthand_and_signals_parse():
    cfg = load_room_yaml(ROOM_YAML)
    assert cfg.presence.zones["sofa"].presence == ["binary_sensor.sofa_zone"]
    lap = cfg.presence.zones["desk"].signals[0]
    assert lap.entity == "sensor.laptop_watts" and lap.above == 20
    assert cfg.rules[0].condition.kind == "state" and cfg.rules[0].condition.state_name == "working"


def test_signature_settles_and_clear_delay_holds():
    cfg = load_room_yaml(ROOM_YAML)
    tr = PresenceTracker(settle_seconds=30)
    t0 = datetime(2026, 11, 26, 14, 0)

    u = tr.update(cfg, _states(), t0)
    assert u.snapshot.signature == "" and u.snapshot.live_signature == "desk.laptop"

    # Sit at the desk with the laptop busy: pattern only commits after settling
    u = tr.update(cfg, _states(desk=True), t0 + timedelta(seconds=5))
    assert u.snapshot.live_signature == "desk+desk.laptop"
    assert u.snapshot.signature == ""
    u = tr.update(cfg, _states(desk=True), t0 + timedelta(seconds=40))
    assert u.snapshot.signature == "desk+desk.laptop"
    assert u.closed_episode is not None and u.closed_episode[0] == ""
    # the new episode is dated from when the pattern began, not when it settled
    assert u.snapshot.signature_since == t0 + timedelta(seconds=5)

    # Radar drops for 20s: zone is held by clear delay, so no flicker in the signature
    u = tr.update(cfg, _states(desk=False), t0 + timedelta(seconds=60))
    assert u.snapshot.zones["desk"].held and u.snapshot.occupied
    assert u.snapshot.live_signature == "desk+desk.laptop"


def test_unavailable_signal_is_reported_not_faked():
    cfg = load_room_yaml(ROOM_YAML)
    u = PresenceTracker().update(cfg, _states(desk=True, watts="unavailable"), datetime(2026, 11, 26, 9, 0))
    lap = next(s for s in u.snapshot.signals if s.name == "laptop")
    assert not lap.available and not lap.active


def test_a_room_that_still_lists_a_network_device_keeps_loading():
    old = ROOM_YAML.replace("{ entity: sensor.laptop_watts, above: 20 }", '{ source: opnsense, host: "AA:BB", active_kbps: 40 }')
    assert load_room_yaml(old).presence.zones["desk"].signals == []


def test_controller_conflicts_are_classified_and_flagged(tmp_path):
    assert classify_context({"user_id": "u1"})[0] == "user"
    assert classify_context({"parent_id": "p1"})[0] == "automation"
    assert classify_context({})[0] == "integration"

    store = EchoStore(tmp_path / "t.db")
    store.record_foreign_write("light.lamp", "automation", "a", 50, 100, room="test")
    store.record_foreign_write("light.lamp", "automation", "a", 100, 40, room="test")
    store.record_foreign_write("light.other", "user", "u", 50, 60, room="test")
    lights = {l["entity_id"]: l for l in store.contested_lights("test")}
    assert lights["light.lamp"]["fighting"] is True
    assert lights["light.other"]["fighting"] is False