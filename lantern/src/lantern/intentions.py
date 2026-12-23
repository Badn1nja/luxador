"""States in use: what a room is doing, as a lean on the general curve. (Called *intentions* in the code and API.)

A state is never a fixed level. It says "about half the usual light, and warmer", so it still makes sense in June, in
December and in another room. The general curve decides how much light the room needs; the state decides how you like
that right now. There are no built-in ones: they are found in the history (found.py), and saved here once you rename,
adjust, choose or use one. What was learned for each light keeps following the history; what you set yourself stays.

How a room gets one, strongest first:
  1. **Chosen** by a person (or a guess they said yes to). Holds until the room empties, at most MAX_HOURS.
  2. **Triggered**: a media device plays, an entity is in a state, or a time window. Higher priority wins.
  3. **Recognised**: the room looks like it usually does in that state. Only for states you've said to use.
  4. None: the plain curve, plus whatever layers the room has.

The guess engine only ever *asks*. When a known person changes a light, it compares that change with each state
(how close is the level?) and with when that state was chosen before (same time, kind of day, TV or not). Changes
made by Lantern, Adaptive Lighting, automations or unknown devices are never clues: otherwise Lantern would set 60 %,
see 60 %, and convince itself. Everything it says comes with its reasons.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Any, Iterable, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

KIND = "intention"
NORMAL = "normal"
MAX_HOURS = 6
RECOGNISE_SECONDS = 120   # a room has to look like something for this long before the lights follow
SETTLE_SECONDS = 20       # wait for someone to finish adjusting before guessing
GUESS_MINUTES = 30        # an unanswered question goes away
ASK_AT = 0.5              # confidence needed to ask
NEAR_MINUTES = 90         # "about this time"
SAME_LEVEL = 0.2          # |ln ratio|: within roughly 20 %
MIN_DAYS = 3              # separate days before a habit is worth a suggestion
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


class IntentionError(ValueError):
    pass


def _minutes(v: str) -> int:
    h, m = v.split(":")
    if not (0 <= int(h) <= 23 and 0 <= int(m) <= 59):
        raise ValueError("must be HH:MM")
    return int(h) * 60 + int(m)


class Trigger(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["media", "entity", "schedule"]
    room: str | None = None          # None = every room
    what: Literal["any", "tv", "music"] = "any"  # media: which kind has to play
    entity: str | None = None        # entity: e.g. input_boolean.yoga
    state: str = "on"
    days: list[int] = Field(default_factory=list)  # schedule: 0 = Monday; empty = every day
    start: str = "18:00"
    end: str = "19:00"

    @model_validator(mode="after")
    def _check(self) -> "Trigger":
        if self.kind == "entity" and "." not in (self.entity or ""):
            raise ValueError("an entity trigger needs an entity id")
        if self.kind == "schedule":
            if _minutes(self.start) == _minutes(self.end):
                raise ValueError("start and end must differ")
            if any(d not in range(7) for d in self.days):
                raise ValueError("days are 0 (Monday) to 6 (Sunday)")
        return self

    def fires(self, room: str, media: str, states: dict[str, Any], local: datetime, playing: Iterable[str] = ()) -> str | None:
        """Why it fires right now, or None."""
        if self.room and self.room != room:
            return None
        if self.kind == "media":
            if self.what != "any":
                return ("the TV is on" if self.what == "tv" else "music is playing") if self.what in playing else None
            return "something is playing" if media in ("playing", "buffering") else None
        if self.kind == "entity":
            now = str((states.get(self.entity or "") or {}).get("state", "")).lower()
            return f"{self.entity} is {self.state}" if now and now == self.state.lower() else None
        a, b, m, wd = _minutes(self.start), _minutes(self.end), local.hour * 60 + local.minute, local.weekday()
        if a < b:
            hit, day = a <= m < b, wd
        else:  # past midnight: the small hours belong to the day it started
            hit, day = (m >= a or m < b), (wd if m >= a else (wd - 1) % 7)
        return f"it's between {self.start} and {self.end}" if hit and (not self.days or day in self.days) else None


class Intention(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9_]{1,40}$")
    name: str = Field(min_length=1, max_length=40)
    scale: float = Field(1.0, ge=0.05, le=1.5)               # × the usual level
    kelvin_offset: int = Field(0, ge=-2000, le=2000)         # warmer (−) / cooler (+) than usual
    off: dict[str, list[str]] = Field(default_factory=dict)  # room -> light groups that stay off meanwhile
    levels: dict[str, dict[str, float]] = Field(default_factory=dict)  # room -> light -> its own share, instead of scale
    patterns: dict[str, list[list[float]]] = Field(default_factory=dict)  # room -> the learned patterns this names
    learned: dict[str, dict[str, float]] = Field(default_factory=dict)  # room -> light -> share seen in the history (0 = off)
    found_name: bool = False                                 # still called what the history suggests, so it follows it
    auto: bool = False                                       # use it whenever the room is recognised to be in it
    triggers: list[Trigger] = Field(default_factory=list)
    priority: int = 0
    updated: str = ""

    @field_validator("id")
    @classmethod
    def _reserved(cls, v: str) -> str:
        if v == NORMAL:
            raise ValueError("'normal' is built in: it's the plain curve")
        return v

    @field_validator("levels")
    @classmethod
    def _shares(cls, v: dict[str, dict[str, float]]) -> dict[str, dict[str, float]]:
        if any(not 0.05 <= x <= 1.5 for lights in v.values() for x in lights.values()):
            raise ValueError("each light's share must be between 0.05 and 1.5")
        return v

    def share(self, room: str, light: str) -> float | None:
        """This light's share of normal here. None = it stays off."""
        if light in self.off.get(room, []):
            return None
        v = self.levels.get(room, {}).get(light, self.learned.get(room, {}).get(light, self.scale))
        return v or None

    def lean(self, room: str) -> dict[str, Any]:
        """What the resolver needs: your own settings first, then what was learned."""
        known = {**self.learned.get(room, {}), **self.levels.get(room, {})}
        off = set(self.off.get(room, [])) | {r for r, v in known.items() if not v}
        return {"scale": self.scale, "kelvin_offset": self.kelvin_offset, "off": sorted(off),
                "levels": {r: v for r, v in known.items() if r not in off}}

    def belongs(self, room: str) -> bool:
        """A state is about the rooms it was seen or set up in. One with no room at all is for every room."""
        rooms = {*self.off, *self.levels, *self.patterns, *self.learned, *(t.room for t in self.triggers if t.room)}
        return not rooms or room in rooms


# What 0.12 to 0.14 started every house with: (name, scale, kelvin_offset)
MADE_UP = {"yoga": ("Yoga", 0.75, -300), "film": ("Film", 0.15, -600), "relax": ("Relax", 0.5, -400)}


# --------------------------------------------------------------------------- pure helpers

def ratio_of(corr: dict[str, Any]) -> float | None:
    """How a change compares with the plain curve at that moment. None when it says nothing about level (off)."""
    normal = (corr.get("context") or {}).get("normal_pct")
    return corr["to_pct"] / normal if normal and corr["to_pct"] > 0 else None


def _playing(ctx: dict[str, Any]) -> str:
    """"tv", "music" or nothing. Before 0.33 it wasn't known which, and that's taken to be the TV."""
    kinds = ctx.get("playing")
    if kinds is None:
        kinds = ["tv"] if ctx.get("media") in ("playing", "buffering") else []
    return "tv" if "tv" in kinds else "music" if kinds else ""


def alike(a: dict[str, Any], b: dict[str, Any]) -> float:
    """How alike two situations are: 1 same weekday, ½ same kind of day, 0 another time of day, or something else is playing."""
    if not a.get("local") or not b.get("local") or _playing(a) != _playing(b):
        return 0.0
    ta, tb = datetime.fromisoformat(a["local"]), datetime.fromisoformat(b["local"])
    gap = abs((ta.hour * 60 + ta.minute) - (tb.hour * 60 + tb.minute))
    if min(gap, 1440 - gap) > NEAR_MINUTES:
        return 0.0
    if ta.weekday() == tb.weekday():
        return 1.0
    return 0.5 if (ta.weekday() >= 5) == (tb.weekday() >= 5) else 0.0


def _date(ctx: dict[str, Any]) -> str:
    return str(ctx.get("local") or "")[:10]


def score(ratio: float, scale: float, ctx: dict[str, Any], yes: list[dict], no: list[dict]) -> tuple[float, list[str]]:
    """Confidence that this change means this intention, with the reasons in plain words.

    The level alone can never reach ASK_AT: plenty of people dim a light without it meaning anything. It takes
    earlier days in a similar situation as well, and every "no" cancels one of those out.
    """
    level = max(0.0, 1.0 - abs(math.log(ratio / scale)) / 0.7)

    def per_day(rows: list[dict]) -> dict[str, float]:
        out: dict[str, float] = {}
        for c in rows:
            w = alike(ctx, c)
            if w and _date(c) != _date(ctx):
                out[_date(c)] = max(out.get(_date(c), 0.0), w)
        return out

    good, bad = per_day(yes), per_day(no)
    n = max(0.0, sum(good.values()) - sum(bad.values()))
    conf = level * (0.35 + 0.65 * n / (n + 2.0))
    day = DAYS[datetime.fromisoformat(ctx["local"]).weekday()] if ctx.get("local") else ""
    same = sum(1 for w in good.values() if w == 1.0)
    why = [f"the lights are at about {round(ratio * 100)}% of normal, and this is usually {round(scale * 100)}%"]
    if same:
        why.append(f"you chose it around this time on {same} earlier {day}{'s' if same > 1 else ''}")
    if len(good) > same:
        why.append(f"you chose it around this time on {len(good) - same} other similar day{'s' if len(good) - same > 1 else ''}")
    return round(conf, 2), why


# --------------------------------------------------------------------------- the engine

class IntentionEngine:
    """Which intention each room has, why, and what the guess engine would like to ask."""

    def __init__(self, store: Any) -> None:
        self.store = store
        self._current: dict[str, dict[str, Any]] = {}
        self._pending: dict[str, tuple[int, datetime]] = {}
        self._guess: dict[str, dict[str, Any]] = {}
        self._choices: dict[str, dict[str, Any] | None] = {}
        self._looks: dict[str, tuple[str | None, datetime, str | None]] = {}  # room -> (looks like, since, settled on)
        if "made_up_states_gone" not in store.get_structure("meta"):
            for i in self.all():  # before 0.20, three were made up for you. Any you changed are yours, and stay
                if MADE_UP.get(i.id) == (i.name, i.scale, i.kelvin_offset) and not (
                        i.off or i.levels or i.patterns or i.triggers):
                    store.delete_structure(KIND, i.id)
            store.put_structure("meta", "made_up_states_gone", {"items": []})

    # ---- the library
    def all(self) -> list[Intention]:
        out = []
        for raw in self.store.get_structure(KIND).values():
            try:
                out.append(Intention.model_validate(raw))
            except ValidationError:
                continue  # one broken row must never stop the lights
        return sorted(out, key=lambda i: (-i.priority, i.id))

    def here(self, room: str) -> list[Intention]:
        return [i for i in self.all() if i.belongs(room)]

    def get(self, iid: str) -> Intention | None:
        return next((i for i in self.all() if i.id == iid), None)

    def save(self, iid: str, fields: dict[str, Any]) -> Intention:
        old = self.get(iid)
        base = old.model_dump() if old else {"id": iid, "name": iid.replace("_", " ").capitalize(),
                                             "priority": max((i.priority for i in self.all()), default=0) + 10}
        merged = {**base, **{k: v for k, v in fields.items() if v is not None}, "id": iid}
        if fields.get("name") and "found_name" not in fields:
            merged["found_name"] = False  # you named it: it stays that
        if old is None or merged.get("scale") != old.scale or merged.get("levels") != old.levels:  # tuning starts afresh from a new level
            merged["updated"] = datetime.now(timezone.utc).isoformat()
        try:
            new = Intention.model_validate(merged)
        except ValidationError as exc:
            raise IntentionError("; ".join(
                f"{'.'.join(str(p) for p in e['loc'])}: {e['msg'].replace('Value error, ', '')}" for e in exc.errors())) from exc
        self.store.put_structure(KIND, iid, new.model_dump())
        return new

    def remove(self, iid: str) -> None:
        if not self.get(iid):
            raise KeyError(iid)
        self.store.delete_structure(KIND, iid)

    # ---- choosing
    def _choice(self, room: str) -> dict[str, Any] | None:
        if room not in self._choices:
            m = self.store.load_model(room, "intention_choice")
            saved = json.loads(m[1]) if m else None
            # After a restart, presence takes a moment to come back: that isn't the room emptying
            self._choices[room] = {**saved, "seen": False} if saved else None
        return self._choices[room]

    def _set_choice(self, room: str, choice: dict[str, Any] | None) -> None:
        self._choices[room] = choice
        self.store.save_model(room, "intention_choice", json.dumps(choice))  # a restart doesn't end your film

    def choose(self, room: str, iid: str | None, source: str = "chosen", now: datetime | None = None) -> None:
        """Pick an intention, 'normal' (the plain curve, whatever the triggers say), or None to go back to automatic."""
        if iid not in (None, NORMAL) and not self.get(iid):
            raise KeyError(iid)
        self._guess.pop(room, None)
        self._pending.pop(room, None)
        at = (now or datetime.now(timezone.utc)).isoformat()
        self._set_choice(room, {"id": iid, "source": source, "at": at, "seen": False} if iid else None)

    # ---- every tick
    def _looks_like(self, room: str, iid: str | None, now: datetime) -> str | None:
        """Steadied: a moment that looks like something else for less than RECOGNISE_SECONDS changes nothing."""
        was, since, settled = self._looks.get(room, (None, now, None))
        if iid != was:
            since = now
        if iid == settled or now - since >= timedelta(seconds=RECOGNISE_SECONDS):
            settled = iid
        self._looks[room] = (iid, since, settled)
        return settled

    def step(self, room: str, occupied: bool, media: str, states: dict[str, Any], ctx: dict[str, Any],
             now: datetime | None = None, looks_like: str | None = None, playing: Iterable[str] = ()) -> bool:
        """Work out the room's state. True if it changed. `ctx` is the situation, as stored with a correction;
        `looks_like` is the saved state its history says it is in."""
        now = now or datetime.now(timezone.utc)
        local = datetime.fromisoformat(ctx["local"])
        c = self._choice(room)
        if c:
            if occupied and not c["seen"]:
                self._set_choice(room, c := {**c, "seen": True})
            expired = now - datetime.fromisoformat(c["at"]) > timedelta(hours=MAX_HOURS)
            if (c["seen"] and not occupied) or expired or (c["id"] != NORMAL and not self.get(c["id"])):
                self._set_choice(room, None)
                c = None
        if c:
            new = {"id": c["id"], "source": c["source"], "why": "you said yes to a guess" if c["source"] == "guess" else "you chose it"}
        else:
            new = None
            for i in self.here(room):
                why = next((w for t in i.triggers if (w := t.fires(room, media, states, local, playing))), None)
                if why:
                    new = {"id": i.id, "source": "trigger", "why": why}
                    break
            seen = self._looks_like(room, looks_like if occupied else None, now)
            if not new and seen and (i := self.get(seen)) and i.auto:
                new = {"id": i.id, "source": "recognised", "why": "it looks like it usually does then"}

        old = self._current.get(room)
        changed = (old or {}).get("id") != (new or {}).get("id") or (old or {}).get("source") != (new or {}).get("source")
        if changed:
            if old and old.get("log_id"):
                self.store.close_intention(old["log_id"], now)
            if new:
                log_id = (c or {}).get("log_id")  # still running from before a restart
                if not log_id:
                    log_id = self.store.log_intention(room, new["id"], new["source"], ctx, now)
                    if c:
                        self._set_choice(room, {**c, "log_id": log_id})
                self._current[room] = {**new, "since": now.isoformat(), "log_id": log_id}
            else:
                self._current.pop(room, None)
        elif new:
            old["why"] = new["why"]
        self._step_guess(room, occupied, now)
        return changed

    def active(self, room: str) -> dict[str, Any] | None:
        """What the resolver needs, or None for the plain curve with the room's own layers."""
        cur = self._current.get(room)
        if not cur:
            return None
        if cur["id"] == NORMAL:
            return {**cur, "name": "Just the curve", "scale": 1.0, "kelvin_offset": 0, "off": [], "levels": {}}
        i = self.get(cur["id"])
        return {**cur, "name": i.name, **i.lean(room)} if i else None

    # ---- the guess engine
    def person_changed(self, room: str, correction_id: int, now: datetime | None = None) -> None:
        self._pending[room] = (correction_id, now or datetime.now(timezone.utc))

    def _step_guess(self, room: str, occupied: bool, now: datetime) -> None:
        g = self._guess.get(room)
        if g and (room in self._current or not occupied or now - g["at"] > timedelta(minutes=GUESS_MINUTES)):
            self._guess.pop(room)
        pend = self._pending.get(room)
        if not pend or (now - pend[1]).total_seconds() < SETTLE_SECONDS:
            return
        self._pending.pop(room)
        if room in self._current:
            return  # a change during an intention says how you like *that* one: see suggestions()
        corr = self.store.get_correction(pend[0])
        guess = self.guess_for(room, corr) if corr else None
        if guess:
            self._guess[room] = {**guess, "at": now, "ratio": ratio_of(corr), "context": corr["context"]}
        else:
            self._guess.pop(room, None)

    def guess_for(self, room: str, corr: dict[str, Any]) -> dict[str, Any] | None:
        ratio, ctx = ratio_of(corr), corr.get("context") or {}
        if corr["kind"] != "user" or not ratio or not ctx.get("local"):
            return None
        log = self.store.load_intention_log(room)
        best = None
        for i in self.here(room):
            mine = [e for e in log if e["intention"] == i.id]
            yes = [e["context"] for e in mine if e["source"] in ("chosen", "guess", "named") and not _slip(e)]
            share = i.share(room, corr["role"])
            if share is None:
                continue  # this light is off during it, so a level says nothing for it
            conf, why = score(ratio, share, ctx, yes, [e["context"] for e in mine if e["source"] == "rejected"])
            if conf >= ASK_AT and (best is None or conf > best["confidence"]):
                best = {"kind": "known", "id": i.id, "name": i.name, "confidence": conf, "why": why}
        return best or self._unnamed(room, corr, ratio, ctx, log)

    def _unnamed(self, room: str, corr: dict, ratio: float, ctx: dict, log: list[dict]) -> dict[str, Any] | None:
        """The same change in the same situation on several days, matching nothing we know: worth a name?"""
        if abs(math.log(ratio)) < SAME_LEVEL:
            return None  # that's just Normal
        if any(e["intention"] == "?" and alike(ctx, e["context"]) for e in log):
            return None  # you already said this one isn't a thing
        days = {_date(ctx): ratio}
        for c in self.store.load_corrections(room, limit=2000):
            r, cc = ratio_of(c), c["context"]
            if c["id"] != corr["id"] and c["kind"] == "user" and r and c["role"] == corr["role"] and not cc.get("intention") and _date(cc) not in days \
                    and alike(ctx, cc) and abs(math.log(r / ratio)) <= SAME_LEVEL:
                days[_date(cc)] = r
        if len(days) < MIN_DAYS:
            return None
        scale = round(max(0.05, min(1.5, median(days.values()))), 2)
        return {"kind": "new", "scale": scale, "days": sorted(days), "light": corr["role"],
                "why": [f"you've set {corr['role']} to about {round(scale * 100)}% of normal around this time on {len(days)} days"]}

    def answer(self, room: str, yes: bool, name: str | None = None, ctx: dict[str, Any] | None = None,
               now: datetime | None = None) -> str | None:
        """Answer the open question. Returns the intention that is now chosen, if any."""
        now = now or datetime.now(timezone.utc)
        g = self._guess.get(room)
        if not g:
            raise KeyError(room)
        if not yes:
            self.store.log_intention(room, g.get("id") or "?", "rejected", g["context"], now, closed=True)
            self._guess.pop(room)
            return None
        iid = g.get("id")
        if g["kind"] == "new":
            if not (name or "").strip():
                raise IntentionError("Give it a name first.")
            iid = self.new_id(room, name)
            self.save(iid, {"name": name.strip(), "levels": {room: {g["light"]: g["scale"]}}})
            for d in g["days"]:  # the earlier days were this too, so next time it can be recognised
                if d != _date(g["context"]):
                    self.store.log_intention(room, iid, "named", {**g["context"], "local": f"{d}T{g['context']['local'][11:]}"},
                                             now, closed=True)
        self.choose(room, iid, source="guess", now=now)
        return iid

    def new_id(self, room: str, name: str) -> str:
        """An id for a new state. Two rooms may each have an "Evening"; one room may not."""
        from .structure import slug

        name = name.strip()
        base = slug(name)[:30]
        if not base or base == NORMAL or any(i.name.casefold() == name.casefold() for i in self.here(room)):
            raise IntentionError(f"There's already a state called {name!r} here.")
        taken = {i.id for i in self.all()}
        return next(x for x in (base, f"{base}_{room}"[:40], *(f"{base}_{n}" for n in range(2, 99))) if x not in taken)

    def adopt(self, room: str, cand: dict[str, Any], iid: str | None = None, name: str | None = None,
              now: datetime | None = None) -> Intention:
        """Save a state found in the history, or say that it's part of one already saved."""
        old = self.get(iid) if iid else None
        if iid and not old:
            raise KeyError(iid)
        fields: dict[str, Any] = {}
        if not old:
            found_name = not name and cand["name"] == cand.get("auto_name")
            name = (name or cand["name"]).strip()
            iid = self.new_id(room, name)
            fields = {"name": name, "found_name": found_name, "learned": {room: learned_shares(cand)}}
        new = self.save(iid, {**fields, "patterns": {
            **(old.patterns if old else {}), room: [*(old.patterns.get(room, []) if old else []), *cand["keys"]]}})
        now = now or datetime.now(timezone.utc)
        for d in cand["dates"][-14:]:  # those days were this too, so the guess engine can recognise the next one
            self.store.log_intention(room, iid, "named", {"local": f"{d}T{cand['at']}", "media": "playing" if cand["tv"] or cand.get("music") else "off",
                                                          "playing": ["tv"] if cand["tv"] else ["music"] if cand.get("music") else []},
                                     now, closed=True)
        return new

    def refresh(self, room: str, states: list[dict[str, Any]]) -> list[str]:
        """The history was worked out again: carry what it says into the saved states. Returns what moved, in words."""
        moved = []
        for s in states:
            i = self.get(s["id"]) if s["id"] else None
            if not i:
                continue
            called = s.get("auto_name")
            if i.found_name and called and called != i.name and all(x.name != called for x in self.here(room)):
                moved.append(f"{i.name} is now called {called}")
                i = i.model_copy(update={"name": called})
                self.store.put_structure(KIND, i.id, i.model_dump())
            old = i.learned.get(room, {})
            # A light Lantern has been setting itself teaches nothing new: what was learned before stands
            gone = {x["light"] for x in s["lights"] if x["use"] == "varies"}
            new = {**{r: v for r, v in old.items() if r not in gone}, **learned_shares(s)}
            if new == old:
                continue
            self.store.put_structure(KIND, i.id, i.model_copy(update={"learned": {**i.learned, room: new}}).model_dump())
            say = lambda v: "the curve" if v is None else f"{round(v * 100)}%" if v else "off"  # noqa: E731
            moved += [f"{i.name}: {r} is now {say(new.get(r))} (was {say(old.get(r))})" for r in sorted({*old, *new})
                      if new.get(r) != old.get(r)]
        return moved

    def set_light(self, room: str, iid: str, light: str, share: float | None) -> Intention:
        """Your own level for one light in this state: a share of normal, 0 for off, or None for what was learned."""
        i = self.get(iid)
        if not i:
            raise KeyError(iid)
        off = [x for x in i.off.get(room, []) if x != light] + ([light] if share == 0 else [])
        levels = {r: v for r, v in i.levels.get(room, {}).items() if r != light} | ({light: share} if share else {})
        return self.save(iid, {"off": {**i.off, room: off}, "levels": {**i.levels, room: levels}})

    def question(self, room: str) -> dict[str, Any] | None:
        g = self._guess.get(room)
        return {k: g.get(k) for k in ("kind", "id", "name", "confidence", "why", "scale")} if g else None

    # ---- learning how you like each one
    def suggestions(self, room: str) -> list[dict[str, Any]]:
        """Changes a person kept making *during* an intention, as a proposed new level for it. Never applied by itself."""
        m = self.store.load_model(room, "intention_dismissed")
        dismissed = json.loads(m[1]) if m else {}
        corrs = self.store.load_corrections(room, limit=2000)
        out = []
        for i in self.here(room):
            own = i.lean(room)["levels"]
            for light in (None, *own):  # a light with its own share is judged on its own
                now_at, tag = (own[light], f"{i.id}/{light}") if light else (i.scale, i.id)
                days: dict[str, list[float]] = {}
                since = max(i.updated, dismissed.get(tag, ""))
                for c in corrs:
                    r = ratio_of(c)
                    if r and c["kind"] == "user" and c["context"].get("intention") == i.id and c["ts"] > since \
                            and (c["role"] == light if light else c["role"] not in own):
                        days.setdefault(_date(c["context"]), []).append(r)
                vals = [median(v) for v in days.values()]
                if len(vals) < MIN_DAYS:
                    continue
                new = round(max(0.05, min(1.5, median(vals))), 2)
                agree = sum(1 for v in vals if (v > now_at) == (new > now_at)) / len(vals)
                if abs(math.log(new / now_at)) >= 0.12 and agree >= 0.75:
                    out.append({"id": i.id, "name": i.name, "light": light, "from": now_at, "to": new, "days": len(vals),
                                "why": f"on {len(vals)} days you made it {'brighter' if new > now_at else 'dimmer'} yourself"})
        return out

    def settle_suggestion(self, room: str, iid: str, accept: bool, light: str | None = None) -> None:
        s = next((x for x in self.suggestions(room) if x["id"] == iid and x["light"] == light), None)
        if not s:
            raise KeyError(iid)
        if accept and light:
            self.set_light(room, iid, light, s["to"])
        elif accept:
            self.save(iid, {"scale": s["to"]})
        else:
            m = self.store.load_model(room, "intention_dismissed")
            seen = json.loads(m[1]) if m else {}
            seen[f"{iid}/{light}" if light else iid] = datetime.now(timezone.utc).isoformat()
            self.store.save_model(room, "intention_dismissed", json.dumps(seen))


def learned_shares(state: dict[str, Any]) -> dict[str, float]:
    """Per light: the share of normal seen, 0 for off. Lights that vary, or whose brightness isn't known, are left out."""
    return {x["light"]: 0.0 if x["use"] == "off" else x["level"] for x in state["lights"]
            if x["use"] == "off" or (x["use"] == "on" and x["level"] is not None)}


def _slip(entry: dict[str, Any]) -> bool:
    """Chosen and dropped within two minutes: a wrong tap, not a habit."""
    if entry["source"] == "named" or not entry["end_ts"]:
        return False
    return (datetime.fromisoformat(entry["end_ts"]) - datetime.fromisoformat(entry["ts"])).total_seconds() < 120
