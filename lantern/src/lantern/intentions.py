"""Intentions: what someone is doing in a room (Relax, Film, Yoga...), as a lean on the general curve.

An intention is never a fixed level. It says "about half the usual light, and warmer", so it still makes sense in
June, in December and in another room. The general curve decides how much light the room needs; the intention
decides how you like that right now.

How a room gets one, strongest first:
  1. **Chosen** by a person (or a guess they said yes to). Holds until the room empties, at most MAX_HOURS.
  2. **Triggered**: a media device plays, an entity is in a state, or a time window. Higher priority wins.
  3. None: the plain curve, plus whatever layers the room has.

The guess engine only ever *asks*. When a known person changes a light, it compares that change with each intention
(how close is the level?) and with when that intention was chosen before (same time, kind of day, TV or not). Changes
made by Lantern, Adaptive Lighting, automations or unknown devices are never clues: otherwise Lantern would set 60 %,
see 60 %, and convince itself. Everything it says comes with its reasons.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

KIND = "intention"
NORMAL = "normal"
MAX_HOURS = 6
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

    def fires(self, room: str, media: str, states: dict[str, Any], local: datetime) -> str | None:
        """Why it fires right now, or None."""
        if self.room and self.room != room:
            return None
        if self.kind == "media":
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
        return None if light in self.off.get(room, []) else self.levels.get(room, {}).get(light, self.scale)


SEEDS = [
    {"id": "yoga", "name": "Yoga", "scale": 0.75, "kelvin_offset": -300, "priority": 30},
    {"id": "film", "name": "Film", "scale": 0.15, "kelvin_offset": -600, "priority": 20},
    {"id": "relax", "name": "Relax", "scale": 0.5, "kelvin_offset": -400, "priority": 10},
]


# --------------------------------------------------------------------------- pure helpers

def ratio_of(corr: dict[str, Any]) -> float | None:
    """How a change compares with the plain curve at that moment. None when it says nothing about level (off)."""
    normal = (corr.get("context") or {}).get("normal_pct")
    return corr["to_pct"] / normal if normal and corr["to_pct"] > 0 else None


def _playing(ctx: dict[str, Any]) -> bool:
    return ctx.get("media") in ("playing", "buffering")


def alike(a: dict[str, Any], b: dict[str, Any]) -> float:
    """How alike two situations are: 1 same weekday, ½ same kind of day, 0 another time of day or the TV differs."""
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
        if "intentions_seeded" not in store.get_structure("meta"):  # once: deleting one sticks
            for s in SEEDS:
                store.put_structure(KIND, s["id"], Intention(**s).model_dump())
            store.put_structure("meta", "intentions_seeded", {"items": [s["id"] for s in SEEDS]})

    # ---- the library
    def all(self) -> list[Intention]:
        out = []
        for raw in self.store.get_structure(KIND).values():
            try:
                out.append(Intention.model_validate(raw))
            except ValidationError:
                continue  # one broken row must never stop the lights
        return sorted(out, key=lambda i: (-i.priority, i.id))

    def get(self, iid: str) -> Intention | None:
        return next((i for i in self.all() if i.id == iid), None)

    def save(self, iid: str, fields: dict[str, Any]) -> Intention:
        old = self.get(iid)
        base = old.model_dump() if old else {"id": iid, "name": iid.replace("_", " ").capitalize(),
                                             "priority": max((i.priority for i in self.all()), default=0) + 10}
        merged = {**base, **{k: v for k, v in fields.items() if v is not None}, "id": iid}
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
    def step(self, room: str, occupied: bool, media: str, states: dict[str, Any], ctx: dict[str, Any],
             now: datetime | None = None) -> bool:
        """Work out the room's intention. True if it changed. `ctx` is the situation, as stored with a correction."""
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
            for i in self.all():
                why = next((w for t in i.triggers if (w := t.fires(room, media, states, local))), None)
                if why:
                    new = {"id": i.id, "source": "trigger", "why": why}
                    break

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
            return {**cur, "name": "Normal", "scale": 1.0, "kelvin_offset": 0, "off": [], "levels": {}}
        i = self.get(cur["id"])
        return {**cur, "name": i.name, "scale": i.scale, "kelvin_offset": i.kelvin_offset, "off": i.off.get(room, []),
                "levels": i.levels.get(room, {})} if i else None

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
        for i in self.all():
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
            if c["id"] != corr["id"] and c["kind"] == "user" and r and not cc.get("intention") and _date(cc) not in days \
                    and alike(ctx, cc) and abs(math.log(r / ratio)) <= SAME_LEVEL:
                days[_date(cc)] = r
        if len(days) < MIN_DAYS:
            return None
        scale = round(max(0.05, min(1.5, median(days.values()))), 2)
        return {"kind": "new", "scale": scale, "days": sorted(days),
                "why": [f"you've set the lights to about {round(scale * 100)}% of normal around this time on {len(days)} days"]}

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
            from .structure import slug

            if not (name or "").strip():
                raise IntentionError("Give it a name first.")
            iid = slug(name)
            if iid == NORMAL or self.get(iid):
                raise IntentionError(f"There's already a state called {name.strip()!r}")
            self.save(iid, {"name": name.strip(), "scale": g["scale"]})
            for d in g["days"]:  # the earlier days were this too, so next time it can be recognised
                if d != _date(g["context"]):
                    self.store.log_intention(room, iid, "named", {**g["context"], "local": f"{d}T{g['context']['local'][11:]}"},
                                             now, closed=True)
        self.choose(room, iid, source="guess", now=now)
        return iid

    def adopt(self, room: str, cand: dict[str, Any], iid: str | None = None, name: str | None = None,
              now: datetime | None = None) -> dict[str, Any]:
        """A pattern found in the history becomes a state, or part of one you already have. Returns what was kept as it was."""
        off = [x["light"] for x in cand["lights"] if x["use"] == "off"]
        levels = {x["light"]: x["level"] for x in cand["lights"] if x["level"] is not None}
        old = self.get(iid) if iid else None
        if iid and not old:
            raise KeyError(iid)
        if not old:
            from .structure import slug

            if not (name or "").strip():
                raise IntentionError("Give it a name first.")
            iid = slug(name)
            if not iid or iid == NORMAL or self.get(iid):
                raise IntentionError(f"There's already a state called {name.strip()!r}: pick it from the list instead")
            # Other lights and rooms lean the same way, or not at all if only on/off was learned
            fields: dict[str, Any] = {"name": name.strip(), "scale": round(median(levels.values()), 2) if levels else 1.0}
            had_off, had, seen = [], {}, []
        else:
            fields = {}
            had_off, had, seen = old.off.get(room, []), old.levels.get(room, {}), old.patterns.get(room, [])
        # What you already set for a light stands: two patterns are never averaged into something neither of them was
        mine = {*had_off, *had}
        kept = sorted(mine & {*off, *levels})
        new = self.save(iid, {
            **fields,
            "off": {**(old.off if old else {}), room: [*had_off, *(x for x in off if x not in mine)]},
            "levels": {**(old.levels if old else {}), room: {**{k: v for k, v in levels.items() if k not in mine}, **had}},
            "patterns": {**(old.patterns if old else {}), room: [*seen, *cand["keys"]]}})
        now = now or datetime.now(timezone.utc)
        for d in cand["dates"][-14:]:  # those days were this too, so the guess engine can recognise the next one
            self.store.log_intention(room, iid, "named", {"local": f"{d}T{cand['at']}", "media": "playing" if cand["tv"] else "off"},
                                     now, closed=True)
        return {"id": iid, "name": new.name, "kept": kept}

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
        for i in self.all():
            own = i.levels.get(room, {})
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
            levels = self.get(iid).levels
            self.save(iid, {"levels": {**levels, room: {**levels[room], light: s["to"]}}})
        elif accept:
            self.save(iid, {"scale": s["to"]})
        else:
            m = self.store.load_model(room, "intention_dismissed")
            seen = json.loads(m[1]) if m else {}
            seen[f"{iid}/{light}" if light else iid] = datetime.now(timezone.utc).isoformat()
            self.store.save_model(room, "intention_dismissed", json.dumps(seen))


def _slip(entry: dict[str, Any]) -> bool:
    """Chosen and dropped within two minutes: a wrong tap, not a habit."""
    if entry["source"] == "named" or not entry["end_ts"]:
        return False
    return (datetime.fromisoformat(entry["end_ts"]) - datetime.fromisoformat(entry["ts"])).total_seconds() < 120
