"""Lantern running a real room, dry run off, against a pretend Home Assistant (fake_house.py)."""

import sys
import time
from datetime import datetime, timezone

import pytest
from fake_house import (BULBS, CEILING, DESK, EVERYTHING, GROUPS, LAMP, MOOD, SOCKET, SOFA, STRIP, TOKEN, TV,
                        Clock, FakeHouse)
from fastapi.testclient import TestClient

from lantern import main as lux_main

EVENING = datetime(2026, 11, 17, 19, 30, tzinfo=timezone.utc)  # a Tuesday, long after dark


class Home:
    """Lantern in the pretend house. Time only passes when a test says so."""

    def __init__(self, house: FakeHouse, web: TestClient) -> None:
        self.house, self.web, self.clock = house, web, house.clock

    @property
    def rt(self):
        return lux_main.runtime

    def heard(self) -> None:
        """Until Lantern knows everything the house said."""
        until = time.monotonic() + 5
        while time.monotonic() < until:
            mine = self.rt.bridge.states
            if self.rt.bridge.connected and all(mine.get(e, {}).get("last_updated") == s["last_updated"]
                                                for e, s in list(self.house.states.items())):
                return
            time.sleep(0.005)
        raise AssertionError("Lantern never heard about it")

    def pass_time(self, listen: bool = True, steps: int = 1, **kw: float) -> None:
        for _ in range(steps):
            self.clock.on(**(kw or {"seconds": 5}))
            if listen:
                self.heard()
            self.web.portal.call(self.rt.tick_once)
            if listen:
                self.heard()

    def wants(self) -> dict[str, int]:
        """What Lantern says each bulb should be at."""
        roles = self.web.get("/api/rooms/studio/state").json()["evaluation"]["roles"]
        return {e: r["brightness_pct"] if r["on"] else 0 for r in roles.values() for e in r["entities"]}

    def lit(self) -> dict[str, int]:
        return {e: round(self.house.level(e)) if e in self.house.states else 0 for e in BULBS}

    def asked(self, *entities: str) -> list[dict]:
        return [a for a in self.house.asked if not entities or a["entity_id"] in entities]

    def remember(self, days: int = 15) -> None:
        """Import history, and wait for it as the page does."""
        assert self.web.post("/api/datalab/import", json={"days": days}).status_code == 200
        until = time.monotonic() + 40
        while self.rt.datalab.status["state"] == "importing" and time.monotonic() < until:
            time.sleep(0.05)
        assert self.rt.datalab.status["state"] == "done", self.rt.datalab.status

    def right(self) -> None:
        want = self.wants()
        for e, pct in self.lit().items():
            assert pct == pytest.approx(want[e] if e != SOCKET else (100 if want[e] else 0), abs=1), e


@pytest.fixture
def start(tmp_path, monkeypatch):
    """start(house) runs Lantern in it, with the room added the way the page does it."""
    clocks, open_ = [], []
    (tmp_path / "config" / "rooms").mkdir(parents=True)
    (tmp_path / "config" / "settings.yaml").write_text("tick_seconds: 5\n", encoding="utf-8")
    monkeypatch.setattr(lux_main, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr("lantern.ha_bridge.RECONNECT_SECONDS", 0.05)
    monkeypatch.setattr("lantern.ha_bridge.RETRY_SECONDS", 0)

    def run(house: FakeHouse, room: bool = True, **change) -> Home:
        now = house.clock.datetime()
        monkeypatch.setattr("lantern.ha_bridge._clock", lambda: house.clock.utc().timestamp())
        for name, mod in list(sys.modules.items()):
            if name.startswith("lantern.") and getattr(mod, "datetime", None) is datetime:
                monkeypatch.setattr(mod, "datetime", now)
        for k, v in {"HA_URL": house.open(), "HA_TOKEN": TOKEN, "DRY_RUN": "false", "TICK_SECONDS": "3600",
                     "DB_PATH": str(tmp_path / "l.db")}.items():
            monkeypatch.setenv(f"LANTERN_{k}", v)
        web = TestClient(lux_main.app)
        web.__enter__()
        open_.append((web, house))
        home = Home(house, web)
        home.heard()
        if room:
            p = web.get("/api/house/areas/studio/propose").json()
            body = {k: p[k] for k in ("room", "friendly_name", "lights", "presence", "lux_sensor", "media_sensors")} | change
            r = web.post("/api/house/rooms", json=body)
            assert r.status_code == 200, r.text
        return home

    yield run
    for web, house in open_:
        web.__exit__(None, None, None)
        house.close()


@pytest.fixture
def home(start):
    return start(FakeHouse(Clock(EVENING)))


def test_the_lights_follow_someone_in_and_out(home):
    home.pass_time()
    assert not any(home.lit().values()) and not home.asked()
    home.house.dim(LAMP, 50)  # from the app, before going in: that's nobody's mistake
    home.pass_time(steps=3)
    assert home.lit()[LAMP] == 50
    home.house.dim(LAMP, 0)
    home.pass_time()
    home.house.asked.clear()
    home.house.set(DESK, "on")
    home.pass_time(steps=3)
    assert all(home.lit().values())
    home.right()
    assert [a["entity_id"] for a in home.asked()] == sorted(BULBS)  # told once: again would cut the fade short
    assert home.asked(CEILING)[0]["transition"] >= 20  # the first time today
    home.house.set(DESK, "off")
    home.pass_time(minutes=1, steps=2)
    assert all(home.lit().values())  # only just left
    home.pass_time(minutes=1, steps=3)
    assert not any(home.lit().values())


def test_losing_home_assistant_leaves_the_lights_alone(home):
    home.house.set(DESK, "on")
    home.pass_time(steps=3)
    was, n = home.lit(), len(home.asked())
    home.house.hang_up(stay_away=True)
    until = time.monotonic() + 5
    while home.rt.bridge.connected and time.monotonic() < until:
        time.sleep(0.01)
    home.pass_time(listen=False, minutes=1, steps=10)
    assert home.asked()[n:] == [] and home.lit() == was
    home.house.away = False
    home.pass_time(steps=3)
    assert home.lit() == was  # still someone in


def test_nothing_is_missed_while_connecting(home):
    home.pass_time()
    home.house.meanwhile.append(lambda: home.house._put(DESK, "on", home.house.states[DESK]["attributes"]))
    home.house.hang_up()
    until = time.monotonic() + 5
    while home.house.meanwhile and time.monotonic() < until:
        time.sleep(0.01)
    home.pass_time(steps=3)  # waits until Lantern knows everything
    assert all(home.lit().values())


def test_a_light_used_while_out_of_touch_still_counts(home):
    home.house.set(DESK, "on")
    home.pass_time(steps=3)
    home.house.hang_up(stay_away=True)
    until = time.monotonic() + 5
    while home.rt.bridge.connected and time.monotonic() < until:
        time.sleep(0.01)
    home.house.dim(LAMP, 30)
    home.house.away = False
    home.pass_time(steps=4)
    assert home.lit()[LAMP] == pytest.approx(30, abs=3)


def test_a_bulb_that_gets_its_power_back_is_put_right(home):
    home.house.set(DESK, "on")
    home.pass_time(steps=3)
    home.house.dim(LAMP, 30)
    home.pass_time(steps=2)
    home.house.power(LAMP, False)
    home.pass_time(steps=2)
    home.house.power(LAMP, True)
    assert home.lit()[LAMP] == 100
    home.pass_time(steps=2)
    home.right()


def test_a_command_that_fails_is_sent_again(home):
    home.house.set(DESK, "on")
    home.house.refuse = 4
    home.pass_time(steps=4)
    assert all(home.lit().values())


def test_what_a_person_does_stands(home):
    home.house.set(DESK, "on")
    home.pass_time(steps=3)
    n = len(home.asked())
    home.house.dim(LAMP, 30)
    home.pass_time(steps=6)
    assert home.lit()[LAMP] == 30
    assert home.asked()[n:] == []  # it's there already, and it's nobody else's business
    log = [x for x in home.web.get("/api/luxie/studio/logs").json()["causal_logs"] if x["role"] == "lamp" and x["from_bri"]]
    assert [(x["actor"], x["from_bri"], x["to_bri"]) for x in log] == [("Alex", 100, 30)]  # once, and by name


def test_off_by_hand_is_off_until_the_room_empties(home):
    home.house.set(DESK, "on")
    home.pass_time(steps=3)
    home.house.dim(CEILING, 0)
    home.pass_time(steps=30, minutes=5)
    assert home.lit()[CEILING] == 0 and home.lit()[LAMP] > 0
    home.house.dim(CEILING, 40)  # and it can be used again
    home.pass_time(steps=3)
    assert home.lit()[CEILING] == pytest.approx(40, abs=3)
    home.house.dim(CEILING, 0)
    home.house.set(DESK, "off")
    home.pass_time(steps=5, minutes=1)
    home.house.set(DESK, "on")
    home.pass_time(steps=3)
    assert home.lit()[CEILING] > 0  # a new visit


def test_a_light_can_be_turned_right_up_at_night(start):
    home = start(FakeHouse(Clock(datetime(2026, 11, 18, 3, 0, tzinfo=timezone.utc))))
    home.house.set(DESK, "on")
    home.pass_time(steps=3)
    assert home.lit()[CEILING] <= 35
    home.house.dim(CEILING, 100)
    home.pass_time(steps=6)
    assert home.lit()[CEILING] >= 97 and home.lit()[LAMP] <= 35


def test_changing_a_lamp_again_starts_from_where_it_was(home):
    home.web.post("/api/house/model", json={"patch": {"rooms": {"studio": {"by_hand": "fade"}}}})
    home.house.set(DESK, "on")
    home.pass_time(steps=3)
    home.house.dim(LAMP, 20)
    home.pass_time(steps=6, minutes=15)  # an hour and a half: most of that has worn off
    worn = home.lit()[LAMP]
    assert worn > 60
    home.house.dim(LAMP, 50)
    home.pass_time(steps=6)
    assert home.lit()[LAMP] == pytest.approx(50, abs=3)


def test_a_group_of_bulbs_that_are_there_already_is_left_alone(start):
    home = start(FakeHouse(Clock(EVENING)), lights={"lamp": [LAMP], "socket": [SOCKET], "everything": [EVERYTHING], "mood": [MOOD]})
    home.house.set(DESK, "on")
    home.pass_time(steps=3)
    assert home.asked(*GROUPS) == [] and home.lit()[LAMP] == 100
    home.house.dim(LAMP, 30)
    home.pass_time(steps=3)
    assert home.lit()[LAMP] == pytest.approx(30, abs=3)  # nothing takes it for someone dimming the whole group
    left = home.web.get("/api/house/structure").json()["left_alone"]["studio"]
    assert left == {"groups": {"everything": ["lamp", "socket"], "mood": ["lamp"]}, "missing": [CEILING, STRIP]}
    for e, why in ((EVERYTHING, "one of its lights"), (CEILING, None)):
        r = home.web.post("/api/house/rooms/studio/lights", json={"entity": e})
        assert (why in r.json()["detail"]) if why else r.status_code == 200, r.text
    home.web.post("/api/house/rooms/studio/lights/ungroup")
    s = home.web.get("/api/house/structure").json()
    assert s["left_alone"] == {} and sorted(e for x in s["rooms"]["studio"]["bulbs"].values() for e in x) == sorted(BULBS)
    home.pass_time(steps=3)
    home.right()


def test_a_group_on_its_own_is_one_light(start):
    home = start(FakeHouse(Clock(EVENING)), lights={"mood": [MOOD]})
    home.house.set(DESK, "on")
    home.pass_time(steps=3)
    assert home.lit() == {CEILING: 0, LAMP: 100, STRIP: 100, SOCKET: 0}
    r = home.web.post("/api/house/rooms/studio/lights", json={"entity": LAMP})
    assert r.status_code == 400 and "part of mood" in r.json()["detail"]


def test_a_room_is_offered_without_its_groups(start):
    home = start(FakeHouse(Clock(EVENING)), room=False)
    p = home.web.get("/api/house/areas/studio/propose").json()
    assert sorted(e for x in p["lights"].values() for e in x) == sorted(BULBS)
    assert set(GROUPS) < set(p["candidates"]["lights"])  # still there to pick


def test_every_tv_is_recorded(home):
    home.house.set(TV, "playing")
    home.house.set(SOFA, "on")
    home.pass_time(minutes=5, steps=4)
    home.house.set(TV, "off")
    home.pass_time(minutes=5, steps=3)
    home.web.post("/api/datalab/studio/rebuild")
    slots = home.rt.echo.load_slots("studio")
    assert {s["slot"][11:]: s["media"] for s in slots} | {"19:40": 1, "20:00": 0} == {s["slot"][11:]: s["media"] for s in slots}
    assert all(s["lights"]["lamp"] is not None and s["lux_in"] is not None for s in slots)  # known from the start


def _tick_until(home, done, steps=60, **kw):
    for _ in range(steps):
        home.pass_time(**(kw or {"seconds": 20}))
        if done():
            return
    raise AssertionError("it never happened")


def test_from_your_own_history_to_your_lights_by_themselves(start):
    """The whole idea, start to end: two weeks of evenings are imported, Lantern finds what you do, says it could have
    done it for you, and after a yes it does, the next time you sit down in front of the TV."""
    house = FakeHouse(Clock(EVENING))
    house.evenings(14)
    home = start(house)
    home.remember()
    room = lambda: next(r for r in home.web.get("/api/overview").json()["rooms"] if r["room"] == "studio")  # noqa: E731
    offer = room()["state"]["offer"]
    assert offer and offer["right"] >= 0.8 * offer["tried"] and offer["tried"] >= 6
    assert offer["lights"]["ceiling"] == 0 and offer["lights"]["lamp"] == pytest.approx(0.3, abs=0.06)

    house.set(SOFA, "on")
    house.set(TV, "playing")
    home.pass_time(steps=8, seconds=30)
    assert home.lit()[CEILING] > 50  # it was only a question: nothing changes until you say yes

    r = home.web.post("/api/rooms/studio/states", json={"key": offer["key"], "use": True})
    assert r.status_code == 200, r.text
    _tick_until(home, lambda: home.lit()[CEILING] == 0)
    assert 20 <= home.lit()[LAMP] <= 40
    assert room()["state"]["active"]["source"] == "recognised" and not room()["state"]["offer"]
    home.right()

    # Saying yes to the room's own brightness too doesn't dim it twice, and taking that back isn't twice as bright
    for body in ({"learned": True}, {"flat": True}):
        assert home.web.post("/api/rooms/studio/day", json=body).status_code == 200
        time.sleep(1.5)
        home.pass_time(steps=3)
        assert 20 <= home.lit()[LAMP] <= 40, body

    house.set(TV, "off")
    house.set(SOFA, "off")
    _tick_until(home, lambda: not any(home.lit().values()), minutes=1)


def test_no_thanks_is_remembered(start):
    house = FakeHouse(Clock(EVENING))
    house.evenings(14)
    home = start(house)
    home.remember()
    seen = []
    while offer := home.rt.states.now("studio")["offer"]:
        assert offer["key"] not in seen, "asked again"
        seen.append(offer["key"])
        home.web.post("/api/rooms/studio/states", json={"key": offer["key"], "decline": True})
    assert seen
    home.web.post("/api/datalab/studio/rebuild")
    assert home.rt.states.now("studio")["offer"] is None
