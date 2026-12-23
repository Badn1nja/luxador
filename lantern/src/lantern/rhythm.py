"""The shape of a day, learned from what the lights really did.

Darkness says *whether* a room needs light. How much of it feels right also depends on the time: full at breakfast, less
as the evening goes on. This reads that shape from the history: for each hour someone was in and it was dark outside,
how bright was the brightest light? The answer is 24 numbers, offered as the room's own "brightest" for each hour in
place of one flat 100 %.

It's a record of levels, not of wishes: if Adaptive Lighting was setting them, these are its levels, and the page says
so. Levels Lantern set itself never count, or it would learn from its own guesses.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from statistics import median
from typing import Any

from .kept import Kept

MIN_DAYS = 3          # separate days before an hour counts
MIN_HOURS = 3         # hours known before there's a shape at all
DARK_SUN = 0.0        # sun below the horizon: whatever the sensor says, the lamps are doing the work
ASLEEP = ("sleep", "nightlight", "away")


def _fill(hours: list[float | None]) -> list[float]:
    """Hours without evidence (usually daytime) are drawn as a straight line between their neighbours, round the clock."""
    known = [h for h, v in enumerate(hours) if v is not None]
    out = []
    for h in range(24):
        if hours[h] is not None:
            out.append(float(hours[h]))
            continue
        before = max((k for k in known if k < h), default=known[-1] - 24)
        after = min((k for k in known if k > h), default=known[0] + 24)
        a, b = hours[before % 24], hours[after % 24]
        out.append(a + (b - a) * (h - before) / (after - before))
    return out


def learn_day(slots: list[dict[str, Any]], lights: list[str], al_present: bool = False) -> dict[str, Any]:
    """Usual level by hour, and each light's share of the brightest one. `lights` = the ones that can be dimmed."""
    by_hour: dict[int, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    shares: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    who: Counter = Counter()
    for s in slots:
        sun = s.get("sun_elev")
        if s.get("occupied") != 1 or sun is None or sun >= DARK_SUN or s.get("intent") in ASLEEP:
            continue
        by = s.get("set_by") or {}
        on = {r: v for r in lights if (v := (s.get("lights") or {}).get(r)) and by.get(r) != "lantern"}
        if not on:
            continue
        top = max(on.values())
        day = s["slot"][:10]
        by_hour[s["minute_of_day"] // 60][day].append(top)
        for r, v in on.items():
            who[by.get(r) or ("unknown" if al_present else "history")] += 1
            shares[r][day].append(v / top)
    hours = [round(median(median(v) for v in by_hour[h].values()), 1) if len(by_hour[h]) >= MIN_DAYS else None
             for h in range(24)]
    known = sum(v is not None for v in hours)
    days = len({d for h in by_hour.values() for d in h})
    if known < MIN_HOURS:
        return {"ok": False, "days": days, "hours": hours}
    full = _fill(hours)
    smooth = [round(max(1.0, min(100.0, (full[h - 1] + 2 * full[h] + full[(h + 1) % 24]) / 4))) for h in range(24)]
    machine = sum(who[k] for k in ("adaptive_lighting", "automation", "unknown"))
    return {
        "ok": True, "days": days, "hours": hours, "shape": smooth,
        "shares": {r: round(max(0.25, min(1.0, median(median(v) for v in d.values()))) * 20) / 20
                   for r, d in shares.items() if len(d) >= MIN_DAYS},
        "by_machine": machine >= 0.3 * sum(who.values()),  # something automatic set a good part of these
    }


def learn_night(sleep_wake: dict[str, Any]) -> dict[str, Any] | None:
    """When this room usually goes dark for the night and gets going again, on weekdays."""
    a, b = (sleep_wake.get(k, {}).get("weekday") for k in ("sleep", "wake"))
    if not a or not b or min(a["n"], b["n"]) < 5:
        return None

    def quarter(v: str) -> str:
        m = round((int(v[:2]) * 60 + int(v[3:])) / 15) * 15 % 1440
        return f"{m // 60:02d}:{m % 60:02d}"

    return {"from": quarter(a["median"]), "to": quarter(b["median"]), "nights": min(a["n"], b["n"])}


class Shape:
    """The day's shape for the pages: what was learned, what's in use, and whether to offer it. `rt` = engine runtime."""

    def __init__(self, rt: Any) -> None:
        self.rt, self._kept = rt, Kept(rt.datalab.redoing.__contains__)

    def learned(self, room: str, fresh: bool = False) -> dict[str, Any]:
        rt = self.rt
        house = rt.house_model()
        lights = house.rooms[room].lights if house and room in house.rooms else {}
        dims = [r for r in rt.rooms[room].bulbs if r not in lights or lights[r].curve not in ("fixed", "switch")]
        has_al = any(e.startswith("switch.adaptive_lighting") for e in list(rt.bridge.states))

        def work_out() -> dict[str, Any]:
            from .datalab import sleep_wake_times

            slots = rt.echo.load_slots(room)
            return {**learn_day(slots, dims, has_al), "night": learn_night(sleep_wake_times(slots)), "usual": usual_day(slots, dims)}

        return self._kept.get(room, rt.echo.slots_stamp(room), (dims, has_al), work_out, fresh)

    def patch(self, room: str) -> dict[str, Any]:
        """House-model settings for the learned shape. A light you already gave its own scale keeps it."""
        got, house = self.learned(room), self.rt.house_model()
        if not got["ok"]:
            raise ValueError("There isn't enough history for this room yet.")
        lights = house.rooms[room].lights
        return {"rhythm": got["shape"], "lights": {r: {"scale": v} for r, v in got["shares"].items()
                                                   if r in lights and lights[r].scale == 1.0 and v != 1.0}}

    def offer(self, room: str) -> dict[str, Any] | None:
        """Worth asking about: a learned day that really differs from what the room does now, not yet answered."""
        house = self.rt.house_model()
        rm = house.rooms.get(room) if house else None
        if not rm or rm.engine != "standard" or rm.rhythm or self.rt.datalab._get(room, "shape_dismissed"):
            return None
        got = self.learned(room)
        if not got["ok"]:
            return None
        from .standard import brightest, night_lid

        gaps = [abs(v - min(brightest(h * 60 + 30, house.curve), night_lid(h * 60 + 30, house.curve)))
                for h, v in enumerate(got["hours"]) if v is not None]
        if sum(gaps) / len(gaps) < 8:
            return None
        return {"days": got["days"], "by_machine": got["by_machine"], "shape": got["shape"]}

    def dismiss(self, room: str) -> None:
        self.rt.datalab._put(room, "shape_dismissed", [True])


def usual_day(slots: list[dict[str, Any]], lights: list[str], step: int = 15) -> list[float | None]:
    """The brightest light by time of day while someone was in, whoever set it: the median over the days on record."""
    seen: dict[int, list[float]] = defaultdict(list)
    for s in slots:
        vals = [v for r in lights if (v := (s.get("lights") or {}).get(r)) is not None]
        if s.get("occupied") == 1 and vals and s.get("intent") not in ASLEEP:
            seen[s["minute_of_day"] // step].append(max(vals))
    return [round(median(seen[k]), 1) if len(seen[k]) >= 3 else None for k in range(1440 // step)]