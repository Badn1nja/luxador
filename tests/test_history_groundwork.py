"""History you can learn from: every dim is kept, with who made it, and a person's changes keep their context."""

import asyncio
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lantern import datalab as d
from lantern import main as lux_main
from lantern.echo import EchoStore
from lantern.ha_bridge import HABridge, classify_context
from lantern.models import BrightnessBreakdown, ColorOutput, RoleEvaluation

CFG = Path(__file__).resolve().parent.parent / "lantern" / "src" / "config"
T0 = datetime(2026, 12, 1, 18, tzinfo=timezone.utc)
AL_CONTEXT = {"id": "01kabcdefg:al:x1y2:ntrvl:00", "parent_id": None, "user_id": None}


def _light(bri, minutes=0, state="on", ctx=None, **attrs):
    """A light that was switched on at T0 and has only had its attributes change since."""
    return {"entity_id": "light.a", "state": state, "attributes": {**({"brightness": bri} if bri else {}), **attrs},
            "last_changed": T0.isoformat(), "last_updated": (T0 + timedelta(minutes=minutes)).isoformat(),
            "context": ctx or {"id": "x", "parent_id": None, "user_id": None}}


def _event(old, new):
    return {"entity_id": "light.a", "old_state": old, "new_state": new}


@pytest.fixture
def client(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    (cfg / "rooms").mkdir(parents=True)
    for f in ("schemas.yaml", "rooms/lounge.yaml"):
        (cfg / f).write_text((CFG / f).read_text(encoding="utf-8"), encoding="utf-8")
    text = (CFG / "settings.yaml").read_text(encoding="utf-8")
    for a, b in (('latitude: ""', "latitude: 51.5"), ('longitude: ""', "longitude: -0.12"), ('time_zone: ""', 'time_zone: "Europe/London"')):
        text = text.replace(a, b)
    (cfg / "settings.yaml").write_text(text, encoding="utf-8")
    monkeypatch.setattr(lux_main, "CONFIG_DIR", cfg)
    monkeypatch.setenv("LANTERN_DB_PATH", str(tmp_path / "l.db"))
    with TestClient(lux_main.app) as c:
        yield c


def test_dimming_a_light_that_stays_on_is_kept(tmp_path):
    rows = d.normalize_history([_light(255), _light(128, 30), _light(128, 40, effect="none"), _light(26, 60)])
    assert len(rows) == 3  # the unrelated attribute change adds nothing
    store = EchoStore(tmp_path / "t.db")
    assert store.store_history(rows) == 3
    assert store.store_history(rows) == 0  # importing the same history again is harmless
    ents = d.RoomEntities(lights={"lamp": ["light.a"]}, presence=[], zones={}, lux_in=None, lux_out=None, media=None, sun=None)
    slots = d.build_slots(ents, store.load_history(["light.a"]), T0, T0 + timedelta(minutes=70), timezone.utc)
    by = {s["slot"][11:]: s["lights"]["lamp"] for s in slots}
    assert (by["18:10"], by["18:45"], by["19:05"]) == (100.0, 50.2, 10.2)


def test_other_entities_still_use_last_changed():
    tv = {**_light(None, 30), "entity_id": "media_player.tv", "state": "playing"}
    assert d.normalize_history([tv])[0][1] == T0.isoformat()


def test_who_set_a_level_is_recognised_and_reaches_the_grid(tmp_path):
    assert classify_context(AL_CONTEXT)[0] == "adaptive_lighting"
    store, seen = EchoStore(tmp_path / "t.db"), []
    br = HABridge("http://ha", "t", dry_run=False, on_external_light_change=lambda *a: seen.append(a[3]),
                  on_state_change=lambda e, st: store.store_history(d.normalize_history([{**st, "entity_id": e}]), "live"))
    br.own_user_id = "flint"
    person = {"id": "p", "parent_id": None, "user_id": "kim"}
    a, b, c, e = _light(255), _light(128, 10, ctx=AL_CONTEXT), _light(51, 20, ctx=person), _light(53, 21)
    for old, new in ((a, b), (b, c), (c, e)):  # the last is the bulb rounding its own report
        br._handle_state_event(_event(old, new))
    assert seen[:2] == ["adaptive_lighting", "user"]
    ents = d.RoomEntities(lights={"lamp": ["light.a"]}, presence=[], zones={}, lux_in=None, lux_out=None, media=None, sun=None)
    slots = d.build_slots(ents, store.load_history(["light.a"]), T0, T0 + timedelta(minutes=30), timezone.utc)
    assert [s["set_by"].get("lamp") for s in slots] == [None, None] + ["adaptive_lighting"] * 2 + ["user"] * 2


def test_a_slow_fade_is_not_mistaken_for_a_person(monkeypatch):
    seen = []
    br = HABridge("http://ha", "t", dry_run=False, on_external_light_change=lambda *a: seen.append(a[2:4]))
    br.own_user_id = "flint"

    async def sent(*_):
        return None

    monkeypatch.setattr(br, "_call_service", sent)
    br.states["light.a"] = _light(None, state="off", supported_color_modes=["brightness"])
    asyncio.run(br.apply_role(RoleEvaluation(
        role="lamp", entities=["light.a"], on=True, brightness_pct=80, color=ColorOutput(mode="keep"),
        breakdown=BrightnessBreakdown(), transition_s=900)))
    real = time.monotonic
    monkeypatch.setattr("lantern.ha_bridge.time.monotonic", lambda: real() + 300)  # five minutes into the fade
    br._handle_state_event(_event(_light(51), _light(77)))
    assert seen == []
    br._handle_state_event(_event(_light(77), _light(250)))  # brighter than we ever asked for: not us
    br._handle_state_event(_event(_light(250), _light(100, ctx={"id": "p", "user_id": "kim"})))  # a person, mid-range
    assert seen == [(98, "integration"), (39, "user")]


def test_a_bulb_dropping_out_is_nobodys_decision():
    seen = []
    br = HABridge("http://ha", "t", on_external_light_change=lambda *a: seen.append(a))
    gone = _light(None, state="unavailable")
    br._handle_state_event(_event(_light(200), gone))
    br._handle_state_event(_event(gone, _light(200)))
    assert seen == []


def test_corrections_keep_their_context_and_merge_a_drag(client):
    rt = lux_main.runtime
    first, second = rt.rooms["lounge"].bulbs["overhead"][:2]
    rt.last_applied_bri[("lounge", "overhead")] = 60
    rt._handle_external_light_change(first, 60, 45, "user", "ha_user:kim", "1")
    rt._handle_external_light_change(first, 45, 44, "user", "ha_user:kim", "2")
    rt._handle_external_light_change(second, 60, 30, "user", "ha_user:kim", "3")
    for kind in ("adaptive_lighting", "automation"):
        rt._handle_external_light_change(first, 30, 90, kind, kind, "4")
    got = client.get("/api/luxie/lounge/corrections").json()["corrections"]
    assert len(got) == 1  # one decision, and nothing from other controllers
    assert (got[0]["from_pct"], got[0]["to_pct"], got[0]["lantern_pct"]) == (60, 30, 60)
    assert {"local", "lux", "sun_elev", "zones", "media", "intent"} <= set(got[0]["context"])
    assert got[0]["context"]["dry_run"] is True and rt.punches == {}  # recorded, but moves nothing in dry run


def test_a_later_change_is_its_own_correction(tmp_path):
    s = EchoStore(tmp_path / "t.db")
    s.record_correction("r", "lamp", "light.a", "user", "k", 60, 30, ts=T0)
    s.record_correction("r", "lamp", "light.a", "user", "k", 30, 50, ts=T0 + timedelta(minutes=5))
    assert s.record_correction("r", "lamp", "light.a", "user", "k", 50, 51, ts=T0 + timedelta(minutes=9)) is None
    s.apply_retention()
    assert [c["to_pct"] for c in s.load_corrections("r")] == [50, 30]


def test_old_slots_are_archived_whole_and_expire(tmp_path):
    from lantern.datalab import DataLab

    s = EchoStore(tmp_path / "t.db")
    now = datetime.now()
    key = lambda days: (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M")  # noqa: E731
    slot = lambda days, v: {"slot": key(days), "daytype": "weekday", "lights": {"lamp": v}, "light_max": v, "set_by": {"lamp": "user"}}  # noqa: E731
    s.replace_slots("r", [slot(800, 20.0), slot(200, 80.0), slot(1, 50.0)])
    lab = DataLab(s, {}, {}, None)
    assert lab.fold_aged_slots("r", key(90)) == 2
    s.replace_slots("r", [slot(1, 50.0)])  # what an hourly rebuild leaves behind
    assert [x["lights"]["lamp"] for x in s.load_slots_between("r", key(900), key(0))] == [20.0, 80.0, 50.0]
    assert s.apply_retention()["slot_archive"] == 1
    assert s.load_slots_between("r", key(900), key(90))[0]["set_by"] == {"lamp": "user"}


def test_day_chart_sun_moves_while_connected(client):
    br = lux_main.runtime.bridge
    br.states["sun.sun"] = {"state": "above_horizon", "attributes": {"elevation": 12.3}}
    br.connected = True
    try:
        elev = [p["sun_elev"] for p in client.get("/api/rooms/lounge/day").json()["points"]]
        assert lux_main.runtime.sun_now(datetime.now()) == 12.3  # the engine still uses HA's live reading
    finally:
        br.connected = False
    assert len(set(elev)) > 50 and min(elev) < 0 < max(elev)


def test_daylight_that_ignores_the_sun_is_refused():
    from lantern.lux import fit_daylight

    fit = fit_daylight([(float(e), 100.0 - e) for e in range(3, 60)])
    assert fit["ok"] is False and "sun" in fit["reason"]


def test_old_env_names_still_work(monkeypatch):
    for k in ("LANTERN_HA_URL", "LANTERN_HA_TOKEN"):
        monkeypatch.setenv(k, "x")
        monkeypatch.delenv(k)
    monkeypatch.setenv("LUXADOR_HA_URL", "http://old")
    monkeypatch.setenv("LUXADOR_HA_TOKEN", "old")
    monkeypatch.setenv("LANTERN_HA_TOKEN", "new")
    lux_main._adopt_old_env()
    assert os.environ["LANTERN_HA_URL"] == "http://old" and os.environ["LANTERN_HA_TOKEN"] == "new"
