"""States found in your history: patterns worth a name.

A learned pattern (states.py) says *when* something recurs: weekdays 20-23, sofa, TV on. This works out what you do
with each light then, compared with what the curve would have given at those same moments, so it holds in June and in
December. If that differs from what you usually do in the room, on enough days, it is offered: "what's this?".
Nothing is saved until you say. (Always using 70 % of normal, or never using a lamp, isn't a state: it's you.)

What counts as evidence:
  * a level Lantern set never does, or it would learn from itself;
  * which lights are on or off counts from anyone else;
  * how bright counts only when a person set it, or when nobody knows but the house has no Adaptive Lighting. Old
    history doesn't say who set a level, and copying Adaptive Lighting isn't learning what you like;
  * days that disagree are never averaged: that light is reported as "varies" and left alone.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime
from statistics import median
from typing import Any, Callable

from .states import _d2, describe, keys_match

MIN_DAYS = 3            # separate days before a pattern is worth asking about
DAY_SLOTS = 3           # 15 minutes of it makes a day count
SAMPLES = 36            # moments per pattern at which the plan is worked out
AGREE = 0.6             # share of days that must agree on a level
CLOSE = 0.3             # |ln|: within roughly a third is agreeing
DIFFERENT = 0.2         # |ln|: less than about 20 % from your usual is just your usual
MAX_SHOWN = 3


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


def _typical_minute(members: list[dict[str, Any]]) -> int:
    a = [2 * math.pi * s["minute_of_day"] / 1440 for s in members]
    return round((math.atan2(sum(map(math.sin, a)), sum(map(math.cos, a))) % (2 * math.pi)) / (2 * math.pi) * 1440) % 1440


def candidate(pattern: dict[str, Any], members: list[dict[str, Any]], zones: list[str], roles: list[str],
              adjustable: set[str], plan: Callable[[datetime, dict[str, Any]], dict[str, float]],
              brightness_known: bool) -> dict[str, Any] | None:
    by_day: dict[str, list[dict]] = defaultdict(list)
    for s in members:
        by_day[s["slot"][:10]].append(s)
    members = [s for d in by_day.values() if len(d) >= DAY_SLOTS for s in d]
    n_days = len({s["slot"][:10] for s in members})
    if n_days < MIN_DAYS:
        return None

    step = max(1.0, len(members) / SAMPLES)
    sample = [members[int(i * step)] for i in range(min(SAMPLES, len(members)))]
    planned = [(s, plan(datetime.fromisoformat(s["slot"]), s)) for s in sample]
    if sum(any(v > 0 for v in p.values()) for _, p in planned) < 0.5 * len(planned):
        return None  # bright enough without lamps: there's no "share of normal" to learn

    lights, unsure = [], False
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
            unsure |= hidden and level is None
            if level is not None:
                level = round(max(0.05, min(1.5, level)), 2)
        lights.append({"light": r, "use": use, "level": level})
    m = _typical_minute(members)
    tv = sum(1 for s in members if s.get("media") == 1) >= 0.6 * len(members)
    return {
        "key": pattern["centroid"], "keys": pattern["keys"], "when": describe(members, zones), "days": n_days,
        "minutes_a_day": round(len(members) * 5 / n_days), "lights": lights, "brightness_unsure": unsure,
        "dates": sorted({s["slot"][:10] for s in members}), "at": f"{m // 60:02d}:{m % 60:02d}", "tv": tv,
    }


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


def find(slots: list[dict[str, Any]], model: dict[str, Any], roles: list[str], adjustable: set[str],
         plan: Callable[[datetime, dict[str, Any]], dict[str, float]], brightness_known: bool,
         settled: list[list[list[float]]]) -> list[dict[str, Any]]:
    """Patterns worth asking about, the ones you spend most time in first. `settled` = already named or dismissed."""
    members: dict[int, list[dict]] = defaultdict(list)
    for s in slots:
        # Asleep, or nobody there: lights being off then says nothing about how you like them
        if s.get("state") is not None and s.get("occupied") == 1 and s.get("intent") not in ("sleep", "nightlight", "away"):
            members[s["state"]].append(s)
    cands = [(st, c) for st in model.get("states", []) if members[st["id"]] and
             (c := candidate(st, members[st["id"]], model.get("zones", []), roles, adjustable, plan, brightness_known))]
    norm = usual([c for _, c in cands])
    out = [c for st, c in cands if stands_out(c, norm) and not any(keys_match(st["keys"], k) for k in settled)]
    for c in out:
        for x in c["lights"]:
            x["usual"] = norm[x["light"]]["use"] == x["use"] == "off"  # off, but it nearly always is
    return sorted(out, key=lambda c: -c["days"] * c["minutes_a_day"])


def pick(found: list[dict[str, Any]], key: list[float]) -> dict[str, Any] | None:
    """The one the question was about. Patterns are renumbered every hour, so they're matched by where they sit."""
    near = [c for c in found if keys_match([c["key"]], [key])]
    return min(near, key=lambda c: _d2(c["key"], key), default=None)


class Found:
    """`rt` is the engine runtime. Worked out again only when the history, the curve or your answers change."""

    def __init__(self, rt: Any) -> None:
        self.rt, self._cache = rt, {}

    def _dismissed(self, room: str) -> list[list[list[float]]]:
        return self.rt.datalab._get(room, "found_dismissed")

    def dismiss(self, room: str, cand: dict[str, Any]) -> None:
        self.rt.datalab._put(room, "found_dismissed", [*self._dismissed(room), cand["keys"]])

    def all(self, room: str) -> list[dict[str, Any]]:
        from .charts import Charts

        rt = self.rt
        settled = self._dismissed(room) + [i.patterns[room] for i in rt.intentions.all() if i.patterns.get(room)]
        has_al = any(e.startswith("switch.adaptive_lighting") for e in rt.bridge.states)
        model = rt.echo.load_model(room, "states")
        key = (rt.echo.slots_stamp(room), model and model[0], settled, has_al, rt.house_overrides(), list(rt.rooms[room].bulbs))
        hit = self._cache.get(room)
        if hit and hit[0] == key:
            return hit[1]
        house = rt.house_model()
        rm = house.rooms.get(room) if house else None
        out: list[dict[str, Any]] = []
        if rm and rm.engine == "standard" and model:
            ch = Charts(rt, room, every=True)
            adjustable = {r for r, ls in rm.lights.items() if ls.curve not in ("fixed", "switch")}
            out = find(rt.echo.load_slots(room), rt.datalab.states(room), ch.roles, adjustable, ch.levels, not has_al, settled)
        self._cache[room] = (key, out)
        return out
