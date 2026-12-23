"""Setting the lights from Lantern's own page, and letting it off dry run, in the pretend house."""

import pytest
from fake_house import CEILING, DESK, LAMP, SOCKET, STRIP, Clock, FakeHouse
from test_fake_house import EVENING, start  # noqa: F401  (fixture)


@pytest.fixture
def home(start):  # noqa: F811
    return start(FakeHouse(Clock(EVENING)))


def name(home, entity):
    return next(n for n, ents in home.rt.rooms["studio"].bulbs.items() if entity in ents)


def put(home, entity=None, ok=200, **body):
    r = home.web.post("/api/rooms/studio/lights", json={"light": entity and name(home, entity), **body})
    assert r.status_code == ok, r.text
    home.heard()
    return {x["light"]: x for x in r.json()["lights"]} if ok == 200 else r.json()["detail"]


def rows(home):
    return {x["light"]: x for x in home.web.get("/api/rooms/studio/lights").json()["lights"]}


def sit_down(home):
    home.house.set(DESK, "on")
    home.pass_time(steps=3)


def leave(home):
    home.house.set(DESK, "off")
    home.pass_time(minutes=1, steps=5)


def test_a_light_goes_where_you_put_it_and_stays_for_this_visit(home):
    sit_down(home)
    n = len(home.asked())
    assert put(home, LAMP, level=22)[name(home, LAMP)]["by"] == "you"
    assert home.lit()[LAMP] == 22  # without waiting for the next look
    assert [a["entity_id"] for a in home.asked()[n:]] == [LAMP] and home.asked()[-1]["transition"] <= 2
    home.pass_time(minutes=20, steps=9)  # three hours, into the evening's wind-down
    assert home.lit()[LAMP] == 22 and home.lit()[CEILING] != 22
    leave(home)
    assert not any(home.lit().values())
    sit_down(home)
    assert home.lit()[LAMP] > 22 and rows(home)[name(home, LAMP)]["by"] is None


def test_off_and_back_to_automatic(home):
    sit_down(home)
    put(home, CEILING, level=0)
    home.pass_time(minutes=10, steps=6)
    assert home.lit()[CEILING] == 0 and home.lit()[LAMP] > 0
    put(home, CEILING)
    assert home.lit()[CEILING] > 0


def test_all_of_them_with_nobody_seen(home):
    home.pass_time()
    put(home, level=40)
    assert home.lit() == {CEILING: 40, LAMP: 40, STRIP: 40, SOCKET: 100}
    home.pass_time(minutes=30, steps=4)
    assert home.lit()[LAMP] == 40  # nobody was ever seen, so nobody left either
    assert "set to 40% by you" in [t["note"] for t in rows(home)[name(home, LAMP)]["trace"]]  # and not "until the room empties"
    home.pass_time(hours=1, steps=5)
    assert not any(home.lit().values())
    put(home, level=30)
    put(home, level=0)
    assert not any(home.lit().values())


def test_warmth(home):
    sit_down(home)
    row = put(home, LAMP, kelvin=2200)[name(home, LAMP)]
    assert row["warmth"] == [2000, 6500] and rows(home)[name(home, LAMP)]["kelvin"] == 2200
    level = home.lit()[LAMP]
    assert level > 0
    put(home, LAMP, level=50)
    assert home.asked(LAMP)[-1]["color_temp_kelvin"] == 2200  # the warmth stays when only the level changes
    assert rows(home)[name(home, SOCKET)]["warmth"] is None and not rows(home)[name(home, SOCKET)]["dims"]


def test_the_newest_word_counts(home):
    sit_down(home)
    put(home, LAMP, level=20)
    home.house.dim(LAMP, 60)  # in Home Assistant, afterwards
    home.pass_time()
    assert home.lit()[LAMP] == 60 and rows(home)[name(home, LAMP)]["by"] == "someone"
    put(home, LAMP, level=30)
    home.web.post("/api/rooms/studio/switch", json={"mode": "off"})
    home.heard()
    assert not any(home.lit().values())
    put(home, LAMP, level=30)  # one lamp on in a room that's switched off
    assert home.lit() == {CEILING: 0, LAMP: 30, STRIP: 0, SOCKET: 0}


def test_it_survives_a_restart(home):
    sit_down(home)
    put(home, LAMP, level=20)
    from lantern.remote import Remote
    home.rt.punches.clear()
    Remote(home.rt)
    assert home.rt.punches["studio"][name(home, LAMP)].level == 20


def test_it_counts_as_what_you_like(home):
    sit_down(home)
    put(home, LAMP, level=20)
    kept = home.rt.echo.get_correction(1)
    assert (kept["kind"], kept["actor"], kept["to_pct"]) == ("user", "you", 20) and kept["context"]["normal_pct"] > 50
    assert home.rt.bridge._set_by[LAMP] == "user" and home.rt.bridge._set_by[CEILING] == "lantern"
    put(home, LAMP)
    assert home.rt.bridge._set_by[LAMP] == "lantern"


def test_home_assistant_refusing_once_is_not_the_end_of_it(home):
    sit_down(home)
    home.house.refuse = 1
    put(home, LAMP, level=25)
    home.pass_time()
    assert home.lit()[LAMP] == 25


def test_a_room_left_alone_is_left_alone(home):
    sit_down(home)
    home.web.post("/api/rooms/studio/switch", json={"mode": "alone"})
    assert "leave this light alone" in put(home, LAMP, ok=400, level=20)
    assert home.web.post("/api/rooms/studio/lights", json={"light": "nope", "level": 5}).status_code == 404


def test_letting_it_off_dry_run(start):  # noqa: F811
    house = FakeHouse(Clock(EVENING))
    home = start(house)
    home.web.post("/api/house/dry_run", json={"on": True})
    n = len(home.asked())
    sit_down(home)
    put(home, LAMP, level=20)
    assert home.asked()[n:] == [] and not any(home.lit().values())
    r = home.web.post("/api/house/dry_run", json={"on": False, "rooms": ["studio"]}).json()
    home.heard()
    assert r == {"dry_run": False, "left_alone": []}
    assert home.lit()[LAMP] == 20 and home.lit()[CEILING] > 20  # what it only said before, it does now
    assert home.web.post("/api/house/dry_run", json={"on": False, "rooms": []}).json()["left_alone"] == ["studio"]
    n = len(home.asked())
    leave(home)
    assert home.asked()[n:] == [] and home.lit()[LAMP] == 20
    home.web.post("/api/house/dry_run", json={"on": False, "rooms": ["studio"]})
    home.heard()
    assert not any(home.lit().values())


def test_dry_run_is_remembered_until_home_assistant_says_otherwise(start, monkeypatch):  # noqa: F811
    from lantern import main
    home = start(FakeHouse(Clock(EVENING)))
    home.web.post("/api/house/dry_run", json={"on": True})

    def restarted(option):
        monkeypatch.setenv("LANTERN_DRY_RUN", option)
        rt = main.EngineRuntime()
        rt.echo.close()
        return rt.bridge.dry_run

    assert restarted("false") is True   # the option is still what it was when you chose
    home.web.post("/api/house/dry_run", json={"on": False})
    assert restarted("false") is False
    assert restarted("true") is True    # changed there since: that counts
