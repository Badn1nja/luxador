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


# ---- spots: a part of a room with lights of its own

def add_desk(home, **kw):
    r = home.web.post("/api/house/rooms/studio/zones", json={"name": "desk", "presence": [DESK], "lights": ["lamp"]} | kw)
    assert r.status_code == 200, r.text


def spot(home, mode, until=None, name="desk", ok=200):
    r = home.web.post("/api/rooms/studio/switch", json={"spot": name, "mode": mode, "until": until})
    assert r.status_code == ok, r.text
    home.heard()
    return r.json().get("said") if ok == 200 else r.json()["detail"]


def desk(home):
    return next(s for s in home.web.get("/api/rooms/studio/lights").json()["spots"] if s["spot"] == "desk")


@pytest.fixture
def at_desk(home):
    add_desk(home)
    sit_down(home)
    assert all(home.lit().values())
    return home


def test_a_spot_goes_off_and_the_rest_stays_on(at_desk):
    home = at_desk
    n = len(home.asked())
    assert spot(home, "off")["until"] == "empty"
    assert [a["entity_id"] for a in home.asked()[n:]] == [LAMP]  # nothing else is told anything
    home.pass_time(minutes=10, steps=4)
    assert not home.lit()[LAMP] and home.lit()[CEILING]
    assert (desk(home)["mode"], desk(home)["on_now"], desk(home)["total"]) == ("off", 0, 1)
    leave(home)
    sit_down(home)
    assert home.lit()[LAMP] and desk(home)["said"] is None
    log = [x["reason"] for x in home.web.get("/api/luxie/studio/logs").json()["causal_logs"] if x["role"] == "(spot)"]
    assert log == ["Desk: automatic again, the room emptied", "Desk: switched off, until the room empties"]


def test_a_spot_goes_on_by_itself(home):
    add_desk(home, mode="own")
    home.pass_time()
    assert spot(home, "on")["until"] == "empty"
    assert {e for e, v in home.lit().items() if v} == {LAMP}  # nobody in, and only this one
    home.pass_time(hours=1, steps=7)
    assert not any(home.lit().values()) and desk(home)["said"] is None


def test_a_spot_can_be_the_exception(at_desk):
    home = at_desk
    switch(home, "off")
    spot(home, "on")
    assert home.lit()[LAMP] == 100 and not home.lit()[CEILING]
    spot(home, "auto")  # follows its sensor, while the rest of the room is off
    home.pass_time(steps=3)
    assert home.lit()[LAMP] and not home.lit()[CEILING] and desk(home)["mode"] == "auto"
    leave(home)
    assert not home.rt.places.said  # both were for this visit


def test_the_newest_word_counts(at_desk):
    home = at_desk
    spot(home, "on", "changed")
    switch(home, "off")  # the whole room is the whole room
    assert not any(home.lit().values()) and desk(home)["said"] is None and desk(home)["mode"] == "off"
    spot(home, "on")
    switch(home, "off", "changed")  # only about how long
    assert home.lit()[LAMP] and not home.lit()[CEILING]
    switch(home, "auto")
    assert all(home.lit().values()) and not home.rt.places.said


def test_a_spot_left_alone_stays_that_way(at_desk):
    home = at_desk
    spot(home, "alone")
    n = len(home.asked(LAMP))
    home.house.dim(LAMP, 45)
    for mode in ("off", "on", "auto"):
        switch(home, mode)
    home.web.post("/api/house/switch", json={"mode": "off"})
    leave(home)
    sit_down(home)
    assert len(home.asked(LAMP)) == n and home.lit()[LAMP] == 45 and home.lit()[CEILING]
    row = next(x for x in home.web.get("/api/rooms/studio/lights").json()["lights"] if x["light"] == "lamp")
    assert row["hands_off"] == "desk is left alone"
    assert home.web.post("/api/rooms/studio/lights", json={"light": "lamp", "level": 10}).status_code == 400
    home.web.post("/api/rooms/studio/lights", json={"level": 10})
    assert home.lit()[LAMP] == 45 and home.lit()[CEILING] == 10


def test_only_a_spot_in_a_room_that_is_left_alone(at_desk):
    """The gentlest way to try Lantern: one desk."""
    home = at_desk
    switch(home, "alone")
    spot(home, "auto")
    n = len(home.asked())
    leave(home)
    assert not home.lit()[LAMP] and home.lit()[CEILING]
    sit_down(home)
    assert home.lit()[LAMP] and {a["entity_id"] for a in home.asked()[n:]} == {LAMP}
    r = home.web.post("/api/house/switch", json={"mode": "off"}).json()
    home.heard()
    assert r == {"rooms": ["studio"], "left_alone": []} and not home.lit()[LAMP] and home.lit()[CEILING]
    home.web.post("/api/house/switch", json={"mode": "auto"})
    home.heard()
    assert home.lit()[LAMP] and home.rt.places.mode("studio") == "alone"


def test_a_lamp_changed_by_hand_wins_from_its_spot_too(at_desk):
    home = at_desk
    home.web.post("/api/rooms/studio/lights", json={"light": "ceiling", "level": 33})
    spot(home, "off")
    assert home.lit()[CEILING] == 33  # the desk has nothing to say about the ceiling
    home.web.post("/api/rooms/studio/lights", json={"light": "lamp", "level": 20})
    home.pass_time(steps=2)
    assert home.lit()[LAMP] == 20
    spot(home, "off")
    assert not home.lit()[LAMP]


def test_a_spot_needs_lights(home):
    add_desk(home, lights=[])
    assert "no lights" in spot(home, "off", ok=400)
    assert "Unknown spot" in spot(home, "off", name="moon", ok=404)
    assert home.web.get("/api/overview").json()["rooms"][0]["spots"] == []


def test_a_spot_in_home_assistant(at_desk):
    home, there = at_desk, CONTROL + "_desk"
    for body in ({"on": True}, {"on": True, "spot": "desk"}):
        r = home.web.post("/api/house/rooms/studio/control", json=body)
    assert r.json()["controls"] == {"studio": CONTROL, "studio/desk": there}
    home.pass_time(steps=2)
    home.house.pick(there, "Off")
    home.pass_time(steps=2)
    assert not home.lit()[LAMP] and home.lit()[CEILING]
    home.house.pick(CONTROL, "On")
    home.pass_time(steps=2)
    assert all(home.lit().values()) and home.house.states[there]["state"] == "On"  # it says what the desk does

    home.house.pick(CONTROL, "Automatic")
    home.pass_time(steps=2)
    for first, then in (((there, "On"), (CONTROL, "Off")), ((CONTROL, "Off"), (there, "On"))):
        for look_between in (False, True):  # a scene that sets both: the desk is the exception, whichever we hear first
            home.house.pick(*first)
            if look_between:
                home.pass_time(seconds=0)
            home.house.pick(*then)
            home.pass_time(steps=2)
            assert home.lit()[LAMP] and not home.lit()[CEILING], (first, look_between)
            assert home.house.states[there]["state"] == "On" and home.house.states[CONTROL]["state"] == "Off"
            home.house.pick(CONTROL, "Automatic")
            home.pass_time(steps=2)
            assert home.house.states[there]["state"] == "Automatic" and not home.rt.places.said
    home.house.pick(there, "On")
    home.pass_time(steps=2)
    home.house.pick(CONTROL, "Off")  # one after the other: the newest word counts
    home.pass_time(steps=2)
    assert not any(home.lit().values())

    assert home.web.delete("/api/house/rooms/studio/zones/desk").status_code == 200
    assert set(home.rt.controls.made) == {"studio"} and "studio/desk" not in home.rt.places.said
    assert there not in home.house.states


def test_a_spot_taken_out_while_out_of_touch(at_desk):
    home = at_desk
    home.web.post("/api/house/rooms/studio/control", json={"on": True, "spot": "desk"})
    home.house.hang_up(stay_away=True)
    _until_away(home)
    assert home.web.delete("/api/house/rooms/studio/zones/desk").status_code == 200
    home.house.pick(CONTROL + "_desk", "Off")
    home.house.away = False
    _until(home, lambda: not home.rt.controls.made)
    assert not home.house.helpers and all(home.lit().values())


def _until_away(home):
    until = time.monotonic() + 5
    while home.rt.bridge.connected and time.monotonic() < until:
        time.sleep(0.01)


def test_a_room_taken_out_while_out_of_touch(start):  # noqa: F811
    """Its dropdown is still there afterwards, and someone uses it before Lantern has cleaned up."""
    home = start(FakeHouse(Clock(EVENING)), lights={"lamp": [LAMP]}, presence=[SOFA])
    home.web.post("/api/house/rooms/studio/control", json={"on": True})
    home.web.post("/api/house/rooms", json={"room": "hall", "friendly_name": "Hall", "lights": {"main": [SOCKET]}, "presence": [DESK]})
    home.house.hang_up(stay_away=True)
    _until_away(home)
    assert home.web.delete("/api/house/rooms/studio").status_code == 200
    home.house.pick(CONTROL, "On")
    home.house.away = False
    _until(home, lambda: not home.rt.controls.made)
    home.house.set(DESK, "on")
    home.pass_time(steps=2)
    assert not home.house.helpers and home.rt.rooms.keys() == {"hall"} and home.lit()[SOCKET] == 100
