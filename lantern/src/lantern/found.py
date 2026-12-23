"""A room's states, worked out from its history. Nobody makes these up: they are what the room is seen to do.

A learned pattern (states.py) says *when* something recurs: weekdays 20-23, sofa, TV on. This works out what each
light does then, compared with what the curve would have given at those same moments, so it holds in June and in
December. Patterns in the same place, around the same time, with the same lights are one state. Each gets a name from
what it is ("Late evening, TV and sofa") until you give it a better one, and the list is redone whenever the history is.

What counts as evidence:
  * a level Lantern set never does, or it would learn from itself;
  * which lights are on or off counts from anyone else;
  * how bright counts only when a person set it, or when nobody knows but the house has no Adaptive Lighting. Old
    history doesn't say who set a level, and copying Adaptive Lighting isn't learning what you like;
  * days that disagree are never averaged: that light is reported as "varies" and follows the curve.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import datetime
from statistics import median
from typing import Any, Callable

from .kept import Kept
from .states import _d2, _hour_ranges, describe, keys_match, playing

MIN_DAYS = 3            # separate days before a pattern counts
DAY_SLOTS = 3           # 15 minutes of it makes a day count
SAMPLES = 36            # moments per pattern at which the plan is worked out
AGREE = 0.6             # share of days that must agree on a level
CLOSE = 0.3             # |ln|: within roughly a third is agreeing
DIFFERENT = 0.2         # |ln|: less than about 20 % from your usual is just your usual
PROOF_DAYS = 14         # how far back "it was right" goes, in days it happened
SAME_TIME = 240         # minutes: patterns further apart are different parts of the day
ASLEEP = ("sleep", "nightlight")
PARTS = ((300, "Night"), (540, "Early morning"), (720, "Morning"), (840, "Midday"), (1020, "Afternoon"),
         (1260, "Evening"), (1441, "Late evening"))
OTHER = {"empty": "Nobody in", "asleep": "Asleep", "bright": "Bright enough without lamps", "few": "Not sorted yet"}


def _on_or_off(days: dict[str, list[bool]]) -> str:
    share = [sum(v) / len(v) for v in days.values()]
    if len(share) < MIN_DAYS:
        return "varies"
    if sum(s <= 0.2 for s in share) >= 0.8 * len(share):
        return "off"
    return "on" if sum(s >= 0.6 for s in share) >= AGREE * len(share) else "varies"


def _level(days: dict[str, list[float]]) -> float | None:
    """The share of normal most days agree on, or None."""
    vals = [median(v) for v in days.values()]
    if len(vals) < MIN_DAYS:
        return None
    mid = median(vals)
    return mid if sum(abs(math.log(v / mid)) <= CLOSE for v in vals) >= AGREE * len(vals) else None


def kept_to(lights: list[dict[str, Any]], used: dict[str, dict[str, list[bool]]], ratios: dict[str, dict[str, list[float]]],
            days: list[str]) -> list[bool]:
    """Day by day, latest last: did the lights end up the way the *other* days would have set them? A day is right when at
    most one light in five was different. A day never vouches for itself, nor does one on which Lantern set the lights."""
    out = []
    for day in days:
        ok = []
        for x in lights:
            r, mine = x["light"], used[x["light"]].get(day)
            use = _on_or_off({d: v for d, v in used[r].items() if d != day})
            if not mine or use == "varies":
                continue
            share = sum(mine) / len(mine)
            right = share <= 0.2 if use == "off" else share >= 0.6
            if right and use == "on" and x["level"] is not None and ratios[r].get(day):
                level = _level({d: v for d, v in ratios[r].items() if d != day})
                right = level is None or abs(math.log(median(ratios[r][day]) / level)) <= CLOSE
            ok.append(right)
        if ok:
            out.append(sum(ok) >= 0.8 * len(ok))
    return out


def _typical_minute(members: list[dict[str, Any]]) -> int:
    a = [2 * math.pi * s["minute_of_day"] / 1440 for s in members]
    return round((math.atan2(sum(map(math.sin, a)), sum(map(math.cos, a))) % (2 * math.pi)) / (2 * math.pi) * 1440) % 1440


def candidate(pattern: dict[str, Any], members: list[dict[str, Any]], zones: list[str], roles: list[str],
              adjustable: set[str], plan: Callable[[datetime, dict[str, Any]], dict[str, float]],
              brightness_known: bool) -> dict[str, Any] | str:
    """What the lights do in this pattern, or why there's nothing to say: "few" days, or "bright" enough without them."""
    by_day: dict[str, list[dict]] = defaultdict(list)
    for s in members:
        by_day[s["slot"][:10]].append(s)
    members = [s for d in by_day.values() if len(d) >= DAY_SLOTS for s in d]
    n_days = len({s["slot"][:10] for s in members})
    if n_days < MIN_DAYS:
        return "few"

    step = max(1.0, len(members) / SAMPLES)
    sample = [members[int(i * step)] for i in range(min(SAMPLES, len(members)))]
    planned = [(s, plan(datetime.fromisoformat(s["slot"]), s)) for s in sample]
    if sum(any(v > 0 for v in p.values()) for _, p in planned) < 0.5 * len(planned):
        return "bright"  # there's no "share of normal" to learn

    lights, unsure = [], False
    all_used: dict[str, dict[str, list[bool]]] = {}
    all_ratios: dict[str, dict[str, list[float]]] = defaultdict(dict)
    for r in roles:
        wanted = [p.get(r, 0.0) for _, p in planned]
        if sum(w > 0 for w in wanted) < 0.5 * len(wanted):
            continue  # not a light that would be on here anyway (another corner, or hands off)
        used: dict[str, list[bool]] = defaultdict(list)
        for s in members:
            v = (s.get("lights") or {}).get(r)
            if v is not None and (s.get("set_by") or {}).get(r) != "lantern":
                used[s["slot"][:10]].append(v > 0)
        if not used:
            continue  # no history for this light
        use, level = _on_or_off(used), None
        if use == "on" and r in adjustable:
            ratios: dict[str, list[float]] = defaultdict(list)
            hidden = False
            for s, p in planned:
                v, who = (s.get("lights") or {}).get(r), (s.get("set_by") or {}).get(r)
                if not v or not p.get(r):
                    continue
                if who in ("user", "integration") or (who is None and brightness_known):
                    ratios[s["slot"][:10]].append(v / p[r])
                elif who != "lantern":
                    hidden = True
            level = _level(ratios)
            all_ratios[r] = ratios
            unsure |= hidden and level is None
            if level is not None:
                level = round(max(0.05, min(1.5, level)), 2)
        all_used[r] = used
        lights.append({"light": r, "use": use, "level": level})
    dates = sorted({s["slot"][:10] for s in members})
    kept = kept_to(lights, all_used, all_ratios, dates[-PROOF_DAYS:])
    m = _typical_minute(members)
    n = len(members)
    tv, music = (sum(1 for s in members if playing(s) == k) >= 0.6 * n for k in (1, -1))
    spots = [z for z in zones if sum(1 for s in members if z in (s.get("zones") or [])) >= 0.6 * n]
    weekend = sum(1 for s in members if s["daytype"] == "weekend") / n
    return {
        "auto_name": auto_name(m, "TV" if tv else "music" if music else "", spots, "Weekday" if weekend <= 0.2 else "Weekend" if weekend >= 0.8 else ""),
        "minute": m, "zones": spots, "time": _hour_ranges(Counter(s["minute_of_day"] // 60 for s in members), n),
        "key": pattern["centroid"], "keys": pattern["keys"], "when": describe(members, zones), "days": n_days,
        "minutes_a_day": round(len(members) * 5 / n_days), "lights": lights, "brightness_unsure": unsure,
        "dates": dates, "right": sum(kept), "tried": len(kept), "at": f"{m // 60:02d}:{m % 60:02d}", "tv": tv, "music": music,
    }


def auto_name(minute: int, plays: str, spots: list[str], days: str = "") -> str:
    """"Late evening, TV and sofa": what it is, in words, until someone gives it a better name."""
    part = next(name for until, name in PARTS if minute < until)
    where = ([plays] if plays else []) + [z.replace("_", " ") for z in spots[:2]]
    return ((f"{days} {part.lower()}" if days else part) + (", " + " and ".join(where) if where else ""))[:40]


def usual(cands: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """What each light mostly does whenever you're in and it's dark enough, across every pattern."""
    seen: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    levels: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for c in cands:
        w = c["days"] * c["minutes_a_day"]
        for x in c["lights"]:
            seen[x["light"]][x["use"]] += w
            if x["level"] is not None:
                levels[x["light"]].append((x["level"], w))
    out = {}
    for r, by in seen.items():
        ranked, half, level = sorted(levels[r]), sum(w for _, w in levels[r]) / 2, None
        for v, w in ranked:
            level, half = v, half - w
            if half <= 0:
                break
        out[r] = {"use": max(by, key=by.get), "level": level}
    return out


def stands_out(cand: dict[str, Any], norm: dict[str, dict[str, Any]]) -> bool:
    for x in cand["lights"]:
        n = norm[x["light"]]
        if {x["use"], n["use"]} == {"on", "off"}:
            return True
        if x["level"] is not None and n["level"] and abs(math.log(x["level"] / n["level"])) >= DIFFERENT:
            return True
    return False


def one_thing(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Same place, same part of the day, and the lights used alike: two patterns of one state."""
    gap = abs(a["minute"] - b["minute"])
    if a["tv"] != b["tv"] or a.get("music") != b.get("music") or a["zones"] != b["zones"] or min(gap, 1440 - gap) > SAME_TIME:
        return False
    x, y = ({v["light"]: v for v in c["lights"]} for c in (a, b))

    def same(p: dict[str, Any], q: dict[str, Any]) -> bool:
        if p["use"] != q["use"] or (p["level"] is None) != (q["level"] is None):
            return False
        return p["level"] is None or abs(math.log(p["level"] / q["level"])) < DIFFERENT

    return x.keys() == y.keys() and all(same(x[r], y[r]) for r in x)


def find(slots: list[dict[str, Any]], model: dict[str, Any], roles: list[str], adjustable: set[str],
         plan: Callable[[datetime, dict[str, Any]], dict[str, float]], brightness_known: bool,
         settled: list[tuple[str, list[list[float]]]] = ()) -> dict[str, Any]:
    """The room's states, most time first, and what fills the rest of its day.

    `settled` = (id, where it sits) of the ones you saved or hid: patterns that match one belong to it, whatever they
    look like, because you said so.
    """
    zones = model.get("zones", [])
    members: dict[int, list[dict]] = defaultdict(list)
    kind: list[str] = []
    for s in slots:
        if s.get("intent") in ASLEEP:
            kind.append("asleep")
        elif s.get("occupied") == 1 and s.get("intent") != "away":
            kind.append("in")
            if s.get("state") is not None:
                members[s["state"]].append(s)
        else:
            kind.append("empty" if s.get("occupied") is not None else "")

    def look(st: dict[str, Any], mem: list[dict]) -> dict[str, Any] | str:
        return candidate(st, mem, zones, roles, adjustable, plan, brightness_known)

    why: dict[int, str] = {}
    cands = []
    for st in model.get("states", []):
        c = look(st, members[st["id"]])
        if isinstance(c, str):
            why[st["id"]] = c
        else:
            mine = next((sid for sid, keys in settled if keys_match(st["keys"], keys)), None)
            cands.append((st, c, mine))
    norm = usual([c for _, c, _ in cands])

    groups: list[dict[str, Any]] = []
    for st, c, mine in sorted(cands, key=lambda x: (x[2] is None, -x[1]["days"] * x[1]["minutes_a_day"])):
        g = next((g for g in groups if (g["id"] == mine if mine else one_thing(g["first"], c))), None)
        if g is None:
            groups.append(g := {"id": mine, "first": c, "patterns": []})
        g["patterns"].append(st)

    # How each hour of the day is spent: share of the time, so the rows add up to the whole day
    hours: dict[Any, list[int]] = defaultdict(lambda: [0] * 24)
    known = [0] * 24
    row_of = {st["id"]: n for n, g in enumerate(groups) for st in g["patterns"]}
    for s, k in zip(slots, kind):
        if not k:
            continue
        h = s["minute_of_day"] // 60
        known[h] += 1
        hours[k if k != "in" else row_of.get(s.get("state"), why.get(s.get("state"), "few"))][h] += 1

    def share(k: Any) -> list[float]:
        return [round(a / b, 2) if b else 0.0 for a, b in zip(hours[k], known)]

    states = []
    for n, g in enumerate(groups):
        pats, c = g["patterns"], g["first"]
        if len(pats) > 1:
            both = {"centroid": pats[0]["centroid"], "keys": [k for st in pats for k in st["keys"]]}
            mem = sorted((s for st in pats for s in members[st["id"]]), key=lambda s: s["slot"])
            c = c if isinstance(both := look(both, mem), str) else both
        for x in c["lights"]:
            x["usual"] = norm.get(x["light"], {}).get("use") == x["use"] == "off"  # off, but it nearly always is
        pins = {r: ln for st in pats for r, ln in (st.get("links") or {}).items() if ln.get("mode") != "learned"}
        states.append({**c, "id": g["id"], "hours": share(n), "stands_out": stands_out(c, norm), "pins": pins,
                       "patterns": [st["id"] for st in pats],
                       "name": next((st["name"] for st in pats if st.get("name")), None) or c["auto_name"]})
    states.sort(key=lambda c: -c["days"] * c["minutes_a_day"])
    seen = Counter(c["name"] for c in states)
    for c in states:
        if seen[c["name"]] > 1:
            c["name"] = f"{c['name'][:26]} ({c['time'].split(',')[0]})"
    return {"states": states, "other": [{"kind": k, "name": v, "hours": share(k)} for k, v in OTHER.items() if any(hours[k])],
            "why": why, "days": len({s["slot"][:10] for s in slots})}


def pick(found: list[dict[str, Any]], *keys: list[float]) -> dict[str, Any] | None:
    """The one that was meant. Patterns are renumbered every hour, so they're matched by where they sit."""
    near = [c for c in found if keys_match(c["keys"], list(keys))]
    return min(near, key=lambda c: min(_d2(a, b) for a in c["keys"] for b in keys if len(a) == len(b)), default=None)


class Found:
    """`rt` is the engine runtime. Worked out again only when the history, the curve or your answers change."""

    def __init__(self, rt: Any) -> None:
        self.rt, self._kept = rt, Kept(rt.datalab.redoing.__contains__)

    def _hidden(self, room: str) -> list[list[list[float]]]:
        return self.rt.datalab._get(room, "found_dismissed")

    def hide(self, room: str, state: dict[str, Any], on: bool = True) -> None:
        rest = [k for k in self._hidden(room) if not keys_match(k, state["keys"])]
        self.rt.datalab._put(room, "found_dismissed", rest + ([state["keys"]] if on else []))

    def room(self, room: str, fresh: bool = False) -> dict[str, Any]:
        """Everything about a room's states. The hidden ones are there too, marked."""
        rt = self.rt
        hidden = [(f"-{n}", k) for n, k in enumerate(self._hidden(room))]
        settled = [(i.id, i.patterns[room]) for i in rt.intentions.all() if i.patterns.get(room)] + hidden
        has_al = any(e.startswith("switch.adaptive_lighting") for e in list(rt.bridge.states))
        model = rt.echo.load_model(room, "states")
        return self._kept.get(room, (rt.echo.slots_stamp(room), model and model[0]),
                              (settled, has_al, rt.house_overrides(), list(rt.rooms[room].bulbs)),
                              lambda: self._work_out(room, model, settled, has_al), fresh)

    def _work_out(self, room: str, model: Any, settled: list, has_al: bool) -> dict[str, Any]:
        from .charts import Charts

        rt = self.rt
        house = rt.house_model()
        rm = house.rooms.get(room) if house else None
        out: dict[str, Any] = {"states": [], "other": [], "why": {}, "days": 0}
        if rm and rm.engine == "standard" and model:
            ch = Charts(rt, room, every=True)
            adjustable = {r for r, ls in rm.lights.items() if ls.curve not in ("fixed", "switch")}
            out = find(rt.echo.load_slots(room), rt.datalab.states(room), ch.roles, adjustable, ch.levels, not has_al, settled)
            for s in out["states"]:
                s["hidden"] = str(s["id"] or "").startswith("-")
                s["id"] = None if s["hidden"] else s["id"]
        return out

    def all(self, room: str) -> list[dict[str, Any]]:
        return [s for s in self.room(room)["states"] if not s["hidden"]]

    def now(self, room: str) -> dict[str, Any] | None:
        """The state the room looks to be in at this moment, or None if it's unlike all of them. The engine asks this
        every few seconds, so it goes by what is already known."""
        live, known = self.rt.live_state(room), self._kept.last(room)
        if not live or not live.get("keys") or not known:
            return None
        return pick([s for s in known["states"] if not s["hidden"]], *live["keys"])
