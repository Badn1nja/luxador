"""States found in the history: what you do with each light, never copied from Adaptive Lighting or from Lantern itself."""

from datetime import datetime, timedelta, timezone

import pytest
from synth import household
from test_history_groundwork import client  # noqa: F401  (fixture)
from test_intentions import LEAN, TUE, _change, _ctx, _step, _with, eng, store  # noqa: F401  (fixtures)
from test_standard import bundle  # noqa: F401  (fixture)

from lantern import datalab as d
from lantern import main as lux_main
from lantern.found import MIN_DAYS, candidate, find, pick
from lantern.intentions import IntentionError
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
    assert _cand([s for k in range(MIN_DAYS - 1) for s in _evening(k)]) is None
    brief = [s for k in range(2) for s in _evening(k)] + _evening(2, n=2)
    assert _cand(brief) is None  # ten minutes isn't a third day
    assert _cand([s for k in range(4) for s in _evening(k)], plan=lambda t, s: {"lamp": 0.0, "spot": 0.0}) is None


def test_days_that_disagree_are_not_averaged():
    c = _cand([s for k in range(6) for s in _evening(k, lamp=90.0 if k % 2 else 15.0)])
    assert _light(c)["level"] is None
    c = _cand([s for k in range(6) for s in _evening(k, lamp=30.0 if k % 2 else 0.0)])
    assert _light(c)["use"] == "varies"


def test_only_what_differs_from_your_usual_is_asked():
    """Always at 60 % is just how you like the room; the evening at 20 % is something."""
    day = [{**s, "state": 1, "media": 0} for k in range(5) for s in _evening(k, lamp=60.0, start=14 * 60, n=48)]
    film = [s for k in range(5) for s in _evening(k, lamp=20.0)]
    model = {"zones": ["sofa"], "states": [PATTERN, {"id": 1, "centroid": [9.0], "keys": [[9.0]]}]}
    args = (["lamp", "spot"], {"lamp", "spot"}, lambda t, s: {"lamp": 100.0, "spot": 100.0}, True)
    out = find(day + film, model, *args, [])
    assert [c["key"] for c in out] == [[0.0]] and _light(out[0], "spot")["usual"] and not _light(out[0])["usual"]
    assert find(day, model, *args, []) == []
    assert find(day + film, model, *args, [[[0.1]]]) == []  # named or dismissed, and slightly moved since
    assert find([{**s, "occupied": 0} for s in day + film], model, *args, []) == []
    assert find([{**s, "intent": "sleep"} for s in film] + day, model, *args, []) == []
    assert pick(out, [0.1]) and pick(out, [5.0]) is None


def test_an_unfamiliar_situation_is_not_forced_into_the_nearest_pattern():
    slots = [s for k in range(10) for s in _evening(k)] + \
            [{**s, "media": 0} for k in range(10) for s in _evening(k, start=9 * 60, sun_elev=20.0)]
    model = discover_states(slots, 6)
    assert assign_state(model, slots[5]) is not None
    assert assign_state(model, {**slots[5], "minute_of_day": 3 * 60, "media": 0, "zones": [], "occupied": 0,
                                "sun_elev": -50.0}) is None


# ---------------------------------------------------------------- becoming a state

CAND = {"key": [0.0], "keys": [[0.0]], "days": 3, "at": "20:00", "tv": True, "dates": ["2026-11-10", "2026-11-17", "2026-11-24"],
        "lights": [{"light": "lamp", "use": "on", "level": 0.3}, {"light": "tvled", "use": "on", "level": 0.6},
                   {"light": "spot", "use": "off", "level": None}, {"light": "desk", "use": "varies", "level": None}]}


def test_naming_one_makes_a_state_with_a_level_per_light(eng, store):  # noqa: F811
    assert eng.adopt("r", CAND, name="TV evening") == {"id": "tv_evening", "name": "TV evening", "kept": []}
    i = eng.get("tv_evening")
    assert (i.share("r", "lamp"), i.share("r", "tvled"), i.share("r", "spot")) == (0.3, 0.6, None)
    assert i.share("r", "desk") == i.scale == 0.45 and not i.triggers  # nothing starts by itself
    assert i.patterns == {"r": [[0.0]]}
    assert [e["source"] for e in store.load_intention_log("r")] == ["named"] * 3
    for bad in ({"name": " "}, {"name": "Film"}, {"name": "normal"}):
        with pytest.raises(IntentionError):
            eng.adopt("r", CAND, **bad)
    with pytest.raises(KeyError):
        eng.adopt("r", CAND, iid="nope")


def test_adding_to_a_state_keeps_what_you_set(eng):  # noqa: F811
    eng.save("film", {"levels": {"r": {"lamp": 0.1}, "other": {"x": 0.5}}, "off": {"r": ["tvled"]}})
    assert eng.adopt("r", CAND, iid="film")["kept"] == ["lamp", "tvled"]
    f = eng.get("film")
    assert f.levels == {"r": {"lamp": 0.1}, "other": {"x": 0.5}} and set(f.off["r"]) == {"tvled", "spot"}
    assert f.scale == 0.15 and f.name == "Film"
    eng.adopt("r", {**CAND, "keys": [[5.0]]}, iid="film")
    assert eng.get("film").patterns["r"] == [[0.0], [5.0]]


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


def test_find_name_dismiss(lived_in):
    c, url = lived_in, "/api/rooms/lounge/found"
    found = c.get(url).json()["found"]
    assert [(f["when"].split(" ")[0], f["days"], f["tv"]) for f in found] == [("weekdays", 10, True), ("weekends", 4, True)]
    lights = {x["light"]: x["level"] for x in found[0]["lights"]}
    assert lights["overhead"] == pytest.approx(0.3, abs=0.03) and lights["loungetv"] == pytest.approx(0.6, abs=0.05)
    assert c.get("/api/rooms/lounge/intention").json()["found"] == 2

    assert c.post(url, json={"key": found[0]["key"], "name": "Film"}).status_code == 400  # there is one already
    out = c.post(url, json={"key": found[0]["key"], "id": "film"}).json()
    assert out["saved"]["name"] == "Film" and len(out["found"]) == 1
    film = next(i for i in c.get("/api/intentions").json()["intentions"] if i["id"] == "film")
    assert set(film["levels"]["lounge"]) == {"overhead", "loungetv"}
    out = c.post(url, json={"key": found[1]["key"]}).json()  # it's nothing
    assert out["saved"] is None and out["found"] == []

    lux_main.runtime.datalab.rebuild("lounge")  # renumbered; neither comes back
    assert c.get(url).json()["found"] == []
    assert "Film" in [s["name"] for s in c.get("/api/luxie/lounge/states").json()["states"]]
    assert c.post(url, json={"key": found[0]["key"], "name": "Again"}).status_code == 409


def test_with_adaptive_lighting_old_brightness_is_not_a_preference(lived_in):
    lux_main.runtime.bridge.states["switch.adaptive_lighting_lounge"] = {"state": "on", "attributes": {}}
    for f in lived_in.get("/api/rooms/lounge/found").json()["found"]:
        assert f["brightness_unsure"] and all(x["level"] is None for x in f["lights"])


def test_no_history_says_so(client):  # noqa: F811
    assert client.get("/api/rooms/lounge/found").json() == {"found": [], "more": 0, "days_of_history": 0}
