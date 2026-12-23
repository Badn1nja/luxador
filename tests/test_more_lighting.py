"""Sleeping, staying long, shut doors, trackers, which lights come on when, and colour by the sun, in the pretend house."""

from datetime import datetime, timezone

import pytest
from fake_house import CEILING, DESK, LAMP, SOCKET, SOFA, STRIP, Clock, FakeHouse
from test_by_hand import lamp, tune
from test_fake_house import EVENING, start  # noqa: F401  (fixture)
from test_remote import leave, name, put, sit_down

from lantern.seasonal import sun_share

ASLEEP, DOOR = "input_boolean.studio_asleep", "binary_sensor.studio_door"


@pytest.fixture
def home(start):  # noqa: F811
    house = FakeHouse(Clock(EVENING))
    house.add(ASLEEP)
    house.add(DOOR, device_class="door")
    return start(house)


def light(home, entity, **settings):
    tune(home, lights={name(home, entity): settings})


def sensors(home, **kw):
    r = home.web.patch("/api/house/rooms/studio", json=kw)
    assert r.status_code == 200, r.text


def occupied(home):
    return home.rt.current_inputs("studio").occupied


def test_a_sleeping_room(home):
    sensors(home, bedtime_entity=ASLEEP)
    light(home, LAMP, asleep="dim")
    light(home, SOCKET, asleep="only")
    sit_down(home)
    assert home.lit()[CEILING] > 60 and home.lit()[SOCKET] == 0  # the night light is for the night
    put(home, CEILING, level=80)
    home.house.set(ASLEEP, "on")
    home.pass_time(steps=2)
    assert home.lit() == {CEILING: 0, LAMP: 5, STRIP: 0, SOCKET: 100}  # and what was set before that is over
    assert home.house.states[LAMP]["attributes"]["color_temp_kelvin"] == 2200
    leave(home)
    assert not any(home.lit().values())
    sit_down(home)
    assert home.lit()[LAMP] == 5
    home.house.flick(CEILING)  # you can still have any light you want, softly
    home.pass_time(steps=2)
    assert home.lit()[CEILING] == 5
    home.house.dim(CEILING, 60)
    home.pass_time(steps=3)
    assert home.lit()[CEILING] == 60
    home.house.set(ASLEEP, "off")
    home.pass_time(steps=3)
    assert home.lit()[LAMP] > 20 and home.lit()[SOCKET] == 0 and lamp(home, CEILING)["held"] == []


def test_something_that_only_keeps_a_room_in_use(home):
    sensors(home, presence=[DESK], keep=[SOFA])
    home.house.set(SOFA, "on")
    home.pass_time(steps=3)
    assert not occupied(home)  # the cat on the sofa doesn't count
    sit_down(home)
    home.house.set(DESK, "off")
    home.pass_time(minutes=5, steps=4)
    assert occupied(home) and home.lit()[LAMP] > 0
    home.house.set(SOFA, "off")
    home.pass_time(minutes=1, steps=5)
    assert not occupied(home)


def test_the_longer_you_are_in_the_longer_it_waits(home):
    sensors(home, long_after_minutes=10, long_delay_seconds=1200)
    sit_down(home)
    leave(home)
    assert not occupied(home)
    home.house.set(DESK, "on")
    home.pass_time(minutes=1, steps=12)
    home.house.set(DESK, "off")
    home.pass_time(minutes=5, steps=3)
    assert occupied(home)
    home.pass_time(minutes=5, steps=2)
    assert not occupied(home)
    sensors(home, long_delay_seconds=-1)  # no different any more
    assert home.rt.rooms["studio"].presence.long_delay_seconds is None


def test_behind_a_shut_door_someone_is_still_there(home):
    sensors(home, doors=[DOOR])
    sit_down(home)
    home.pass_time(minutes=1, steps=3)
    home.house.set(DESK, "off")
    home.pass_time(minutes=20, steps=4)
    assert occupied(home) and home.lit()[LAMP] > 0
    home.house.set(DOOR, "on")
    home.pass_time(minutes=1, steps=5)
    assert not occupied(home)
    home.house.set(DESK, "on")   # in, and the door shut behind you, or someone else leaving as it shuts?
    home.pass_time()
    home.house.set(DOOR, "off")
    home.pass_time(seconds=20)
    home.house.set(DESK, "off")
    home.pass_time(minutes=1, steps=5)
    assert not occupied(home)


def test_a_door_that_stopped_talking_proves_nothing(home):
    sensors(home, doors=[DOOR])
    sit_down(home)
    home.pass_time(minutes=1, steps=3)
    home.house.set(DOOR, "unavailable")
    leave(home)
    assert not occupied(home)


def test_a_tracker_that_names_the_room(home):
    home.house.add("sensor.phone_room", "kitchen")
    sensors(home, presence=["sensor.phone_room"])
    home.pass_time(steps=2)
    assert not occupied(home)
    home.house.set("sensor.phone_room", "Studio")
    home.pass_time(steps=2)
    assert occupied(home)
    offered = home.web.get("/api/house/entities").json()
    assert [e["entity_id"] for e in offered["trackers"]] == ["person.someone", "sensor.phone_room"]
    assert DOOR in [e["entity_id"] for e in offered["doors"]] and ASLEEP in [e["entity_id"] for e in offered["switches"]]


def test_when_each_light_comes_on(home):
    sensors(home, long_after_minutes=10)
    light(home, CEILING, comes_on="long")
    light(home, STRIP, comes_on="hand")
    light(home, SOCKET, comes_on="arrival")
    light(home, LAMP, comes_on="state")
    sit_down(home)
    assert home.lit() == {CEILING: 0, LAMP: 0, STRIP: 0, SOCKET: 100}
    home.pass_time(minutes=2, steps=6)
    assert home.lit()[CEILING] > 50
    home.house.flick(STRIP)
    home.pass_time(steps=2)
    assert home.lit()[STRIP] > 50 and home.lit()[LAMP] == 0
    home.web.post("/api/rooms/studio/switch", json={"mode": "on"})
    home.heard()
    assert all(home.lit().values())  # everything means everything


def test_on_arrival_means_walking_into_the_dark(home):
    light(home, SOCKET, comes_on="arrival")
    home.house.day(2000)
    home.pass_time(steps=2)
    sit_down(home)
    home.house.day(0)
    home.pass_time(minutes=2, steps=8)
    assert home.lit()[CEILING] > 50 and home.lit()[SOCKET] == 0  # you were in already when it got dark


def test_only_its_colour(home):
    light(home, STRIP, curve="colour_only")
    sit_down(home)
    first = home.asked(STRIP)[0]
    assert "brightness_pct" not in first and first["color_temp_kelvin"]
    home.house.dim(STRIP, 25)
    n = len(home.asked(STRIP))
    home.pass_time(minutes=20, steps=9)
    later = home.asked(STRIP)[n:]
    assert home.lit()[STRIP] == 25 and later and all(a.get("brightness_pct") in (None, 25) for a in later)
    assert home.house.states[STRIP]["attributes"]["color_temp_kelvin"] < first["color_temp_kelvin"]


def test_set_once_and_left(home):
    light(home, STRIP, once=True)
    sit_down(home)
    was, n = home.lit()[STRIP], len(home.asked(STRIP))
    home.pass_time(minutes=20, steps=9)
    assert home.lit()[STRIP] == was and home.asked(STRIP)[n:] == [] and home.lit()[CEILING] < was - 20
    leave(home)
    sit_down(home)
    assert 0 < home.lit()[STRIP] < was - 20  # it's later now


def test_brightness_first_then_colour(home, monkeypatch):
    import time
    monkeypatch.setattr("lantern.ha_bridge.SECOND_AFTER", 0)
    light(home, STRIP, separate=True, soft_start="never")
    sit_down(home)
    first = home.asked(STRIP)[0]
    assert first["brightness_pct"] and "color_temp_kelvin" not in first
    until = time.monotonic() + 4
    while len(home.asked(STRIP)) < 2 and time.monotonic() < until:
        time.sleep(0.02)
    second = home.asked(STRIP)[1]
    assert second["color_temp_kelvin"] and "brightness_pct" not in second


def test_the_sun_goes_up_and_down():
    london = lambda month, h, m=0: sun_share(51.5, -0.12, datetime(2026, month, 21, h, m, tzinfo=timezone.utc), "Europe/London")  # noqa: E731
    assert london(12, 12) > 0.97 and london(12, 6) == 0 and london(12, 20) == 0
    assert london(6, 12) > 0.97 and 0 < london(6, 5) < london(6, 8) < london(6, 11)
    assert london(6, 18) > 0.3 and london(12, 18) == 0  # a summer evening isn't a winter one


def test_colour_by_the_sun(start):  # noqa: F811
    home = start(FakeHouse(Clock(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc))))
    r = home.web.post("/api/house/model", json={"patch": {"curve": {"colour_by": "sun", "warmest_k": 2300, "coolest_k": 5200}}})
    assert r.status_code == 200, r.text
    sit_down(home)
    noon = home.wants() and home.rt.evaluate_room("studio")["evaluation"]["roles"]["lamp"]["color"]["kelvin"]
    assert noon >= 5000
    home.house.clock.on(**{"hours": 9})
    home.pass_time(steps=2)
    assert home.rt.evaluate_room("studio")["evaluation"]["roles"]["lamp"]["color"]["kelvin"] == 2300


def test_home_assistant_can_see_a_room_in_use(home):
    assert home.web.post("/api/house/rooms/studio/control", json={"what": "in_use", "on": True}).status_code == 200
    helper = home.web.get("/api/house/structure").json()["in_use"]["studio"]
    home.heard()
    home.pass_time(steps=2)
    shows = lambda: home.house.states[helper]["state"]  # noqa: E731
    assert shows() == "off"
    sit_down(home)
    assert shows() == "on"
    home.house.pick(helper, "off")  # it only shows: turning it off empties nothing
    home.pass_time(steps=2)
    assert shows() == "on" and occupied(home)
    leave(home)
    assert shows() == "off"
    assert helper not in [e["entity_id"] for e in home.web.get("/api/house/entities").json()["switches"]]
    assert home.web.post("/api/house/rooms/studio/control", json={"what": "in_use", "on": False}).status_code == 200
    home.heard()
    assert helper not in home.house.states and home.web.get("/api/house/structure").json()["in_use"] == {}


def test_a_removed_room_takes_its_helper_along(home):
    home.web.post("/api/house/rooms/studio/control", json={"what": "in_use", "on": True})
    helper = home.web.get("/api/house/structure").json()["in_use"]["studio"]
    home.heard()
    assert home.web.delete("/api/house/rooms/studio").status_code == 200
    home.pass_time(steps=2)
    assert helper not in home.house.states


def test_the_helper_is_right_at_once_even_if_lantern_looked_before_it_was_there(home):
    """Home Assistant says a helper was made before it says what state it's in. Looking in between mustn't cost a minute."""
    home.web.post("/api/house/rooms/studio/control", json={"what": "in_use", "on": True})
    helper = home.web.get("/api/house/structure").json()["in_use"]["studio"]
    home.heard()
    known = home.rt.bridge.states.pop(helper)
    home.web.portal.call(home.rt.in_use.step)
    home.rt.bridge.states[helper] = known
    sit_down(home)
    assert home.house.states[helper]["state"] == "on"
