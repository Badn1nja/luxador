"""Lantern as the remote control: setting a light yourself, from Lantern's own page.

A light goes to exactly the level and warmth you give it, day or night, someone in or not, and stays there until the room
empties (or for six hours, if nobody was ever seen). It's a person's choice, so the history learns from it like any other.
Changes made in Home Assistant or at a switch are different: those wear off (elastic.py), since nobody told Lantern.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from .ha_bridge import _extract_bri_pct
from .models import PunchState
from .places import ON_HOURS

WARM, COOL = 2000, 6500  # what a light can do if Home Assistant doesn't say


class Remote:
    def __init__(self, rt: Any) -> None:
        self.rt = rt
        m = rt.echo.load_model("_house", "set_by_you")
        self._kept: dict[str, dict[str, Any]] = json.loads(m[1]) if m else {}
        for room, lights in self._kept.items():
            if room in rt.rooms:
                rt.punches[room] = {k: PunchState.model_validate(v) for k, v in lights.items() if k in rt.rooms[room].bulbs}

    def save(self) -> None:
        """Survives a restart. Called at every look, since a room can let go of these in several ways."""
        now = {room: kept for room, ps in self.rt.punches.items() if (
            kept := {k: p.model_dump(mode="json") for k, p in ps.items() if p.actor == "you"})}
        if now != self._kept:
            self._kept = now
            self.rt.echo.save_model("_house", "set_by_you", json.dumps(now))

    def step(self, room: str, occupied: bool, now: datetime) -> None:
        """What someone set, or switched off, was for this visit."""
        mine = self.rt.punches.get(room, {})
        for light, p in list(mine.items()):
            if occupied:
                p.seen = True
            elif self.rt.word(room, light) == "on":
                continue
            elif p.off or (p.level is not None and (p.seen or now - p.pushed_at > timedelta(hours=ON_HOURS))):
                del mine[light]
        self.save()

    def set(self, room: str, lights: list[str], level: float | None, kelvin: int | None) -> None:
        """Without a level or a warmth: back to automatic."""
        rt, now = self.rt, datetime.now()
        roles, states = rt.evaluate_room(room, now=now)["evaluation"]["roles"], rt.bridge.states
        occupied = rt.current_inputs(room).occupied
        mine = rt.punches.setdefault(room, {})
        for light in lights:
            ents, was = rt.rooms[room].bulbs[light], mine.get(light)
            seen = [_extract_bri_pct(states.get(e)) for e in ents] if rt.live else [roles[light]["brightness_pct"]]
            if level is None and kelvin is None:
                if mine.pop(light, None):
                    rt.echo.log_causal_event(room, light, max(seen), max(seen), "you", "Automatic again")
            else:
                to = round(level) if level is not None else round(was.level) if was and was.level else roles[light]["brightness_pct"] or max(seen)
                mine[light] = PunchState(role=light, delta_pct=0.0, pushed_at=now, actor="you", off=to <= 0, seen=occupied,
                                         level=to if to > 0 else None, kelvin=kelvin or (was.kelvin if was else None))
                rt.echo.log_causal_event(room, light, max(seen), to, "you", "set in Lantern" + (", until the room empties" if occupied else ""))
                rt.last_applied_bri[(room, light)] = to  # said once here, not again as Lantern's doing
                if rt.live and not rt.bridge.dry_run and level is not None:
                    for e, before in zip(ents, seen):
                        if before != to:
                            rt._record_correction(room, light, e, "user", "you", before, to)
            rt.bridge.forget(ents)
        rt.ask_now(room)
        self.save()

    def rows(self, room: str) -> list[dict[str, Any]]:
        """Every light in the room: where it is, where Lantern would have it, and what can be set."""
        rt = self.rt
        out = []
        for light, r in rt.evaluate_room(room)["evaluation"]["roles"].items():
            p, ents = rt.punches.get(room, {}).get(light), r["entities"]
            there = [s for e in ents if (s := rt.bridge.states.get(e)) and s.get("state") not in ("unavailable", "unknown")] if rt.live else []
            attrs = [s.get("attributes") or {} for s in there]
            modes = {m for a in attrs for m in a.get("supported_color_modes") or []}
            ranges = [(a.get("min_color_temp_kelvin") or WARM, a.get("max_color_temp_kelvin") or COOL)
                      for a in attrs if "color_temp" in (a.get("supported_color_modes") or [])]
            shown = [k for a in attrs if (k := a.get("color_temp_kelvin"))]
            by_you = bool(p and p.actor == "you")
            out.append({
                "light": light, "zone": r["zone"], "bulbs": len(ents), "missing": len(ents) - len(there) if rt.live else 0,
                "level": max((_extract_bri_pct(s) for s in there), default=None),
                "kelvin": max(shown, default=None),
                "wants": None if r["hands_off"] else r["brightness_pct"], "wants_kelvin": r["color"]["kelvin"] if r["color"]["mode"] == "kelvin" else None,
                "hands_off": r["breakdown"]["rule_matched"] if r["hands_off"] else None,
                "by": "you" if by_you else "someone" if p and (p.off or r["breakdown"]["active_punch_pct"]) else None,
                "dims": not modes or modes != {"onoff"},
                "warmth": [max(a for a, _ in ranges), min(b for _, b in ranges)] if ranges else None,
                "trace": r["breakdown"]["trace"],
            })
        return out
