"""Day, week and year: what the lights did, against what the curve would have done.

"Planned" is the engine itself (resolve_room) run for that moment with *today's* settings, as if someone were in the
room: no intention, layers, pins or manual nudges. Where Echo has a lux reading for the moment, the plan uses it, so a
gloomy day plans more light; otherwise (the future, gaps) it uses the sun. Because it is recomputed, changing the curve
shows at once how it would have fitted the past.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from .models import RoomInputs
from .resolver import resolve_room
from .standard import HouseModel

SLOT_MIN = 5
DAY_SLOTS = 1440 // SLOT_MIN


def hourly_rows(slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Five-minute slots summed into hours: small enough to keep for ever, so years can be compared.

    Sums and counts, not averages, so hours can be combined into weeks and months without distortion.
    """
    out: dict[str, dict[str, Any]] = {}
    for s in slots:
        lights = {r: v for r, v in (s.get("lights") or {}).items() if v is not None}
        if not lights:
            continue
        h = out.setdefault(s["slot"][:13], {"hour": s["slot"][:13], "n": 0, "any_on": 0, "lights": {}})
        h["n"] += 1
        h["any_on"] += any(v > 0 for v in lights.values())
        for r, v in lights.items():
            c = h["lights"].setdefault(r, [0.0, 0, 0])  # sum of %, slots known, slots on
            c[0], c[1], c[2] = round(c[0] + v, 1), c[1] + 1, c[2] + (v > 0)
    return list(out.values())


def _mean(vals: list[Any]) -> float | None:
    v = [x for x in vals if x is not None]
    return round(sum(v) / len(v), 1) if v else None


def _any(vals: list[Any]) -> int | None:
    v = [x for x in vals if x is not None]
    return int(any(v)) if v else None


class Charts:
    """`light` is one light group, or None for the room: its brightest light, leaving out plain on/off ones."""

    def __init__(self, rt: Any, room: str, light: str | None = None, every: bool = False) -> None:
        self.rt, self.room, self.light = rt, room, light
        self.house: HouseModel | None = rt.house_model()
        rcfg = rt.rooms[room]
        rm = self.house.rooms.get(room) if self.house else None
        standard = rm is not None and rm.engine == "standard"
        switches = {r for r, ls in rm.lights.items() if ls.curve == "switch"} if standard else set()
        self.roles = [light] if light else list(rcfg.bulbs) if every else ([r for r in rcfg.bulbs if r not in switches] or list(rcfg.bulbs))
        self.rcfg = rcfg.model_copy(update={"bulbs": {r: rcfg.bulbs[r] for r in self.roles}})
        # Watching one light means asking what it does when you're where it belongs (at the desk, say)
        self.own_zone = self.house.owner(room, light)[0] if light and standard else None
        self.all_bulbs = rcfg.bulbs

    # ---- planned
    def plan(self, t: datetime, slot: dict[str, Any] | None = None) -> float | None:
        """The room's brightest light if you were in it."""
        return max(self._if_in(t, slot).values(), default=None)

    def _if_in(self, t: datetime, slot: dict[str, Any] | None) -> dict[str, float]:
        """Each light if you were in. Not seen in any zone? Then as if you were in all of them."""
        if not (slot or {}).get("zones"):
            slot = {**(slot or {}), "zones": list(self.rcfg.presence.zones)}
        return self.levels(t, slot)

    def levels(self, t: datetime, slot: dict[str, Any] | None = None) -> dict[str, float]:
        """What the curve would give each light at that moment. Empty when there's nothing to go on."""
        slot = slot or {}
        sun, lux = self.rt.sun_at(t), slot.get("lux_in")
        if sun is None and lux is None:
            return {}
        zones = {z: True for z in (slot.get("zones") or [])}
        if self.own_zone:
            zones[self.own_zone] = True
        states = {}
        if lux is not None:  # the engine takes our own lamps back out of the reading
            for role, v in (slot.get("lights") or {}).items():
                for e in self.all_bulbs.get(role, []):
                    states[e] = {"state": "on" if v else "off", "attributes": {"brightness": (v or 0) * 2.55}}
        # Darkness needs every lamp's share, so it is worked out on the whole room, then applied to the chosen lights
        inp = RoomInputs(occupied=True, ambient_lux=lux or 0.0, zones=zones, sun_elev=sun, entity_states=states,
                         lux_source="sensor" if lux is not None else "unavailable")
        if self.house:
            from .resolver import standard_darkness

            inp.darkness = standard_darkness(self.house, self.rt.rooms[self.room], inp)[0]
        ev = resolve_room(self.rcfg, self.rt.schemas, inp, t, overlay_weights={}, seasonal=self.rt.seasonal_now(t),
                          house=self.house)
        return {k: float(r.brightness_pct) for k, r in ev.roles.items() if not r.hands_off}

    def _actual(self, slot: dict[str, Any]) -> float | None:
        vals = [v for r, v in (slot.get("lights") or {}).items() if r in self.roles and v is not None]
        return max(vals) if vals else None

    # ---- day and week
    def days(self, end: date, count: int) -> dict[str, Any]:
        start = end - timedelta(days=count - 1)
        step = 5 if count == 1 else 15
        lo, hi = f"{start}T00:00", f"{end + timedelta(days=1)}T00:00"
        by = {s["slot"]: s for s in self.rt.echo.load_slots_between(self.room, lo, hi)}
        corrs = [c for c in self.rt.echo.corrections_between(self.room, lo, hi) if not self.light or c["role"] == self.light]
        each = Charts(self.rt, self.room, every=True) if count == 1 and not self.light else None
        out = [self._day(start + timedelta(days=k), step, by, corrs, each) for k in range(count)]
        self._intentions(out, lo, hi)
        return {"room": self.room, "light": self.light, "step": step, "days": out, "stats": self._stats(out, step),
                "last": max(by, default=None)}

    def _day(self, d: date, step: int, by: dict[str, dict], corrs: list[dict], each: "Charts | None" = None) -> dict[str, Any]:
        """One day in steps. `each` adds a row for every light, plain on/off ones included."""
        base = datetime(d.year, d.month, d.day)
        rows: dict[str, dict[str, list]] = {r: {"actual": [], "plan": []} for r in (each.roles if each else [])}
        cols: dict[str, list] = {k: [] for k in ("actual", "plan", "lux", "occupied")}
        for m in range(0, 1440, step):
            t = base + timedelta(minutes=m)
            group = [s for k in range(0, step, SLOT_MIN)
                     if (s := by.get((t + timedelta(minutes=k)).strftime("%Y-%m-%dT%H:%M")))]
            cols["actual"].append(_mean([self._actual(s) for s in group]))
            cols["lux"].append(_mean([s.get("lux_in") for s in group]))
            cols["occupied"].append(_any([s.get("occupied") for s in group]))
            levels = (each or self)._if_in(t, group[0] if group else None)
            cols["plan"].append(max((v for r, v in levels.items() if r in self.roles), default=None))
            for r, row in rows.items():
                row["actual"].append(_mean([(s.get("lights") or {}).get(r) for s in group]))
                row["plan"].append(levels.get(r))
        key = d.isoformat()
        changes = [{"minute": int(c["context"]["local"][11:13]) * 60 + int(c["context"]["local"][14:16]),
                    "role": c["role"], "from": c["from_pct"], "to": c["to_pct"],
                    "who": "you, in Lantern" if c.get("actor") == "you" else "someone in Home Assistant" if c["kind"] == "user" else "a wall switch or other device"}
                   for c in corrs if c["context"]["local"][:10] == key]
        sun = self._sun(d)
        return {"date": key, **cols, "changes": sorted(changes, key=lambda c: c["minute"]), "intentions": [],
                "lights": [{"light": r, **row} for r, row in rows.items()],
                "sunrise": sun.get("sunrise"), "sunset": sun.get("sunset")}

    def _sun(self, d: date) -> dict[str, Any]:
        model = self.rt.seasonal_model()
        days = model.table(d.year)["days"] if model.located else []
        return next((x for x in days if x["date"] == d.isoformat()), {})

    def _intentions(self, days: list[dict[str, Any]], lo: str, hi: str) -> None:
        tz = self.rt.datalab.tz()
        now = datetime.now(tz).replace(tzinfo=None)
        names = {i.id: i.name for i in self.rt.intentions.all()} | {"normal": "Just the curve"}
        local = lambda iso: datetime.fromisoformat(iso).astimezone(tz).replace(tzinfo=None)  # noqa: E731
        first, last = datetime.fromisoformat(lo), datetime.fromisoformat(hi)
        for e in self.rt.echo.load_intention_log(self.room, limit=5000):
            if e["source"] in ("rejected", "named"):
                continue
            a, b = local(e["ts"]), local(e["end_ts"]) if e["end_ts"] else now
            if b <= first or a >= last:
                continue
            for d in days:
                d0 = datetime.fromisoformat(d["date"])
                m0, m1 = ((x - d0).total_seconds() / 60 for x in (a, b))
                if m1 > 0 and m0 < 1440:
                    d["intentions"].append({"from": max(0, round(m0)), "to": min(1440, round(m1)),
                                            "name": names.get(e["intention"], e["intention"].replace("_", " ").capitalize())})
        for d in days:
            d["intentions"].sort(key=lambda x: x["from"])

    @staticmethod
    def _stats(days: list[dict[str, Any]], step: int) -> dict[str, Any]:
        rows = [(a, p, o) for d in days for a, p, o in zip(d["actual"], d["plan"], d["occupied"])]
        known = [a for a, _, _ in rows if a is not None]
        here = [o for _, _, o in rows if o is not None]
        gaps = [a - p for a, p, o in rows if o and a is not None and p is not None]
        return {"on_hours": round(sum(a > 0 for a in known) * step / 60, 1) if known else None,
                "here_hours": round(sum(here) * step / 60, 1) if here else None,
                "gap": round(sum(gaps) / len(gaps)) if gaps else None,
                "changes": sum(len(d["changes"]) for d in days)}

    # ---- year
    def year(self, year: int) -> dict[str, Any]:
        this, last = self.rt.echo.load_hourly(self.room, year), self.rt.echo.load_hourly(self.room, year - 1)
        model = self.rt.seasonal_model()
        table = model.table(year)["days"] if model.located else None
        weeks = []
        sums: dict[tuple[int, int], list[float]] = {}
        for r in this:
            d = date.fromisoformat(r["hour"][:10])
            v = self._hour_mean(r)
            if v is not None:
                c = sums.setdefault((min(51, (d.timetuple().tm_yday - 1) // 7), int(r["hour"][11:13])), [0.0, 0])
                c[0], c[1] = c[0] + v * r["n"], c[1] + r["n"]
        for w in range(52):
            first = date(year, 1, 1) + timedelta(days=7 * w)
            mid = datetime(first.year, first.month, first.day) + timedelta(days=3, minutes=30)
            sun = table[7 * w + 3] if table else {}
            weeks.append({
                "start": first.isoformat(), "sunrise": sun.get("sunrise"), "sunset": sun.get("sunset"),
                "actual": [round(c[0] / c[1], 1) if (c := sums.get((w, h))) else None for h in range(24)],
                "plan": [self.plan(mid + timedelta(hours=h)) if table else None for h in range(24)]})
        have = self.rt.echo.hourly_years(self.room)
        now = datetime.now(self.rt.datalab.tz()).year
        return {"room": self.room, "light": self.light, "year": year, "located": bool(table), "weeks": weeks,
                "months": self._months(this), "last_year_months": self._months(last),
                "years": sorted({*have, now, year}), "days_recorded": len({r["hour"][:10] for r in this})}

    def _hour_mean(self, r: dict[str, Any]) -> float | None:
        vals = [c[0] / c[1] for role, c in r["lights"].items() if role in self.roles and c[1]]
        return max(vals) if vals else None

    def _months(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Hours a day with the light on, per month, over the time actually recorded (at least a day of it)."""
        on, n = [0] * 12, [0] * 12
        for r in rows:
            m = int(r["hour"][5:7]) - 1
            if self.light:
                c = r["lights"].get(self.light, [0, 0, 0])
                on[m], n[m] = on[m] + c[2], n[m] + c[1]
            else:
                on[m], n[m] = on[m] + r["any_on"], n[m] + r["n"]
        return [{"hours": round(24 * on[m] / n[m], 1) if n[m] >= DAY_SLOTS else None,
                 "days": round(n[m] / DAY_SLOTS)} for m in range(12)]


def parse_day(v: str | None, tz: Any) -> date:
    return date.fromisoformat(v) if v else datetime.now(timezone.utc).astimezone(tz).date()
