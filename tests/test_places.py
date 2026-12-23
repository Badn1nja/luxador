"""Turning a whole area on or off, in the pretend house and in the engine itself."""

import time

import pytest
from fake_house import BULBS, CEILING, DESK, LAMP, SOCKET, SOFA, STRIP, Clock, FakeHouse
from test_fake_house import EVENING, start  # noqa: F401  (fixture)

CONTROL = "input_select.lantern_studio"


@pytest.fixture
def home(start):  # noqa: F811
    return start(FakeHouse(Clock(EVENING)))


def switch(home, mode, until=None, room="studio"):
    r = home.web.post(f"/api/rooms/{room}/switch", json={"mode": mode, "until": until})
    assert r.status_code == 200, r.text
    home.heard()
    return r.json()["said"]


def log(home, room="studio"):
    return [(x["actor"], x["reason"]) for x in home.web.get(f"/api/luxie/{room}/logs").json()["causal_logs"] if x["role"] == "(area)"]


def sit_down(home, where=DESK):
    home.house.set(where, "on")
    home.pass_time(steps=3)


def leave(home, where=DESK):
    home.house.set(where, "off")
    home.pass_time(minutes=1, steps=5)


def test_off_goes_off_at_once_and_is_for_this_visit(home):
    sit_down(home)
    assert all(home.lit().values())
    n = len(home.asked())
    assert switch(home, "off")["until"] == "empty"
    assert not any(home.lit().values())  # without waiting for the next look
    assert all(a.get("transition", 0) <= 2 for a in home.asked()[n:])
    home.pass_time(minutes=10, steps=6)
    assert not any(home.lit().values())
    leave(home)
    assert home.rt.places.mode("studio") == "auto"
    sit_down(home)
    assert all(home.lit().values())
    assert log(home) == [("flint", "Automatic again: the room emptied"), ("you", "Switched off, until the room empties")]


def test_off_can_be_kept_and_survives_a_restart(home):
    sit_down(home)
    switch(home, "off")
    assert switch(home, "off", "changed")["until"] == "changed"
    leave(home)
    sit_down(home)
    assert not any(home.lit().values())
    from lantern.places import Places
    assert Places(home.rt.echo).mode("studio") == "off"
    switch(home, "auto")
    assert all(home.lit().values())


def test_off_right_after_walking_in_is_for_this_visit(home):
    home.pass_time()
    home.house.set(DESK, "on")
    home.heard()
    assert switch(home, "off")["until"] == "empty"  # before Lantern even looked


def test_off_for_an_empty_room_means_until_i_say_so(home):
    home.pass_time()
    assert switch(home, "off")["until"] == "changed"
    sit_down(home)
    assert not any(home.lit().values())


def test_on_works_without_anyone_seen_and_in_daylight(home):
    home.house.day(2000)
    home.pass_time(steps=3)
    assert not any(home.lit().values())
    assert switch(home, "on")["until"] == "empty"
    assert home.lit() == dict.fromkeys(BULBS, 100)  # half past seven, long before the night eases in
    home.pass_time(minutes=20, steps=6)
    assert all(home.lit().values())                 # nobody came: it stays on
    sit_down(home)
    leave(home)
    assert not any(home.lit().values()) and home.rt.places.mode("studio") == "auto"


def test_on_ends_by_itself_if_nobody_ever_comes(home):
    switch(home, "on")
    home.pass_time(hours=1, steps=5)
    assert all(home.lit().values())
    home.pass_time(hours=1, steps=2)
    assert not any(home.lit().values())
    assert log(home)[0] == ("flint", "Automatic again: it was on for 6 hours")


def test_a_lamp_changed_by_hand_still_wins(home):
    sit_down(home)
    switch(home, "off")
    home.house.dim(LAMP, 60)
    home.pass_time(steps=6)
    assert home.lit()[LAMP] == pytest.approx(60, abs=2) and not home.lit()[CEILING]
    switch(home, "off")  # and pressing it again is a newer word still
    assert not any(home.lit().values())
    switch(home, "on")
    home.house.dim(CEILING, 0)
    home.pass_time(steps=6)
    assert home.lit()[CEILING] == 0 and home.lit()[LAMP] == 100
    switch(home, "on", "changed")  # only about how long
    assert home.lit()[CEILING] == 0


def test_left_alone_is_left_alone(home):
    sit_down(home)
    n = len(home.asked())
    switch(home, "alone")
    home.house.dim(LAMP, 45)
    home.house.dim(CEILING, 0)
    home.pass_time(steps=5)
    leave(home)
    sit_down(home, SOFA)
    assert len(home.asked()) == n
    assert home.lit()[LAMP] == 45 and home.lit()[CEILING] == 0
    assert not any(x["actor"] == "flint" and x["role"] != "(area)" and x["reason"] == "this room is left alone"
                   for x in home.web.get("/api/luxie/studio/logs").json()["causal_logs"])
    switch(home, "auto")  # back, and it puts right what was changed meanwhile
    home.right()
    assert home.lit()[LAMP] == 100


def test_the_whole_home(start):  # noqa: F811
    home = start(FakeHouse(Clock(EVENING)), lights={"lamp": [LAMP], "strip": [STRIP]}, presence=[SOFA])
    for room, light, sensor in (("hall", SOCKET, DESK), ("shed", CEILING, DESK)):
        r = home.web.post("/api/house/rooms", json={"room": room, "friendly_name": room.title(), "lights": {"main": [light]}, "presence": [sensor]})
        assert r.status_code == 200, r.text
    sit_down(home)
    sit_down(home, SOFA)
    assert all(home.lit().values())
    switch(home, "alone", room="shed")
    leave(home)  # the hall is empty now
    home.house.dim(SOCKET, 100)  # but someone left its light on
    home.pass_time()
    r = home.web.post("/api/house/switch", json={"mode": "off"}).json()
    home.heard()
    assert r == {"rooms": ["hall", "studio"], "left_alone": ["shed"]} or sorted(r["rooms"]) == ["hall", "studio"]
    assert home.lit() == {CEILING: 100, LAMP: 0, STRIP: 0, SOCKET: 0}
    sit_down(home)  # walking into the hall tomorrow morning isn't in the dark
    assert home.lit()[SOCKET] == 100 and not home.lit()[LAMP]
    home.web.post("/api/house/switch", json={"mode": "auto"})
    home.heard()
    assert home.lit()[LAMP] and home.rt.places.mode("shed") == "alone"


def test_the_switch_in_home_assistant(home):
    sit_down(home)
    r = home.web.post("/api/house/rooms/studio/control", json={"on": True})
    assert r.status_code == 200 and r.json()["controls"] == {"studio": CONTROL}
    home.pass_time(steps=2)
    assert home.house.states[CONTROL]["state"] == "Automatic"

    home.house.pick(CONTROL, "Off")
    home.pass_time(steps=2)
    assert not any(home.lit().values())
    assert log(home)[0] == ("Alex", "Switched off, until the room empties")
    leave(home)  # Lantern lets go by itself, and the dropdown says so
    assert home.house.states[CONTROL]["state"] == "Automatic"

    switch(home, "alone")
    home.pass_time()
    assert home.house.states[CONTROL]["state"] == "Leave alone"
    home.house.pick(CONTROL, "On", user=None)
    home.pass_time(steps=2)
    assert all(home.lit().values()) and log(home)[0][0] == "An automation in Home Assistant"


def test_an_old_answer_is_not_a_new_choice(home):
    sit_down(home)
    home.web.post("/api/house/rooms/studio/control", json={"on": True})
    home.house.pick(CONTROL, "On")
    home.pass_time(steps=2)
    old = home.rt.bridge.states[CONTROL]
    switch(home, "off")
    home.rt.bridge.states[CONTROL] = old  # as if Home Assistant's answer were still on its way
    home.web.portal.call(home.rt.tick_once)
    assert home.rt.places.mode("studio") == "off" and not any(home.lit().values())


def test_the_switch_was_used_while_out_of_touch(home):
    sit_down(home)
    home.web.post("/api/house/rooms/studio/control", json={"on": True})
    home.pass_time(steps=2)
    home.house.hang_up(stay_away=True)
    until = time.monotonic() + 5
    while home.rt.bridge.connected and time.monotonic() < until:
        time.sleep(0.01)
    home.house.pick(CONTROL, "Off")
    home.house.away = False
    home.pass_time(steps=2)
    assert not any(home.lit().values()) and home.rt.places.mode("studio") == "off"


def test_off_while_out_of_touch_happens_once_back(home):
    sit_down(home)
    home.house.hang_up(stay_away=True)
    until = time.monotonic() + 5
    while home.rt.bridge.connected and time.monotonic() < until:
        time.sleep(0.01)
    r = home.web.post("/api/rooms/studio/switch", json={"mode": "off"}).json()
    assert r["said"]["until"] == "empty" and all(home.lit().values())
    home.house.away = False
    home.pass_time(steps=2)
    assert not any(home.lit().values())


def test_the_switch_can_be_renamed_and_removed(home):
    home.web.post("/api/house/rooms/studio/control", json={"on": True})
    home.pass_time()
    home.house.rename(CONTROL, "input_select.den")
    _until(home, lambda: home.rt.controls.made["studio"]["entity"] == "input_select.den")
    switch(home, "on")
    home.pass_time()
    assert home.house.states["input_select.den"]["state"] == "On"
    home.house._do(lambda: home.house._drop(home.house.helpers.pop("lantern_studio")["entity"]))  # thrown away in Home Assistant
    _until(home, lambda: not home.rt.controls.made)
    assert all(home.lit().values())  # the area doesn't care

    home.web.post("/api/house/rooms/studio/control", json={"on": True})
    assert home.house.helpers
    assert home.web.delete("/api/house/rooms/studio").status_code == 200
    assert not home.house.helpers and not home.rt.places.said


def _until(home, ready):
    until = time.monotonic() + 5
    while not ready():
        assert time.monotonic() < until
        home.clock.on(seconds=5)
        time.sleep(0.02)
        home.web.portal.call(home.rt.tick_once)


def test_a_spot_can_overrule_its_area(home):
    """Only areas can be switched so far. The engine already takes a spot's word over the area's."""
    from lantern.places import Said
    home.web.post("/api/house/rooms/studio/zones", json={"name": "desk", "presence": [DESK], "lights": ["lamp"]})
    sit_down(home)
    switch(home, "off")
    s = home.rt.places.said
    s["studio/desk"] = Said(mode="on", until="empty", at=s["studio"].at, seen=True)
    home.pass_time(steps=2)
    assert home.lit()[LAMP] == 100 and not home.lit()[CEILING]
    s["studio/desk"].mode = "alone"
    n = len(home.asked(LAMP))
    switch(home, "on")
    assert home.lit()[CEILING] == 100 and len(home.asked(LAMP)) == n
    leave(home)
    assert not s  # both were for this visit


