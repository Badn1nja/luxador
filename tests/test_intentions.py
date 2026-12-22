"""Intentions: a lean on the curve, who gets to choose, and a guess engine that only listens to people and only asks."""

from datetime import datetime, timedelta, timezone

import pytest
from test_history_groundwork import client  # noqa: F401  (fixture)
from test_standard import _eval, _house, bundle  # noqa: F401  (fixture)

from lantern import main as lux_main
from lantern.echo import EchoStore
from lantern.intentions import MAX_HOURS, Intention, IntentionEngine, IntentionError, Trigger
from lantern.models import RoomInputs
from lantern.resolver import resolve_room

TUE = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)  # a Tuesday
LEAN = {"id": "relax", "name": "Relax", "scale": 0.5, "kelvin_offset": -400, "off": []}


def _ctx(at, media="off", normal=80, **kw):
    return {"local": at.strftime("%Y-%m-%dT%H:%M"), "media": media, "normal_pct": normal, **kw}


@pytest.fixture
def store(tmp_path):
    return EchoStore(tmp_path / "t.db")


THREE = [("yoga", 0.75, -300, 30), ("film", 0.15, -600, 20), ("relax", 0.5, -400, 10)]


@pytest.fixture
def eng(store):
    """An engine with three states someone saved. There are none to begin with."""
    e = IntentionEngine(store)
    assert e.all() == []
    for iid, scale, kelvin, prio in THREE:
        e.save(iid, {"scale": scale, "kelvin_offset": kelvin, "priority": prio})
    return e


def _step(eng, at, occupied=True, media="off", states=None, looks_like=None):
    return eng.step("r", occupied, media, states or {}, _ctx(at, media), at, looks_like)


def _change(eng, at, to_pct, kind="user", **ctx):
    """Someone (or something) sets a light; the engine looks at it once they've stopped fiddling."""
    cid = eng.store.record_correction("r", "lamp", "light.a", kind, "who", 80, to_pct, context=_ctx(at, **ctx), ts=at)
    eng.person_changed("r", cid, at)
    _step(eng, at + timedelta(seconds=30))
    return eng.question("r")


def _session(eng, at, iid):
    eng.choose("r", iid, now=at)
    _step(eng, at)
    _step(eng, at + timedelta(hours=1), occupied=False)


# ---------------------------------------------------------------- the lean

def _with(bundle, intention, now=datetime(2026, 11, 26, 19, 0), overrides=None, weights=None, **inp):  # noqa: F811
    schemas, rooms = bundle
    base = dict(occupied=True, ambient_lux=5.0, zones={"desk_kwn": False, "sofa": True}, darkness=1.0)
    return resolve_room(rooms["lounge"], schemas, RoomInputs(**{**base, **inp}), now, house=_house(rooms, overrides),
                        overlay_weights=weights or {}, intention=intention)


def test_it_is_a_share_of_what_the_room_needs(bundle):  # noqa: F811
    for d in (1.0, 0.6):
        plain, lean = (_with(bundle, i, darkness=d).roles["overhead"] for i in (None, LEAN))
        assert abs(lean.brightness_pct - plain.brightness_pct / 2) <= 1
        assert lean.color.kelvin == plain.color.kelvin - 400
    assert "intention" in [t["stage"] for t in lean.breakdown.trace]
    assert all(r.brightness_pct == 0 for r in _with(bundle, LEAN, darkness=0.0).roles.values())  # bright room: still off
    assert all(r.brightness_pct == 0 for r in _with(bundle, LEAN, occupied=False).roles.values())


def test_night_cap_off_lights_and_switches(bundle):  # noqa: F811
    night = _with(bundle, {**LEAN, "scale": 1.5}, now=datetime(2026, 11, 26, 23, 30))
    assert max(r.brightness_pct for r in night.roles.values()) <= 35
    ev = _with(bundle, {**LEAN, "off": ["loungetv"]}, zones={"desk_kwn": True, "sofa": True})
    assert ev.roles["loungetv"].brightness_pct == 0 and ev.roles["overhead"].brightness_pct == 50
    assert ev.roles["kw_desk_led"].brightness_pct == 100  # an on/off light has no "half"


def test_the_tv_layer_steps_aside_but_bedtime_does_not(bundle):  # noqa: F811
    w = {"tv_watching": 1.0, "bedtime": 0.0}
    assert _with(bundle, None, weights=w).active_overlays == ["tv_watching"]
    film = _with(bundle, LEAN, weights=w)
    assert film.active_overlays == [] and film.roles["overhead"].brightness_pct == 50  # not dimmed twice
    assert _with(bundle, LEAN, weights={"bedtime": 1.0}).roles["overhead"].brightness_pct == 0


# ---------------------------------------------------------------- triggers and choices

def test_triggers():
    fires = lambda t, at=TUE, media="off", states=None, room="r": bool(t.fires(room, media, states or {}, at))  # noqa: E731
    assert fires(Trigger(kind="media"), media="playing") and not fires(Trigger(kind="media"), media="paused")
    assert not fires(Trigger(kind="media", room="other"), media="playing")
    sw = Trigger(kind="entity", entity="input_boolean.yoga")
    assert fires(sw, states={"input_boolean.yoga": {"state": "on"}}) and not fires(sw)
    late = Trigger(kind="schedule", days=[1], start="22:00", end="01:00")
    assert fires(late, TUE.replace(hour=23)) and fires(late, TUE.replace(day=2, hour=0))  # Tuesday's small hours
    assert not fires(late, TUE.replace(hour=0)) and not fires(late, TUE.replace(day=2, hour=23))
    for bad in ({"kind": "entity"}, {"kind": "schedule", "start": "25:00"}, {"kind": "schedule", "days": [7]}):
        with pytest.raises(ValueError):
            Trigger(**bad)


def test_a_choice_beats_triggers_until_the_room_empties(eng):
    eng.save("film", {"triggers": [{"kind": "media"}]})
    assert _step(eng, TUE, media="playing") and eng.active("r")["id"] == "film"
    eng.choose("r", "yoga", now=TUE)
    _step(eng, TUE, media="playing")
    assert eng.active("r")["id"] == "yoga"
    eng.choose("r", "normal", now=TUE)  # "no, just normal light" also holds off the trigger
    _step(eng, TUE, media="playing")
    assert (eng.active("r")["id"], eng.active("r")["scale"]) == ("normal", 1.0)
    _step(eng, TUE, occupied=False)
    _step(eng, TUE, media="playing")
    assert eng.active("r")["source"] == "trigger"
    _step(eng, TUE)
    assert eng.active("r") is None


def test_a_choice_survives_a_restart_but_not_the_night(eng, store):
    eng.choose("r", "relax", now=TUE)
    _step(eng, TUE)
    again = IntentionEngine(store)
    _step(again, TUE + timedelta(minutes=1), occupied=False)  # presence sensors not back yet
    _step(again, TUE + timedelta(minutes=2))
    assert again.active("r")["id"] == "relax"
    assert len(store.load_intention_log("r")) == 1  # still the same evening
    _step(again, TUE + timedelta(hours=MAX_HOURS, minutes=1))
    assert again.active("r") is None and store.load_intention_log("r")[0]["end_ts"]


def test_a_recognised_state_only_sets_the_lights_if_you_said_so(eng):
    at = lambda s: TUE + timedelta(seconds=s)  # noqa: E731
    for s in (0, 130):
        _step(eng, at(s), looks_like="film")
    assert eng.active("r") is None
    eng.save("film", {"auto": True})
    _step(eng, at(140), looks_like="film")
    assert (eng.active("r")["id"], eng.active("r")["source"]) == ("film", "recognised")
    _step(eng, at(150))  # looks like nothing for a moment: no flicker
    assert eng.active("r")["id"] == "film"
    _step(eng, at(160), looks_like="film")
    _step(eng, at(170))
    _step(eng, at(280))
    assert eng.active("r")["id"] == "film"
    _step(eng, at(300))
    assert eng.active("r") is None
    eng.choose("r", "yoga", now=at(300))
    for s in (310, 500):
        _step(eng, at(s), looks_like="film")
    assert eng.active("r")["id"] == "yoga"  # a person's choice still wins


def test_a_state_belongs_to_the_rooms_it_was_seen_in(eng):
    eng.save("film", {"learned": {"other": {"lamp": 0.2}}, "triggers": [{"kind": "media"}]})
    _step(eng, TUE, media="playing")
    assert eng.active("r") is None and "film" not in [i.id for i in eng.here("r")] and "film" in [i.id for i in eng.here("other")]


def test_the_made_up_states_of_old_versions_go_unless_you_changed_them(store):
    from lantern.intentions import KIND

    old = lambda iid, scale, k, **kw: store.put_structure(  # noqa: E731
        KIND, iid, {"id": iid, "name": iid.capitalize(), "scale": scale, "kelvin_offset": k, **kw})
    old("yoga", 0.75, -300)
    old("film", 0.15, -600, triggers=[{"kind": "media"}])
    old("relax", 0.4, -400)
    assert {i.id for i in IntentionEngine(store).all()} == {"film", "relax"}
    IntentionEngine(store).save("yoga", {"scale": 0.75, "kelvin_offset": -300})  # made by you, later: that one stays
    assert "yoga" in {i.id for i in IntentionEngine(store).all()}


def test_library_rules(eng, store):
    eng.remove("film")
    assert "film" not in [i.id for i in IntentionEngine(store).all()]  # a deleted one stays deleted
    for iid, fields in (("normal", {}), ("yoga", {"scale": 9}), ("yoga", {"triggers": [{"kind": "entity"}]})):
        with pytest.raises(IntentionError):
            eng.save(iid, fields)
    with pytest.raises(ValueError):
        Intention(id="Bad Id", name="x")


# ---------------------------------------------------------------- guessing

def test_yoga_is_asked_after_a_few_tuesdays_and_never_assumed(eng):
    assert _change(eng, TUE, 60) is None  # 60 % alone could mean anything
    for week in (1, 2):
        _session(eng, TUE + timedelta(weeks=week), "yoga")
    now = TUE + timedelta(weeks=3)
    q = _change(eng, now, 60)
    assert q["id"] == "yoga" and any("Tuesday" in w for w in q["why"])
    assert eng.active("r") is None  # asked, not switched
    eng.answer("r", True, now=now)
    _step(eng, now)
    assert eng.active("r")["id"] == "yoga" and eng.question("r") is None


def test_only_people_are_clues(eng):
    for week in (1, 2, 3):
        _session(eng, TUE + timedelta(weeks=week), "yoga")
    for n, kind in enumerate(("integration", "automation", "adaptive_lighting")):
        assert _change(eng, TUE + timedelta(weeks=4, minutes=5 * n), 60, kind=kind) is None


def test_time_and_level_must_fit_and_no_is_remembered(eng):
    for week in (1, 2):
        _session(eng, TUE + timedelta(weeks=week), "yoga")
    w3 = TUE + timedelta(weeks=3)
    assert _change(eng, w3 - timedelta(hours=9), 60) is None    # Tuesday morning
    assert _change(eng, w3 - timedelta(hours=1), 5) is None     # far too dim for yoga
    assert _change(eng, w3, 60)["id"] == "yoga"
    eng.answer("r", False, now=w3)
    assert _change(eng, w3 + timedelta(weeks=1), 60)["id"] == "yoga"
    eng.answer("r", False, now=w3 + timedelta(weeks=1))
    assert _change(eng, w3 + timedelta(weeks=2), 60)["kind"] == "new"  # not yoga, but a habit: ask once if it has a name
    eng.answer("r", False, now=w3 + timedelta(weeks=2))
    assert _change(eng, w3 + timedelta(weeks=3), 60) is None    # and then leave them alone


def test_a_question_goes_away(eng):
    for week in (1, 2):
        _session(eng, TUE + timedelta(weeks=week), "yoga")
    now = TUE + timedelta(weeks=3)
    assert _change(eng, now, 60)
    _step(eng, now + timedelta(minutes=45))
    assert eng.question("r") is None


def test_a_repeated_unknown_change_can_be_named(eng):
    at = [TUE + timedelta(weeks=w) for w in range(4)]
    assert _change(eng, at[0], 24) is None and _change(eng, at[1], 25) is None
    q = _change(eng, at[2], 23)
    assert q["kind"] == "new" and q["scale"] == 0.3
    with pytest.raises(IntentionError):
        eng.answer("r", True, " ", now=at[2])
    assert eng.answer("r", True, "Reading", now=at[2]) == "reading"
    _step(eng, at[2] + timedelta(minutes=1))
    _step(eng, at[2] + timedelta(hours=1), occupied=False)
    assert _change(eng, at[3], 24)["id"] == "reading"  # and now it knows


# ---------------------------------------------------------------- learning each one's level

def test_changes_during_an_intention_tune_that_one_only(eng, store):
    for day in range(3):
        at = datetime.now(timezone.utc) + timedelta(minutes=5 * day + 1)
        store.record_correction("r", "lamp", "light.a", "user", "who", 40, 24, ts=at,
                                context=_ctx(TUE + timedelta(days=day), intention="relax"))
    s = eng.suggestions("r")
    assert [(x["id"], x["from"], x["to"], x["days"]) for x in s] == [("relax", 0.5, 0.3, 3)]
    assert eng.get("relax").scale == 0.5  # suggested, not applied
    eng.settle_suggestion("r", "relax", True)
    assert eng.get("relax").scale == 0.3 and eng.get("yoga").scale == 0.75 and eng.suggestions("r") == []


def test_mixed_changes_suggest_nothing(eng, store):
    for day, to in enumerate((10, 70, 12, 75)):  # half dim, half bright: the average would please nobody
        at = datetime.now(timezone.utc) + timedelta(minutes=5 * day + 1)
        store.record_correction("r", "lamp", "light.a", "user", "who", 40, to, ts=at,
                                context=_ctx(TUE + timedelta(days=day), intention="relax"))
    assert eng.suggestions("r") == []


# ---------------------------------------------------------------- the app

def test_api_round_trip(client):  # noqa: F811
    rt = lux_main.runtime
    rt.sim_overrides["lounge"] = RoomInputs(occupied=True, ambient_lux=1.0)
    url = "/api/rooms/lounge/state/now"
    assert client.get(url).json()["options"] == []  # nothing is made up
    before = client.get("/api/rooms/lounge/state").json()["evaluation"]["roles"]["overhead"]["brightness_pct"]
    rt.intentions.save("relax", {"scale": 0.5})
    assert client.post(url, json={"id": "relax"}).json()["active"]["why"] == "you chose it"
    after = client.get("/api/rooms/lounge/state").json()["evaluation"]["roles"]["overhead"]["brightness_pct"]
    assert before > 0 and abs(after - before / 2) <= 1
    first = rt.rooms["lounge"].bulbs["overhead"][0]
    rt._handle_external_light_change(first, 50, 30, "user", "ha_user:kim", "1")
    ctx = client.get("/api/luxie/lounge/corrections").json()["corrections"][0]["context"]
    assert ctx["intention"] == "relax" and ctx["normal_pct"] == before  # judged against the plain curve
    assert client.post(url, json={"id": None}).json()["active"] is None
    assert client.post(url, json={"id": "nope"}).status_code == 404
    assert client.post("/api/rooms/lounge/guess", json={"yes": True}).status_code == 409
    states = "/api/rooms/lounge/states"
    out = client.post(states, json={"id": "relax", "lights": {"loungetv": 0, "overhead": 0.4}}).json()["states"][0]
    assert {x["light"]: x["yours"] for x in out["lights"] if x["yours"] is not None} == {"loungetv": 0.0, "overhead": 0.4}
    assert client.post(states, json={"id": "relax", "lights": {"overhead": 7}}).status_code == 400
    assert client.post(states, json={"id": "relax", "lights": {"nope": 0.5}}).status_code == 400
    assert client.delete(f"{states}/relax").json()["states"] == [] and client.delete(f"{states}/relax").status_code == 404
