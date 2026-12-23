"""What Lantern reads for a room, cleaned up, in one place: light, people, TV and sun.

Home Assistant hands over raw entities that can be missing, unavailable or plain odd. This is the only place they are
turned into facts, and every fact says where it came from, so the engine, the pages and the learning can't disagree.

Light needs exactly one sensor. Everything else about it is worked out from that sensor and the room's history:

    room lux  ->  daylight (our own lamps taken off)  ->  dark / dim / bright / sunny
              ->  highest and lowest in 24 h (or your own "24h max" sensor, when it is reporting)
              ->  what the next hours look like, from the sun and how bright the sky is now
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .lux import learn, predict_daylight
from .models import RoomInputs
from .resolver import room_daylight, standard_darkness
from .standard import CurveSettings

SUNNY_TIMES = 3.0       # daylight this many times "bright enough" reads as sunny
DAY_SUN = 5.0           # below this height the sun says little about how clear the sky is
LOOK_AHEAD_HOURS = 16
SEEN_DAYS = 14          # how far back to look for the brightest daylight this sensor has seen
MIN_SEEN_DAYS = 3


def number(state: dict[str, Any] | None) -> float | None:
    """A sensor's value as a usable number: None for unavailable, unknown, negative or not a number."""
    try:
        v = float((state or {}).get("state"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v >= 0 else None


def combine_media(states: dict[str, dict[str, Any]], entities: list[str]) -> str:
    """One state for several media devices: playing if any is, else the first real state, else off."""
    seen = [str((states.get(e) or {}).get("state", "unavailable")) for e in entities]
    for want in ("playing", "buffering"):
        if want in seen:
            return want
    real = [s for s in seen if s not in ("unavailable", "unknown")]
    return real[0] if real else "off"


def light_word(darkness: float, daylight: float | None, curve: CurveSettings) -> str:
    """One word for how bright it is, on the same scale the lights use."""
    if darkness >= 0.85:
        return "dark"
    if darkness > 0:
        return "dim"
    return "sunny" if daylight is not None and daylight >= SUNNY_TIMES * curve.bright_lux else "bright"


def outlook(daylight: float, sun: float, model: dict[str, Any] | None, curve: CurveSettings,
            sun_at: Callable[[datetime], float | None], now: datetime) -> dict[str, Any] | None:
    """The next hours if the sky stays as it is: hourly daylight, and when the room starts or stops needing light."""
    if not model or sun_at(now) is None:
        return None
    expected = predict_daylight(model, sun) or 0.0
    sky_known = sun >= DAY_SUN and expected > 0
    sky = max(0.2, min(3.0, daylight / expected)) if sky_known else 1.0

    def at(t: datetime) -> float:
        return (predict_daylight(model, sun_at(t)) or 0.0) * sky

    bright_now = daylight >= curve.bright_lux
    change = None
    for i in range(1, LOOK_AHEAD_HOURS * 6 + 1):
        t = now + timedelta(minutes=10 * i)
        if (at(t) >= curve.bright_lux) != bright_now:
            change = t
            break
    return {
        "hours": [{"at": t.strftime("%H:%M"), "lux": round(at(t))} for t in (now + timedelta(hours=h) for h in range(1, 7))],
        "needs_light_from": change.strftime("%H:%M") if change and bright_now else None,
        "bright_from": change.strftime("%H:%M") if change and not bright_now else None,
        "sky": "as now" if sky_known else "typical",
    }


def suggest_points(brightest: float | None, days: int, curve: CurveSettings) -> dict[str, float] | None:
    """A sensor that never gets near "bright enough" would keep the lights on all day. Offer points that fit it."""
    if brightest is None or days < MIN_SEEN_DAYS or brightest >= curve.bright_lux or brightest < 2:
        return None
    bright = max(1.0, brightest * 0.7)
    return {"bright_lux": round(bright, 1), "dark_lux": round(max(0.1, bright * curve.dark_lux / curve.bright_lux), 1)}


class Readings:
    """One room's readings right now. Reads only; `rt` is the engine runtime."""

    def __init__(self, rt: Any, room: str) -> None:
        self.rt, self.room, self.cfg = rt, room, rt.rooms[room]

    def _state(self, entity: str | None) -> dict[str, Any]:
        return self.rt.bridge.states.get(entity or "") or {}

    def entity(self, entity: str) -> dict[str, Any]:
        st = self._state(entity)
        raw = st.get("state")
        return {"entity": entity, "name": (st.get("attributes") or {}).get("friendly_name") or entity,
                "state": raw, "ok": raw not in (None, "unavailable", "unknown"), "since": st.get("last_changed")}

    # ---------------------------------------------------------------- light
    def _now(self, inputs: RoomInputs | None = None) -> dict[str, Any]:
        """The present moment: cheap enough for every page load."""
        inp = inputs or self.rt.current_inputs(self.room)
        house = self.rt.house_model()
        if not self.rt.live or not house:
            return {"ok": False, "lux": None, "word": None, "daylight": None, "darkness": None, "from": None}
        curve = house.room_curve(self.room)
        daylight, _ = room_daylight(house, self.cfg, inp)
        darkness, note = standard_darkness(house, self.cfg, inp)
        ok = inp.lux_source == "sensor"
        return {"ok": ok, "lux": round(inp.ambient_lux, 1) if ok else None,
                "daylight": None if daylight is None else round(daylight, 1), "darkness": round(darkness, 2),
                "word": light_word(darkness, daylight, curve), "from": "sensor" if ok else "sun", "note": note}

    def glance(self) -> dict[str, Any]:
        n = self._now()
        return {k: n[k] for k in ("ok", "lux", "word", "from")}

    def _last_day(self, live: float | None) -> dict[str, Any]:
        """Highest and lowest in the last 24 h. Your own "24h max" sensor wins while it is reporting."""
        since = datetime.now(timezone.utc) - timedelta(hours=24)
        rows = self.rt.echo.load_history([self.cfg.lux_sensor], since_iso=since.isoformat())[self.cfg.lux_sensor]
        vals = [v for _, s, _ in rows if (v := number({"state": s})) is not None] + ([live] if live is not None else [])
        own = number(self._state(self.cfg.lux_peak_sensor)) if self.cfg.lux_peak_sensor else None
        high = max(vals) if vals else None
        first = min((r[0] for r in rows), default=None)
        hours = 24.0 if first and first <= since.isoformat() else (
            (datetime.now(timezone.utc) - datetime.fromisoformat(first)).total_seconds() / 3600 if first else 0.0)
        if own is not None:
            high, hours = max(own, live or 0.0), 24.0
        return {"high": high, "low": min(vals) if vals else None, "hours": round(hours, 1),
                "high_from": "your sensor" if own is not None else "history"}

    def learned(self, fresh: bool = False) -> dict[str, Any]:
        """From the 5-minute history: how daylight follows the sun here, and the brightest daylight seen lately.
        Refitted only when the history changes."""
        return self.rt.light_learned.get(self.room, self.rt.echo.slots_stamp(self.room),
                                         (self.cfg.lux_sensor, list(self.cfg.bulbs)), self._fit, fresh)

    def _fit(self) -> dict[str, Any]:
        slots = self.rt.echo.load_slots(self.room)
        fit = learn(slots, list(self.cfg.bulbs))["daylight"] if slots else {}
        # Lamps off and the sun up, so it really is daylight
        day = [s for s in slots[-SEEN_DAYS * 288:] if s.get("lux_in") is not None and (s.get("sun_elev") or 0) >= DAY_SUN
               and not s.get("light_max")]
        return {"model": {"A": fit["A"], "B": fit["B"]} if fit.get("ok") else None,
                "brightest": max((s["lux_in"] for s in day), default=None), "days": len({s["slot"][:10] for s in day})}

    def light(self) -> dict[str, Any]:
        inp = self.rt.current_inputs(self.room)
        house = self.rt.house_model()
        out: dict[str, Any] = {**self._now(inp), "sensor": self.entity(self.cfg.lux_sensor) if self.cfg.lux_sensor else None,
                               "peak_sensor": self.entity(self.cfg.lux_peak_sensor) if self.cfg.lux_peak_sensor else None,
                               "last_day": None, "outlook": None, "suggest": None, "seen": None, "points": None}
        if not house:
            return out
        curve, rm = house.room_curve(self.room), house.rooms[self.room]
        out["points"] = {"dark_lux": curve.dark_lux, "bright_lux": curve.bright_lux,
                         "own": rm.dark_lux is not None or rm.bright_lux is not None}
        if not self.cfg.lux_sensor:
            return out
        out["last_day"] = self._last_day(out["lux"])
        learned = self.learned()
        out["seen"] = {"brightest": learned["brightest"], "days": learned["days"]}
        out["suggest"] = suggest_points(learned["brightest"], learned["days"], curve)
        model = rm.daylight.model_dump() if rm.daylight else learned["model"]
        if out["daylight"] is not None and inp.sun_elev is not None:
            out["outlook"] = outlook(out["daylight"], inp.sun_elev, model, curve, self.rt.sun_at,
                                     datetime.now(self.rt.datalab.tz()))
        return out

    # ---------------------------------------------------------------- everything
    def everything(self) -> dict[str, Any]:
        inp = self.rt.current_inputs(self.room)
        snap = self.rt.presence_snap.get(self.room)
        zones = self.cfg.presence.zones
        return {
            "connected": self.rt.live,
            "light": self.light(),
            "people": {
                "occupied": inp.occupied if self.rt.live else None,
                "held": bool(snap and snap.room_held),  # nobody seen now, but the clear delay is still running
                "sensors": [self.entity(e) for e in self.cfg.presence.sensors],
                "others": [self.entity(e) for e in self.cfg.presence.keep] + [{**self.entity(e), "door": True} for e in self.cfg.presence.doors],
                "zones": {z: {"occupied": inp.zones.get(z, False) if self.rt.live else None,
                              "sensors": [self.entity(e) for e in zc.presence]} for z, zc in zones.items()},
            },
            "media": {"state": inp.media_state if self.rt.live else None,
                      "devices": [self.entity(e) for e in self.cfg.media_sensors]},
            "sun": {"height": inp.sun_elev},
            "warnings": inp.warnings,
        }
