"""What today is likely to look like: which of the room's states to expect, and when.

No model to train. Every past day is a row of 96 quarter hours, each with what the room was doing: one of its states
(found.py), nobody in, asleep, and so on. To look ahead, the past days are weighed by how much they are like today (the
same kind of day, recent, and the last three hours spent the same way), and the chance of something at a given time is
the weighted share of those days that had it.

It has to earn its place. Every recent day is forecast again from only the days before it, at 06:00, 12:00 and 18:00,
and compared with what happened. The same is done for the simplest guess worth beating: "the same as usual at this time
on a weekday", or a weekend day. Whichever was right more often is used, and the page shows both numbers.

A forecast never sets a light. It is only shown.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from .found import ASLEEP, OTHER
from .kept import Kept

STEP = 15                 # minutes
N = 1440 // STEP
MIN_DAYS = 3              # days on record before there's anything to say
REACH = 90                # days back that count
HALF_LIFE = 28            # days: a month ago counts half as much as today
SAME_KIND, OTHER_KIND = 0.6, 0.05  # another weekday or weekend day; a weekend day for a weekday
LATELY = 12               # quarter hours: what the last three hours must agree on
CHECKS = (24, 48, 72)     # 06:00, 12:00, 18:00
TESTS = 28                # days that are forecast again to see how often it's right
LIKELY = 0.5
OUT = ("empty", "asleep")  # no light wanted

Day = list  # 96 labels, None where nothing is known


def labels(slots: list[dict[str, Any]], row_of: dict[int, str], why: dict[int, str]) -> dict[str, Day]:
    """{date: what the room was doing, per quarter hour}: whatever filled most of it."""
    seen: dict[str, list[Counter]] = defaultdict(lambda: [Counter() for _ in range(N)])
    for s in slots:
        if s.get("intent") in ASLEEP:
            k = "asleep"
        elif s.get("occupied") is None:
            continue
        elif s["occupied"] != 1 or s.get("intent") == "away":
            k = "empty"
        else:
            k = row_of.get(s.get("state")) or why.get(s.get("state"), "few")
        seen[s["slot"][:10]][s["minute_of_day"] // STEP][k] += 1
    return {d: [c.most_common(1)[0][0] if c else None for c in row] for d, row in seen.items()}


def weigh(days: dict[str, Day], day: date, at: int, today: Day, alike: bool) -> list[tuple[float, Day]]:
    """The days before `day`, each with how much it counts. Not `alike` = the plain guess: every weekday, or every
    weekend day, counts the same (or simply every day, until there is one of that kind)."""
    def kind(d: date) -> bool:
        return d.weekday() > 4

    def age_of(d: str) -> int:
        return (day - date.fromisoformat(d)).days

    if not alike:
        near = [(d, row) for d, row in days.items() if 0 < age_of(d) <= REACH]
        return [(1.0, row) for d, row in near if kind(date.fromisoformat(d)) == kind(day)] or [(1.0, row) for _, row in near]
    out = []
    for d, row in days.items():
        age = age_of(d)
        if not 0 < age <= REACH:
            continue
        w = 0.5 ** (age / HALF_LIFE)
        if age % 7:
            w *= SAME_KIND if kind(date.fromisoformat(d)) == kind(day) else OTHER_KIND
        both = [a == b for a, b in zip(today[max(0, at - LATELY):at], row[max(0, at - LATELY):at]) if a and b]
        if both:
            w *= math.exp(-3 * (1 - sum(both) / len(both)))
        out.append((w, row))
    return out


def chances(weighed: list[tuple[float, Day]], at: int) -> list[dict[str, float]]:
    """Per quarter hour from `at` on: {what: chance}."""
    out = []
    for i in range(at, N):
        got: dict[str, float] = defaultdict(float)
        for w, row in weighed:
            if row[i]:
                got[row[i]] += w
        total = sum(got.values())
        out.append({k: v / total for k, v in got.items()} if total else {})
    return out


def score(days: dict[str, Day], today: date) -> dict[str, Any] | None:
    """How often each way of guessing was right about the rest of a day it hadn't seen."""
    right, total, used = Counter(), 0, set()
    past = sorted(d for d in days if d < today.isoformat())
    for d in past[MIN_DAYS:][-TESTS:]:
        real, day = days[d], date.fromisoformat(d)
        for at in CHECKS:
            known = [i for i in range(at, N) if real[i]]
            if not known:
                continue
            for name in ("alike", "usual"):
                p = chances(weigh(days, day, at, real, name == "alike"), at)
                right[name] += sum(bool(p[i - at]) and max(p[i - at], key=p[i - at].get) == real[i] for i in known)
            total += len(known)
            used.add(d)
    if len(used) < MIN_DAYS:
        return None
    return {"days": len(used), "alike": round(right["alike"] / total, 3), "usual": round(right["usual"] / total, 3)}


def coming(weighed: list[tuple[float, Day]], at: int, now: str | None) -> list[dict[str, Any]]:
    """States still likely to start today, in order, each with its chance and its usual start. Ten days out of ten isn't
    certainty, so the chance is held back by how few days there are (Laplace's rule: 10 of 10 is 92 %, 3 of 3 is 80 %)."""
    starts: dict[str, list[tuple[int, float]]] = defaultdict(list)
    total = squares = 0.0
    for w, row in weighed:
        if not any(row[at:]):
            continue
        total += w
        squares += w * w
        first: dict[str, int] = {}
        for i in range(at, N - 1):
            k = row[i]
            if k and k not in OTHER and k == row[i + 1] and (i == at or row[i - 1] != k):
                first.setdefault(k, i)
        for k, i in first.items():
            starts[k].append((i, w))
    n = total * total / squares if squares else 0  # days, counting the ones that hardly weigh as hardly there
    out = []
    for k, when in starts.items():
        have = sum(w for _, w in when)
        if k == now or have / total < LIKELY:
            continue
        # The middle one of the real starts, never an average: 07:00 and 17:30 don't make 12:15
        half, i = have / 2, at
        for i, w in sorted(when):
            half -= w
            if half <= 0:
                break
        out.append({"key": k, "at": f"{i * STEP // 60:02d}:{i * STEP % 60:02d}", "chance": round((have / total * n + 1) / (n + 2), 2), "now": i <= at,
                    "_i": i})
    return [{k: v for k, v in x.items() if k != "_i"} for x in sorted(out, key=lambda x: (x["_i"], -x["chance"]))]


def _hours(vals: list[float | None]) -> list[float | None]:
    per = 60 // STEP
    out = []
    for h in range(24):
        v = [x for x in vals[h * per:(h + 1) * per] if x is not None]
        out.append(round(sum(v) / len(v), 2) if v else None)
    return out


class Forecast:
    """`rt` is the engine runtime. The past is sorted out once per rebuild; looking ahead from it takes milliseconds."""

    def __init__(self, rt: Any) -> None:
        self.rt, self._kept = rt, Kept(rt.datalab.redoing.__contains__)

    def _past(self, room: str, found: dict[str, Any], fresh: bool = False) -> dict[str, Any]:
        rt = self.rt
        model = rt.echo.load_model(room, "states")
        row_of = {p: str(n) for n, s in enumerate(found["states"]) if not s["hidden"] for p in s["patterns"]}
        why = found.get("why", {})

        def work_out() -> dict[str, Any]:
            today = datetime.now(rt.datalab.tz()).date()
            lo = (today - timedelta(days=REACH + TESTS)).isoformat()
            days = labels(rt.echo.load_slots_between(room, lo, (today + timedelta(days=1)).isoformat()), row_of, why)
            return {"days": days, "score": score(days, today)}

        return self._kept.get(room, (rt.echo.slots_stamp(room), model and model[0]), (row_of, why), work_out, fresh)

    def learn(self, room: str) -> None:
        """For the hourly job, once the room's states are known."""
        self._past(room, self.rt.found.room(room), fresh=True)

    def today(self, room: str, now: datetime | None = None) -> dict[str, Any]:
        rt = self.rt
        found = rt.found.room(room)
        past = self._past(room, found)
        now = (now or datetime.now(rt.datalab.tz())).astimezone(rt.datalab.tz())
        day, at = now.date(), (now.hour * 60 + now.minute) // STEP
        days = past["days"]
        before = [d for d in days if 0 < (day - date.fromisoformat(d)).days <= REACH]
        if len(before) < MIN_DAYS or not found["states"]:
            return {"ready": False, "days": len(before)}

        so_far: Day = list(days.get(day.isoformat()) or [None] * N)
        so_far[at:] = [None] * (N - at)
        here = self._here(room, found)
        doing = here or next((k for k in reversed(so_far[max(0, at - 4):at]) if k), None)
        lately = so_far[:at] + [here] + [None] * (N - at - 1)  # this very moment isn't in the history yet
        sc = past["score"]
        alike = sc is None or sc["alike"] > sc["usual"]
        weighed = weigh(days, day, at + 1 if here else at, lately, alike)
        ahead = chances(weighed, at)
        first = chances(weigh(days, day, 0, so_far, alike), 0)  # what it would have said at midnight

        rows = []
        names = [(str(n), s["name"], None) for n, s in enumerate(found["states"]) if not s["hidden"]]
        for key, name, kind in names + [(k, v, k) for k, v in OTHER.items()]:
            did = [None if v is None else float(v == key) for v in so_far]
            will = [None] * at + [p.get(key, 0.0) if p else None for p in ahead]
            guess = [p.get(key, 0.0) if p else None for p in first]
            if any(did[:at]) or max((v or 0 for v in will), default=0) >= 0.15:
                rows.append({"key": key, "name": name, "kind": kind, "happened": _hours(did), "ahead": _hours(will),
                             "guess": _hours(guess)})
        return {
            "ready": True, "days": len(before), "now": now.hour, "step": STEP, "rows": rows,
            "here": next((n for k, n, _ in names if k == here), None),
            "coming": [{**c, "name": next(n for k, n, _ in names if k == c["key"])} for c in coming(weighed, at, doing)],
            "inside": [None] * at + [round(1 - sum(p.get(k, 0.0) for k in OUT), 2) if p else None for p in ahead],
            "score": sc, "by": "alike" if alike else "usual",
        }

    def _here(self, room: str, found: dict[str, Any]) -> str | None:
        if not self.rt.live:
            return None
        if not self.rt.current_inputs(room).occupied:
            return "empty"
        s = self.rt.found.now(room)
        return next((str(n) for n, x in enumerate(found["states"]) if x is s), None)
