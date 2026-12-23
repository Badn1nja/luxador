"""Changing the lights outside Lantern: in Home Assistant, at the wall, from a remote or an automation. What someone chose
is kept, and Lantern minds the rest."""

import pytest
from fake_house import CEILING, DESK, LAMP, STRIP, Clock, FakeHouse
from test_fake_house import EVENING, start  # noqa: F401  (fixture)
from test_remote import leave, name, put, rows, sit_down


@pytest.fixture
def home(start):  # noqa: F811
    return start(FakeHouse(Clock(EVENING)))


def tune(home, **room):
    r = home.web.post("/api/house/model", json={"patch": {"rooms": {"studio": room}}})
    assert r.status_code == 200, r.text


def lamp(home, entity=LAMP):
    return rows(home)[name(home, entity)]


def note(home, entity=LAMP):
    return next((t["note"] for t in lamp(home, entity)["trace"] if t["stage"] == "manual"), None)


def test_a_level_stays_exactly_there_for_the_whole_visit(home):
    sit_down(home)
    home.house.dim(LAMP, 30)
    n = len(home.asked(LAMP))
    home.pass_time(minutes=20, steps=8)  # well into the evening's wind-down
    assert home.lit()[LAMP] == 30 and home.lit()[CEILING] < 100
    assert not [a for a in home.asked(LAMP)[n:] if a.get("brightness_pct") != 30]  # at most its colour is minded
    assert note(home) == "set to 30% by hand, until the room empties" and lamp(home)["held"] == ["level"]
    leave(home)
    sit_down(home)
    assert home.lit()[LAMP] > 30 and lamp(home)["held"] == []


def test_a_hold_can_last_a_while_instead(home):
    tune(home, by_hand="time", by_hand_min=30)
    sit_down(home)
    home.house.dim(LAMP, 30)
    home.pass_time(minutes=1)
    assert lamp(home)["until"] and "until 20:0" in note(home)
    home.pass_time(minutes=5, steps=5)
    assert home.lit()[LAMP] == 30
    home.pass_time(minutes=5, steps=2)
    assert home.lit()[LAMP] > 60


def test_or_wear_off(home):
    tune(home, by_hand="fade")
    sit_down(home)
    home.house.dim(LAMP, 30)
    home.pass_time()
    assert home.lit()[LAMP] == pytest.approx(30, abs=2) and lamp(home)["held"] == ["fades"]
    home.pass_time(minutes=15, steps=8)
    assert home.lit()[LAMP] > 60


@pytest.mark.parametrize("admin", [True, False])  # without admin rights Home Assistant doesn't say what a light was asked for
def test_just_switched_on_lantern_picks_the_level(home, admin):
    home.house.day(2000)  # no light needed, so nothing comes on by itself
    if not admin:
        home.house.admin = False
        home.house.hang_up()
        home.pass_time(steps=2)
    sit_down(home)
    assert not any(home.lit().values())
    home.house.flick(LAMP)
    home.pass_time(steps=2)
    first = home.lit()[LAMP]
    assert first > 60 and home.lit()[CEILING] == 0 and lamp(home)["held"] == ["on"]
    assert "switched on by hand" in note(home)
    home.pass_time(minutes=30, steps=7)  # eleven at night
    assert 0 < home.lit()[LAMP] < first - 20  # it goes along with the evening
    leave(home)
    assert home.lit()[LAMP] == 0


def test_or_stays_as_it_came_on(home):
    tune(home, switched_on="keep")
    home.house.day(2000)
    sit_down(home)
    home.house.last[LAMP] = 55
    home.house.flick(LAMP)
    home.pass_time(minutes=30, steps=6)
    assert home.lit()[LAMP] == 55


def test_at_the_wall(home):
    sit_down(home)
    home.house.wall(LAMP, 0)
    home.pass_time(minutes=5, steps=4)
    assert home.lit()[LAMP] == 0 and "switched off by hand" in note(home)
    home.house.wall(LAMP, 100)  # and on again: back to normal
    home.pass_time(steps=2)
    assert home.lit()[LAMP] > 0 and lamp(home)["held"] == []


def test_switched_on_in_an_empty_room(home):
    home.pass_time()
    home.house.dim(LAMP, 40)
    home.pass_time(hours=2, steps=5)
    assert home.lit()[LAMP] == 40 and home.lit()[CEILING] == 0  # nobody was seen, so nobody left either
    sit_down(home)
    assert home.lit()[LAMP] == 40 and home.lit()[CEILING] > 0
    leave(home)
    assert not any(home.lit().values())


def test_only_what_was_changed_is_kept(home):
    sit_down(home)
    home.house.paint(STRIP, rgb_color=[255, 0, 80])
    home.pass_time(minutes=20, steps=8)
    st = home.house.states[STRIP]["attributes"]
    assert st["rgb_color"] == [255, 0, 80] and lamp(home, STRIP)["held"] == ["colour"]
    assert home.lit()[STRIP] < 100  # the brightness still goes down for the evening
    home.house.dim(STRIP, 25)
    home.pass_time(steps=2)
    assert lamp(home, STRIP)["held"] == ["level", "colour"] and home.lit()[STRIP] == 25
    assert home.house.states[STRIP]["attributes"]["rgb_color"] == [255, 0, 80]
    put(home, STRIP)  # back to automatic
    assert lamp(home, STRIP)["held"] == [] and "rgb_color" not in home.house.states[STRIP]["attributes"]


def test_a_new_level_leaves_the_colour_to_lantern(home):
    sit_down(home)
    home.house.dim(LAMP, 45)
    first = home.house.states[LAMP]["attributes"]["color_temp_kelvin"]
    home.pass_time(minutes=20, steps=9)
    assert home.lit()[LAMP] == 45 and home.house.states[LAMP]["attributes"]["color_temp_kelvin"] < first


def test_automations_only_count_if_you_say_so(home):
    sit_down(home)

    def automation(pct):
        def run():
            ctx = home.house._asked_for(LAMP, None, brightness_pct=pct)
            home.house._light(LAMP, pct, None, ctx=ctx)
            home.house.states[LAMP]["context"]["parent_id"] = "x"
        home.house._do(run)
        home.rt._handle_external_light_change(LAMP, 100, pct, "automation", "automation(parent=x)", "x", level=True)

    before = len(home.rt.echo.list_corrections("studio")) if hasattr(home.rt.echo, "list_corrections") else None
    tune(home, automations_hold=True)
    automation(35)
    home.pass_time(minutes=5, steps=4)
    assert home.lit()[LAMP] == 35
    if before is not None:
        assert len(home.rt.echo.list_corrections("studio")) >= before


def test_a_light_that_is_gone_is_not_talked_to(home):
    sit_down(home)
    home.house.remove(LAMP)
    home.pass_time(steps=2)
    n = len(home.asked(LAMP))
    logs = lambda: [x for x in home.web.get("/api/luxie/studio/logs").json()["causal_logs"] if x["role"] == name(home, LAMP)]  # noqa: E731
    was = len(logs())
    leave(home)
    sit_down(home)
    assert home.asked(LAMP)[n:] == [] and len(logs()) == was
    assert lamp(home)["gone"] and not lamp(home, CEILING)["gone"]


def test_a_hold_survives_a_restart(home):
    sit_down(home)
    home.house.dim(LAMP, 20)
    home.house.paint(STRIP, color_temp_kelvin=6000)
    home.pass_time()
    from lantern.remote import Remote
    home.rt.punches.clear()
    Remote(home.rt)
    mine = home.rt.punches["studio"]
    assert mine[name(home, LAMP)].level == 20 and mine[name(home, STRIP)].kelvin == 6000


def test_colder_than_the_bulb_can_do_is_as_cold_as_it_gets(home):
    home.house.set(LAMP, "off", min_color_temp_kelvin=2200, max_color_temp_kelvin=2600)
    sit_down(home)
    assert 2200 <= home.asked(LAMP)[-1]["color_temp_kelvin"] <= 2600


def test_dimming_a_light_that_only_just_came_on(home):
    """The moment people reach for the switch most: it came on brighter than they like."""
    tune(home, lights={name(home, LAMP): {"soft_start": "never"}})
    home.house.day(150)
    sit_down(home)
    full = home.lit()[LAMP]
    assert 20 < full < 100
    home.pass_time()
    home.house.wall(LAMP, 15)  # between off and where it went, but its fade is over
    home.pass_time(minutes=5, steps=4)
    assert home.lit()[LAMP] == 15 and lamp(home)["held"] == ["level"]


def test_a_bulb_reporting_late_is_not_a_person(home):
    home.pass_time()
    home.house.set(DESK, "on")
    home.pass_time()
    took = home.asked(CEILING)[0]["transition"]
    assert took >= 20
    home.clock.on(seconds=took / 2)
    home.house.wall(CEILING, 30)  # it was said to be at 100 already, and now the bulb says how far it really is
    home.pass_time(steps=2)
    assert lamp(home, CEILING)["held"] == []


def test_a_decision_made_just_before_a_change_is_not_carried_out_after_it(home):
    sit_down(home)
    bridge = home.rt.bridge

    async def tick():
        put_ = home.rt.evaluate_room("studio")["evaluation"]["roles"][name(home, LAMP)]
        from lantern.models import RoleEvaluation
        _, calls = bridge.plan_role(RoleEvaluation.model_validate({**put_, "brightness_pct": 40}))
        home.rt._handle_external_light_change(LAMP, 100, 70, "user", "ha_user:x", "c", level=True)
        for c in calls:
            await c

    n = len(home.asked(LAMP))
    home.web.portal.call(tick)
    assert home.asked(LAMP)[n:] == []


def test_and_if_it_was_on_its_way_already_theirs_is_put_back(home):
    sit_down(home)
    home.house.dim(LAMP, 70)
    home.house._do(lambda: home.house._light(LAMP, 40, "user-lantern"))  # ours, sent before we knew
    home.pass_time(steps=2)
    assert home.lit()[LAMP] == 70


def test_a_light_switched_on_as_the_room_falls_asleep_is_not_left_on(home):
    """Falling asleep lets go of what was done before it, and Lantern had said "off" last: it has to say so again."""
    home.house.add("input_boolean.studio_asleep")
    home.pass_time()
    assert home.web.patch("/api/house/rooms/studio", json={"bedtime_entity": "input_boolean.studio_asleep"}).status_code == 200
    sit_down(home)
    home.house.set(DESK, "off")
    home.pass_time(minutes=6, steps=4)
    assert home.lit()[LAMP] == 0
    home.house.flick(LAMP)
    home.house.set("input_boolean.studio_asleep", "on")  # both before Lantern's next look
    home.pass_time(minutes=2, steps=2)
    assert home.lit()[LAMP] == 0
