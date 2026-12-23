"""A room's states come from its history alone: never made up, never copied from Adaptive Lighting or Lantern itself."""

from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest
from synth import household
from test_history_groundwork import client  # noqa: F401  (fixture)
from test_intentions import LEAN, TUE, _change, _ctx, _step, _with, eng, store  # noqa: F401  (fixtures)
from test_standard import bundle  # noqa: F401  (fixture)

from lantern import datalab as d
from lantern import main as lux_main
from lantern.found import MIN_DAYS, auto_name, candidate, find, pick
from lantern.intentions import IntentionError
from lantern.models import RoomInputs
from lantern.states import assign_state, discover_states

PATTERN = {"id": 0, "centroid": [0.0], "keys": [[0.0]]}


def _evening(day, lamp=30.0, by=None, spot=0.0, n=24, start=20 * 60, **kw):
    at = datetime(2026, 11, 2) + timedelta(days=day, minutes=start)
    out = []
    for k in range(n):
        t = at + timedelta(minutes=5 * k)
        s = {"slot": t.strftime("%Y-%m-%dT%H:%M"), "minute_of_day": t.hour * 60 + t.minute, "weekday": t.weekday(),
             "daytype": "weekend" if t.weekday() > 4 else "weekday", "occupied": 1, "media": 1, "zones": ["sofa"],
             "sun_elev": -20.0, "lights": {"lamp": lamp, "spot": spot}, "state": 0, **kw}
        if by:
            s["set_by"] = {"lamp": by, "spot": by}
        out.append(s)
    return out


def _cand(slots, known=True, plan=None):
    return candidate(PATTERN, slots, ["sofa"], ["lamp", "spot"], {"lamp", "spot"},
                     plan or (lambda t, s: {"lamp": 100.0, "spot": 100.0}), known)


def _light(c, name="lamp"):
    return next(x for x in c["lights"] if x["light"] == name)


def test_each_light_is_a_share_of_what_the_curve_would_have_given():
    slots = [s for k in range(4) for s in _evening(k, lamp=30.0 if k % 2 else 15.0)]
    c = _cand(slots, plan=lambda t, s: {"lamp": 100.0 if t.day % 2 else 50.0, "spot": 80.0})
    assert _light(c)["level"] == pytest.approx(0.3, abs=0.01)  # 15 of 50 and 30 of 100 are the same habit
    assert _light(c, "spot") == {"light": "spot", "use": "off", "level": None}
    assert c["days"] == 4 and c["tv"] and c["at"].startswith("20:5")


@pytest.mark.parametrize("by,known,level", [
    ("user", False, 0.3), ("integration", False, 0.3),       # someone set it: that's a preference
    (None, True, 0.3),                                        # unknown, but nothing else sets levels here
    (None, False, None), ("adaptive_lighting", True, None), ("automation", True, None)])
def test_brightness_is_only_learned_from_people(by, known, level):
    c = _cand([s for k in range(4) for s in _evening(k, by=by)], known)
    assert _light(c)["use"] == "on" and _light(c)["level"] == level
    assert c["brightness_unsure"] is (level is None)


def test_lantern_never_learns_from_itself():
    assert _cand([s for k in range(4) for s in _evening(k, by="lantern")])["lights"] == []


def test_too_few_days_or_a_bright_room_say_nothing():
    assert _cand([s for k in range(MIN_DAYS - 1) for s in _evening(k)]) == "few"
    brief = [s for k in range(2) for s in _evening(k)] + _evening(2, n=2)
    assert _cand(brief) == "few"  # ten minutes isn't a third day
    assert _cand([s for k in range(4) for s in _evening(k)], plan=lambda t, s: {"lamp": 0.0, "spot": 0.0}) == "bright"


def test_days_that_disagree_are_not_averaged():
    c = _cand([s for k in range(6) for s in _evening(k, lamp=90.0 if k % 2 else 15.0)])
    assert _light(c)["level"] is None
    c = _cand([s for k in range(6) for s in _evening(k, lamp=30.0 if k % 2 else 0.0)])
    assert _light(c)["use"] == "varies"


def test_the_day_is_made_of_states():
    """Every state is listed, whether it differs from your usual or not, and the rows add up to the whole day."""
    day = [{**s, "state": 1, "media": 0} for k in range(5) for s in _evening(k, lamp=60.0, start=14 * 60, n=48)]
    film = [s for k in range(5) for s in _evening(k, lamp=20.0)]
    out_ = [{**s, "occupied": 0, "state": 2} for k in range(5) for s in _evening(k, start=9 * 60)]
    bed = [{**s, "intent": "sleep", "state": 3} for k in range(5) for s in _evening(k, start=2 * 60)]
    model = {"zones": ["sofa"], "states": [PATTERN, *({"id": n, "centroid": [9.0 * n], "keys": [[9.0 * n]]} for n in (1, 2, 3))]}
    args = (["lamp", "spot"], {"lamp", "spot"}, lambda t, s: {"lamp": 100.0, "spot": 100.0}, True)
    out = find(day + film + out_ + bed, model, *args)
    assert [(s["name"], s["stands_out"]) for s in out["states"]] == [
        ("Weekday afternoon, sofa", False), ("Weekday evening, TV and sofa", True)]
    assert _light(out["states"][1], "spot")["usual"] and not _light(out["states"][1])["usual"]
    assert {o["kind"] for o in out["other"]} == {"empty", "asleep"}
    for h in (2, 10, 15, 21):
        assert sum(r["hours"][h] for r in out["states"] + out["other"]) == pytest.approx(1.0)
    assert pick(out["states"], [0.1])["tv"] and pick(out["states"], [5.0]) is None


def test_patterns_that_are_one_thing_are_one_state():
    weekday = [s for k in (0, 1, 2, 3) for s in _evening(k, lamp=30.0)]
    weekend = [{**s, "state": 1} for k in (5, 6, 12) for s in _evening(k, lamp=33.0, start=20 * 60 + 30)]
    morning = [{**s, "state": 2} for k in range(4) for s in _evening(k, lamp=30.0, start=7 * 60)]
    model = {"zones": ["sofa"], "states": [PATTERN, *({"id": n, "centroid": [9.0 * n], "keys": [[9.0 * n]]} for n in (1, 2))]}
    args = (["lamp", "spot"], {"lamp", "spot"}, lambda t, s: {"lamp": 100.0, "spot": 100.0}, True)
    out = find(weekday + weekend + morning, model, *args)["states"]
    assert [(s["name"], s["days"], s["patterns"]) for s in out] == [
        ("Late evening, TV and sofa", 7, [0, 1]), ("Weekday early morning, TV and sofa", 4, [2])]
    dim = [{**s, "lights": {"lamp": 10.0, "spot": 0.0}} for s in weekend]
    assert Counter(len(s["patterns"]) for s in find(weekday + dim + morning, model, *args)["states"]) == {1: 3}
    # ...unless you said they're the same: then they are, and the light that differs is left alone, not averaged
    both = find(weekday + dim + morning, model, *args, [("film", [[0.0], [9.0]])])["states"][0]
    assert both["id"] == "film" and both["patterns"] == [0, 1] and _light(both)["level"] is None


def test_names_say_what_it_is():
    assert auto_name(20 * 60, "TV", ["sofa"]) == "Evening, TV and sofa"
    assert auto_name(20 * 60, "music", ["sofa"]) == "Evening, music and sofa"
    assert auto_name(8 * 60, "", [], "Weekday") == "Weekday early morning"
    assert auto_name(23 * 60, "", ["desk_left"], "Weekend") == "Weekend late evening, desk left"


def test_an_unfamiliar_situation_is_not_forced_into_the_nearest_pattern():
    slots = [s for k in range(10) for s in _evening(k)] + \
            [{**s, "media": 0} for k in range(10) for s in _evening(k, start=9 * 60, sun_elev=20.0)]
    model = discover_states(slots, 6)
    assert assign_state(model, slots[5]) is not None
    assert assign_state(model, {**slots[5], "minute_of_day": 3 * 60, "media": 0, "zones": [], "occupied": 0,
                                "sun_elev": -50.0}) is None


# ---------------------------------------------------------------- becoming a state

CAND = {"key": [0.0], "keys": [[0.0]], "name": "Late evening, TV", "days": 3, "at": "20:00", "tv": True,
        "dates": ["2026-11-10", "2026-11-17", "2026-11-24"],
        "lights": [{"light": "lamp", "use": "on", "level": 0.3}, {"light": "tvled", "use": "on", "level": 0.6},
                   {"light": "spot", "use": "off", "level": None}, {"light": "desk", "use": "varies", "level": None}]}


def test_saving_one_keeps_what_was_learned_for_each_light(eng, store):  # noqa: F811
    i = eng.adopt("r", CAND, name="TV evening")
    assert (i.id, i.name, i.auto, i.triggers) == ("tv_evening", "TV evening", False, [])  # nothing starts by itself
    assert (i.share("r", "lamp"), i.share("r", "tvled"), i.share("r", "spot")) == (0.3, 0.6, None)
    assert i.share("r", "desk") == i.share("r", "new lamp") == 1.0  # not learned, so it follows the curve
    assert [e["source"] for e in store.load_intention_log("r")] == ["named"] * 3
    assert eng.adopt("r", {**CAND, "keys": [[9.0]]}).name == "Late evening, TV"  # its own name will do
    for bad in ({"name": "tv EVENING"}, {"name": "normal"}):
        with pytest.raises(IntentionError):
            eng.adopt("r", CAND, **bad)
    assert eng.adopt("bedroom", CAND, name="TV evening").id == "tv_evening_bedroom"  # another room may have one too
    with pytest.raises(KeyError):
        eng.adopt("r", CAND, iid="nope")


def test_it_follows_the_history_but_never_over_your_own_settings(eng):  # noqa: F811
    eng.adopt("r", CAND, name="TV evening")
    eng.set_light("r", "tv_evening", "lamp", 0.1)
    eng.set_light("r", "tv_evening", "spot", 0.5)
    seen = {**CAND, "id": "tv_evening", "lights": [
        {"light": "lamp", "use": "on", "level": 0.4}, {"light": "tvled", "use": "on", "level": 0.5}]}
    moved = eng.refresh("r", [seen])
    assert moved == ["TV evening: lamp is now 40% (was 30%)", "TV evening: tvled is now 50% (was 60%)"]
    i = eng.get("tv_evening")
    assert (i.share("r", "lamp"), i.share("r", "tvled"), i.share("r", "spot")) == (0.1, 0.5, 0.5)
    assert eng.refresh("r", [seen]) == []
    assert eng.set_light("r", "tv_evening", "lamp", None).share("r", "lamp") == 0.4  # back to what was learned
    assert eng.set_light("r", "tv_evening", "tvled", 0).share("r", "tvled") is None
    eng.refresh("r", [{**seen, "lights": [{"light": "lamp", "use": "varies", "level": None}]}])
    assert eng.get("tv_evening").share("r", "lamp") == 1.0  # you no longer agree with yourself: follow the curve


def test_an_automatic_name_follows_the_history_until_you_pick_one(eng):  # noqa: F811
    seen = _cand([s for k in range(4) for s in _evening(k)])
    seen = {**seen, "auto_name": "Weekday evening, sofa", "name": "Weekday evening, sofa"}
    i = eng.adopt("r", seen)
    now = {**seen, "id": i.id, "auto_name": "Evening, sofa"}
    assert eng.refresh("r", [now]) == ["Weekday evening, sofa is now called Evening, sofa"]
    assert eng.get(i.id).name == "Evening, sofa"
    eng.save(i.id, {"auto": True})  # using it isn't naming it
    eng.save(i.id, {"name": "Film"})
    assert eng.refresh("r", [{**now, "auto_name": "Late evening, sofa"}]) == [] and eng.get(i.id).name == "Film"

def test_the_engine_gives_each_light_its_own_share(bundle):  # noqa: F811
    plain = _with(bundle, None).roles
    ev = _with(bundle, {**LEAN, "scale": 1.0, "levels": {"overhead": 0.3}}).roles
    assert abs(ev["overhead"].brightness_pct - plain["overhead"].brightness_pct * 0.3) <= 1
    assert ev["loungetv"].brightness_pct == plain["loungetv"].brightness_pct


def test_named_days_are_recognised_next_time(eng):  # noqa: F811
    eng.adopt("r", CAND, name="TV evening")
    q = _change(eng, TUE.replace(hour=20), 24, media="playing")  # lamp to 24 of 80 = 30 %, a Tuesday with the TV on
    assert q and q["name"] == "TV evening"


def test_a_suggestion_is_about_the_light_you_changed(eng, store):  # noqa: F811
    eng.save("relax", {"levels": {"r": {"lamp": 0.5}}})
    now = datetime.now(timezone.utc)
    for k in range(3):
        at = now + timedelta(days=k + 1)
        store.record_correction("r", "lamp", "light.a", "user", "who", 40, 16, context=_ctx(at, intention="relax"), ts=at)
    s = eng.suggestions("r")
    assert [(x["id"], x["light"], x["from"], x["to"]) for x in s] == [("relax", "lamp", 0.5, 0.2)]
    with pytest.raises(KeyError):
        eng.settle_suggestion("r", "relax", True)  # the whole state was never in question
    eng.settle_suggestion("r", "relax", True, "lamp")
    assert eng.get("relax").levels["r"]["lamp"] == 0.2 and eng.get("relax").scale == 0.5 and eng.suggestions("r") == []


# ---------------------------------------------------------------- end to end, on two weeks of history

@pytest.fixture
def lived_in(client, monkeypatch):  # noqa: F811
    rt = lux_main.runtime
    rows = d.normalize_history(household())
    rt.echo.store_history(rows)
    monkeypatch.setattr(rt.datalab, "now", lambda: d.parse_ts(max(r[1] for r in rows)), raising=False)
    rt.datalab.rebuild("lounge")
    return client


URL = "/api/rooms/lounge/states"


def _names(c):
    return [s["name"] for s in c.get(URL).json()["states"]]


def test_the_states_of_a_room(lived_in):
    c = lived_in
    page = c.get(URL).json()
    tv = [s for s in page["states"] if "TV" in s["name"]]
    assert tv and all(s["stands_out"] and s["days"] >= 4 and s["id"] is None and not s["use"] for s in tv)
    lights = {x["light"]: x["learned"] for x in tv[0]["lights"]}
    assert lights["overhead"] == pytest.approx(0.3, abs=0.04) and lights["loungetv"] == pytest.approx(0.6, abs=0.06)
    assert not any(n in ("Yoga", "Film", "Relax", "Automatic") for n in _names(c))
    assert {o["kind"] for o in page["other"]} >= {"empty"}
    for h in range(24):
        assert sum(r["hours"][h] for r in page["states"] + page["other"]) == pytest.approx(1.0, abs=0.05)


def test_changing_one_saves_it(lived_in):
    c, tv = lived_in, next(s for s in lived_in.get(URL).json()["states"] if "TV" in s["name"])
    ref = {"key": tv["key"]}
    assert c.post(URL, json={**ref, "name": " "}).status_code == 400
    out = c.post(URL, json={**ref, "name": "Film night", "use": True}).json()["states"]
    film = next(s for s in out if s["name"] == "Film night")
    assert film["use"] and film["id"] == "film_night" and film["named"] and film["days"] == tv["days"]
    assert [x["learned"] for x in film["lights"]] == [x["learned"] for x in tv["lights"]]
    c.post(URL, json={"id": "film_night", "lights": {"overhead": 0.2}})
    rt = lux_main.runtime
    rt.datalab.rebuild("lounge")  # renumbered, still there, still yours
    film = next(s for s in c.get(URL).json()["states"] if s["id"] == "film_night")
    assert next(x["yours"] for x in film["lights"] if x["light"] == "overhead") == 0.2
    usual = next(s for s in c.get(URL).json()["states"] if s["id"] is None)
    assert c.post(URL, json={"key": usual["key"], "name": "film NIGHT"}).status_code == 400
    c.post(URL, json={"key": usual["key"], "same_as": {"id": "film_night"}})
    assert usual["name"] not in _names(c)
    assert c.delete(f"{URL}/film_night").status_code == 200  # forgetting puts both back as they were found
    assert "Film night" not in _names(c) and usual["name"] in _names(c)
    assert c.post(URL, json={"key": [99.0], "name": "x"}).status_code == 409
    assert c.post(URL, json={"id": "nope", "name": "x"}).status_code == 404


def test_hiding_one_lasts_and_can_be_undone(lived_in):
    c, tv = lived_in, next(s for s in lived_in.get(URL).json()["states"] if "TV" in s["name"])
    out = c.post(URL, json={"key": tv["key"], "hide": True}).json()
    assert tv["name"] not in [s["name"] for s in out["states"]] and tv["name"] in [s["name"] for s in out["hidden"]]
    lux_main.runtime.datalab.rebuild("lounge")
    assert tv["name"] not in _names(c)
    assert tv["name"] in [s["name"] for s in c.post(URL, json={"key": tv["key"], "hide": False}).json()["states"]]


def test_home_says_what_the_room_looks_like_and_can_hold_one(lived_in, monkeypatch):
    c, rt, now = lived_in, lux_main.runtime, "/api/rooms/lounge/state/now"
    tv = next(s for s in c.get(URL).json()["states"] if "TV" in s["name"])
    pattern = next(st for st in rt.datalab.states("lounge")["states"] if st["keys"][0] in
                   next(s for s in rt.found.all("lounge") if s["key"] == tv["key"])["keys"])
    rt.sim_overrides["lounge"] = RoomInputs(occupied=True, ambient_lux=1.0)
    monkeypatch.setattr(rt, "live_state", lambda room: {**pattern})
    got = c.get(now).json()
    assert got["looks_like"]["name"] == tv["name"] and not got["looks_like"]["use"] and got["active"] is None
    assert tv["name"] in [o["name"] for o in got["options"]]
    got = c.post(now, json={"key": tv["key"]}).json()  # holding one you never saved just works
    assert got["active"]["name"] == tv["name"] and got["active"]["source"] == "chosen"
    assert c.post(now, json={"id": "normal"}).json()["active"]["name"] == "Just the curve"
    assert c.post(now, json={}).json()["active"] is None
    assert c.get("/api/overview").json()["rooms"][0]["state"]["looks_like"]["name"] == tv["name"]


def test_remembering_the_lights_as_they_are(client):  # noqa: F811
    rt = lux_main.runtime
    url = f"{URL}/remember"
    assert client.post(url, json={"name": "Reading"}).status_code == 400  # nobody in, nothing on
    rt.sim_overrides["lounge"] = RoomInputs(occupied=True, ambient_lux=1.0)
    normal = rt.normal_level("lounge", "overhead")
    for r, ents in rt.rooms["lounge"].bulbs.items():
        for e in ents:
            rt.bridge.states[e] = {"state": "on", "attributes": {"brightness": normal * 2.55 / 2}} if r == "overhead" else \
                {"state": "off", "attributes": {}}
    s = client.post(url, json={"name": "Reading"}).json()["states"][0]
    yours = {x["light"]: x["yours"] for x in s["lights"]}
    assert s["name"] == "Reading" and yours["overhead"] == pytest.approx(0.5, abs=0.02) and yours["shoelight"] == 0.0
    assert client.post(url, json={"name": "reading"}).status_code == 400


def test_with_adaptive_lighting_old_brightness_is_not_a_preference(lived_in):
    lux_main.runtime.bridge.states["switch.adaptive_lighting_lounge"] = {"state": "on", "attributes": {}}
    page = lived_in.get(URL).json()
    assert page["states"] and page["brightness_unsure"]
    assert all(x["learned"] in (None, 0.0) for s in page["states"] for x in s["lights"])


def test_no_history_means_no_states(client):  # noqa: F811
    page = client.get(URL).json()
    assert (page["states"], page["days"]) == ([], 0)


# ---------------------------------------------------------------- proving itself
def _proof(slots):
    c = _cand(slots)
    return c["right"], c["tried"]


def test_a_day_is_judged_by_the_other_days():
    same = [s for k in range(8) for s in _evening(k)]
    assert _proof(same) == (8, 8)
    assert _proof(same + _evening(8, lamp=90.0)) == (8, 9)                       # one evening it was bright instead
    assert _proof(same + _evening(8, lamp=0.0)) == (8, 9)                        # or off
    assert _proof([s for k in range(8) for s in _evening(k, by="lantern")]) == (0, 0)  # its own work proves nothing
    assert _proof([s for k in range(8) for s in _evening(k, by="user")] + _evening(8, lamp=90.0, by="lantern")) == (8, 8)


def test_only_the_recent_days_count():
    changed = [s for k in range(30) for s in _evening(k, lamp=90.0 if k < 6 else 30.0)]
    assert _proof(changed) == (14, 14)


def test_habits_that_differ_from_day_to_day_prove_nothing():
    c = _cand([s for k in range(10) for s in _evening(k, lamp=90.0 if k % 2 else 15.0, spot=0.0 if k % 2 else 60.0)])
    assert c["tried"] == 0 or c["right"] < 0.8 * c["tried"] or not any(x["level"] or x["use"] == "off" for x in c["lights"])
