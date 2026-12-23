"""Music isn't TV: a speaker tells Lantern what's going on in a room, and never gets told anything itself."""

from datetime import datetime, timedelta, timezone

import pytest
from fake_house import CEILING, DESK, LAMP, SOFA, TV, Clock, FakeHouse
from test_fake_house import EVENING, _tick_until, start  # noqa: F401  (fixture)

from lantern import datalab as d
from lantern.echo import EchoStore
from lantern.house import media_kind
from lantern.intentions import Trigger, alike
from lantern.states import context_key, playing

SPEAKER = "media_player.studio_speaker"


def test_what_is_for_watching_and_what_for_listening():
    kind = lambda e, **a: media_kind(e, {"attributes": a})  # noqa: E731
    assert kind("media_player.x", device_class="speaker") == "music" and kind("media_player.kitchen_speaker", device_class="tv") == "tv"
    for e in ("media_player.sonos_beam", "media_player.kitchen_speaker", "media_player.echo_dot", "media_player.nest_mini"):
        assert kind(e) == "music", e
    for e in ("media_player.lounge", "media_player.chromecast", "media_player.apple_tv", "media_player.ps5"):
        assert kind(e) == "tv", e
    assert kind("media_player.den", friendly_name="Den HomePod") == "music"


def test_music_and_tv_are_opposites():
    assert [playing(s) for s in ({"media": 1}, {"media": 0, "music": 1}, {"media": 1, "music": 1}, {"media": 0}, {"media": None})] == [1, -1, 1, 0, None]
    slot = {"minute_of_day": 1200, "daytype": "weekday", "sun_elev": -20, "occupied": 1, "zones": [], "_since_active": 0}
    assert len(context_key({**slot, "media": 1}, [])) == len(context_key({**slot, "media": 0, "music": 1}, []))


def test_history_keeps_them_apart(tmp_path):
    t0 = datetime(2026, 11, 17, 19, 0, tzinfo=timezone.utc)
    ents = d.RoomEntities(lights={}, presence=[], zones={}, lux_in=None, lux_out=None, media=[], sun=None, music=["media_player.s"])
    rows = d.normalize_history([{"entity_id": "media_player.s", "state": "playing", "attributes": {}, "last_changed": t0.isoformat(),
                                 "last_updated": t0.isoformat()}])
    store = EchoStore(tmp_path / "t.db")
    store.store_history(rows, "live")
    s = d.build_slots(ents, store.load_history(["media_player.s"]), t0, t0 + timedelta(minutes=10), timezone.utc)[0]
    assert (s["music"], s["media"]) == (1, 0)  # there's no TV in there, so it isn't on


def test_triggers_and_likeness():
    now = datetime(2026, 11, 17, 20, 0)
    fires = lambda what, *on: bool(Trigger(kind="media", what=what).fires("r", "playing" if on else "off", {}, now, on))  # noqa: E731
    assert fires("music", "music") and not fires("music", "tv") and fires("tv", "tv", "music") and not fires("tv", "music")
    assert fires("any", "music") and fires("any", "tv") and not fires("any")
    at = {"local": "2026-11-17T20:00"}
    assert alike({**at, "playing": ["tv"]}, {**at, "media": "playing"}) == 1.0  # from before they were told apart
    assert alike({**at, "playing": ["tv"]}, {**at, "playing": ["music"]}) == 0


@pytest.fixture
def musical(start):  # noqa: F811
    house = FakeHouse(Clock(EVENING))
    house.add(SPEAKER, device_class="speaker")
    house.evenings(14, player=SPEAKER)
    home = start(house)
    home.pass_time()
    home.remember()
    return home


def test_an_evening_with_music_becomes_its_own_state(musical):
    home = musical
    assert home.rt.structure.room_raw("studio")["media_kinds"][SPEAKER] == "music"
    names = [s["name"] for s in home.web.get("/api/rooms/studio/states").json()["states"]]
    assert any("music" in n for n in names) and not any("TV" in n for n in names), names
    room = lambda: next(r for r in home.web.get("/api/overview").json()["rooms"] if r["room"] == "studio")  # noqa: E731
    offer = room()["state"]["offer"]
    assert "music" in offer["name"]
    assert home.web.post("/api/rooms/studio/states", json={"key": offer["key"], "use": True}).status_code == 200

    home.house.set(SOFA, "on")
    home.house.set(TV, "playing")  # a film isn't that
    home.pass_time(steps=8, seconds=30)
    assert home.lit()[CEILING] > 50
    home.house.set(TV, "off")
    home.house.set(SPEAKER, "playing")
    _tick_until(home, lambda: home.lit()[CEILING] == 0)
    assert 20 <= home.lit()[LAMP] <= 40
    assert not [a for a in home.asked() if a["service"].startswith("media_player")]


def test_you_can_say_which_is_which(musical):
    home = musical
    r = home.web.patch("/api/house/rooms/studio", json={"media_kinds": {SPEAKER: "tv"}})
    assert r.status_code == 200, r.text
    home.house.set(SPEAKER, "playing")
    home.pass_time(steps=2)
    assert home.rt.structure.room_raw("studio")["media_kinds"][SPEAKER] == "tv"  # and it isn't sorted again
    assert home.rt.current_inputs("studio").playing == ["tv"]
    assert home.web.patch("/api/house/rooms/studio", json={"media_kinds": {SPEAKER: "radio"}}).status_code == 400


def test_a_state_can_start_with_music(start):  # noqa: F811
    house = FakeHouse(Clock(EVENING))
    house.add(SPEAKER, device_class="speaker")
    home = start(house)
    home.house.set(DESK, "on")
    home.pass_time(steps=3)
    home.house.dim(LAMP, 30)
    home.pass_time(steps=2)
    r = home.web.post("/api/rooms/studio/states/remember", json={"name": "Cooking"})
    assert r.status_code == 200, r.text
    iid = next(s["id"] for s in home.web.get("/api/rooms/studio/states").json()["states"] if s["name"] == "Cooking")
    r = home.web.post("/api/rooms/studio/states", json={"id": iid, "triggers": [{"kind": "media", "what": "music", "room": "studio"}]})
    assert r.status_code == 200, r.text
    home.web.post("/api/rooms/studio/state/now", json={"id": None})
    home.house.set(TV, "playing")
    home.pass_time(steps=3)
    active = lambda: (home.rt.intentions.active("studio") or {}).get("name")  # noqa: E731
    assert active() != "Cooking"
    home.house.set(SPEAKER, "playing")
    home.pass_time(steps=3)
    assert active() == "Cooking"
