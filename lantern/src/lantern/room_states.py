"""One list of states per room for the pages: what the history shows (found.py) with what you've said about it
(intentions.py). Editing one saves it first, so nothing has to be set up before it can be used."""

from __future__ import annotations

import math
from datetime import date
from typing import Any

from pydantic import BaseModel

from .intentions import NORMAL, Intention, IntentionError
from .found import DIFFERENT, pick
from .states import keys_match

# When a state has proved itself enough to be offered: this many days, this share of them right, and still happening
PROVEN_DAYS, PROVEN, LATELY = 6, 0.8, 14


class StateRef(BaseModel):
    """Which state: by id once it's saved, else by where it sits (numbers change when the history is redone)."""
    id: str | None = None
    key: list[float] | None = None


class StateEdit(StateRef):
    name: str | None = None
    use: bool | None = None                      # let it set the lights whenever the room looks like this
    hide: bool | None = None
    kelvin_offset: int | None = None
    lights: dict[str, float | None] | None = None  # light -> your share of normal; None = back to what was learned
    triggers: list[dict[str, Any]] | None = None
    same_as: StateRef | None = None              # it's really part of that one
    decline: bool = False                        # no thanks, don't offer to run it again
    unpin: str | None = None                     # drop a fixed level set in an older version


class RoomStates:
    def __init__(self, rt: Any) -> None:
        self.rt = rt

    # ---- finding one
    def _seen(self, room: str, ref: StateRef) -> dict[str, Any] | None:
        states = self.rt.found.room(room)["states"]
        if ref.id:
            return next((s for s in states if s["id"] == ref.id), None)
        return pick(states, ref.key) if ref.key else None

    def saved(self, room: str, ref: StateRef, name: str | None = None) -> Intention:
        """The saved state meant, saving it now if it was only seen so far."""
        e = self.rt.intentions
        if ref.id:
            i = e.get(ref.id)
            if i:
                return i
            raise KeyError(ref.id)
        s = self._seen(room, ref)
        if not s:
            raise LookupError("Your history was just updated, so that one has changed. Try again.")
        return e.get(s["id"]) if s["id"] else e.adopt(room, s, name=name)

    # ---- the list
    def page(self, room: str) -> dict[str, Any]:
        rt = self.rt
        found, bulbs = rt.found.room(room), list(rt.rooms[room].bulbs)
        house = rt.house_model()
        lights = house.rooms[room].lights if house and room in house.rooms else {}
        dims = {r: r not in lights or lights[r].curve not in ("fixed", "switch") for r in bulbs}
        mine = {i.id: i for i in rt.intentions.here(room)}
        now = rt.found.now(room) if rt.rooms and self._occupied(room) else None
        rows = [self._row(room, s, mine.pop(s["id"], None) if s["id"] else None, dims, s is now) for s in found["states"]]
        rows += [self._row(room, None, i, dims, False) for i in mine.values()]
        return {
            "days": found["days"], "states": [r for r in rows if not r["hidden"]], "hidden": [r for r in rows if r["hidden"]],
            "other": found["other"], "active": rt.intentions.active(room),
            "brightness_unsure": any(s.get("brightness_unsure") for s in found["states"]),
        }

    def _occupied(self, room: str) -> bool:
        return bool(self.rt.current_inputs(room).occupied)

    @staticmethod
    def _row(room: str, s: dict[str, Any] | None, i: Intention | None, dims: dict[str, bool], now: bool) -> dict[str, Any]:
        seen = {x["light"]: x for x in (s or {}).get("lights", [])}
        kept = i.learned.get(room, {}) if i else {}
        lights = []
        for r, dim in dims.items():
            x = seen.get(r)
            learned = kept.get(r) if x is None or i else (0.0 if x["use"] == "off" else x["level"] if x["use"] == "on" else None)
            yours = None if not i else 0.0 if r in i.off.get(room, []) else i.levels.get(room, {}).get(r)
            lights.append({"light": r, "dims": dim, "learned": learned, "yours": yours, "use": x["use"] if x else None,
                           "usual": bool(x and x.get("usual"))})
        return {
            "id": i.id if i else None, "key": s["key"] if s else None, "keys": s["keys"] if s else [],
            "right": s["right"] if s else 0, "tried": s["tried"] if s else 0, "last": s["dates"][-1] if s else None, "name": i.name if i else s["name"],
            "named": bool(i) and (not s or i.name != s["auto_name"]), "when": s["when"] if s else None, "time": s["time"] if s else None,
            "days": s["days"] if s else 0, "minutes_a_day": s["minutes_a_day"] if s else 0,
            "hours": s["hours"] if s else [0.0] * 24, "stands_out": s["stands_out"] if s else True,
            "hidden": bool(s and s["hidden"]), "now": now, "use": bool(i and i.auto),
            "kelvin_offset": i.kelvin_offset if i else 0, "scale": i.scale if i else 1.0,
            "triggers": [t.model_dump() for t in i.triggers] if i else [], "lights": lights,
            "pins": s["pins"] if s else {}, "everywhere": bool(i) and not s and not kept and not i.levels and not i.off,
        }

    # ---- one that has proved itself
    def offer(self, room: str, page: dict[str, Any]) -> dict[str, Any] | None:
        """A state whose lights could have been set by Lantern all along: it was right nearly every time, and it isn't
        just what the curve does anyway. Only ever a question, asked once."""
        no = self.rt.datalab._get(room, "found_declined")
        last = max((s["last"] for s in page["states"] if s["last"]), default=None)
        for s in page["states"]:
            if not s["key"] or s["use"] or s["tried"] < PROVEN_DAYS or s["right"] < PROVEN * s["tried"]:
                continue
            if (date.fromisoformat(last) - date.fromisoformat(s["last"])).days > LATELY or any(keys_match(k, s["keys"]) for k in no):
                continue
            does = {x["light"]: v for x in s["lights"] if (v := x["learned"] if x["yours"] is None else x["yours"]) is not None
                    and (v == 0 or abs(math.log(v)) >= DIFFERENT)}
            if does:
                return {k: s[k] for k in ("id", "key", "name", "when", "right", "tried")} | {"lights": does}
        return None

    # ---- right now, for Home
    def now(self, room: str) -> dict[str, Any]:
        e, page = self.rt.intentions, self.page(room)
        like = next((s for s in page["states"] if s["now"]), None)
        short = lambda s: {k: s[k] for k in ("id", "key", "name", "time")}  # noqa: E731
        return {
            "active": e.active(room), "looks_like": {**short(like), "use": like["use"], "when": like["when"]} if like else None,
            "options": [short(s) for s in page["states"]], "question": e.question(room), "suggestions": e.suggestions(room),
            "days": page["days"], "offer": self.offer(room, page),
        }

    def choose(self, room: str, ref: StateRef) -> None:
        """Hold one until the room empties; `normal` holds plain curve; nothing at all lets go again."""
        e = self.rt.intentions
        iid = ref.id if ref.id in (None, NORMAL) and not ref.key else self.saved(room, ref).id
        e.choose(room, iid)
        self.rt.after_choice(room, "let go" if iid is None else "just the curve" if iid == NORMAL else e.get(iid).name)

    # ---- changing one
    def edit(self, room: str, body: StateEdit) -> None:
        rt, e = self.rt, self.rt.intentions
        seen = self._seen(room, body)
        if body.hide is not None:
            if not seen:
                raise LookupError("Your history was just updated, so that one has changed. Try again.")
            if seen["id"] and body.hide:
                e.remove(seen["id"])
            rt.found.hide(room, seen, body.hide)
            return
        if body.decline:
            if seen:
                rt.datalab._put(room, "found_declined", rt.datalab._get(room, "found_declined") + [seen["keys"]])
            return
        if body.unpin:
            for sid in (seen or {}).get("patterns", []):
                rt.datalab.link_state(room, sid, body.unpin, "learned", locked=False)
            return
        if body.same_as:
            if not seen:
                raise LookupError("There's nothing in your history for that one yet.")
            target = self.saved(room, body.same_as)
            if seen["id"] == target.id:
                raise IntentionError("That's the same one.")
            if seen["id"]:
                e.remove(seen["id"])
            e.adopt(room, seen, target.id)
            self.refresh(room)
            return
        name = (body.name or "").strip()
        if body.name is not None and not name:
            raise IntentionError("Give it a name first.")
        i = self.saved(room, body, name or None)
        if name and name.casefold() != i.name.casefold() and any(x.name.casefold() == name.casefold() for x in e.here(room)):
            raise IntentionError(f"There's already a state called {name!r} here.")
        fields = {"name": name or None, "auto": body.use, "kelvin_offset": body.kelvin_offset, "triggers": body.triggers}
        if any(v is not None for v in fields.values()):
            e.save(i.id, fields)
        for light, v in (body.lights or {}).items():
            if light not in rt.rooms[room].bulbs:
                raise IntentionError(f"There's no light called {light!r} here.")
            e.set_light(room, i.id, light, v)
        rt.step_intention(room)

    def remember(self, room: str, name: str) -> None:
        """The lights as they are at this moment become a state: each one's share of what the curve would give now."""
        rt, e = self.rt, self.rt.intentions
        if not name.strip():
            raise IntentionError("Give it a name first.")
        levels, off = {}, []
        for r, ents in rt.rooms[room].bulbs.items():
            known = [st for x in ents if (st := rt.bridge.states.get(x)) and st.get("state") in ("on", "off")]
            normal = rt.normal_level(room, r)
            if not known or not normal:
                continue
            pct = max(((st.get("attributes") or {}).get("brightness") or 255) / 2.55 if st["state"] == "on" else 0.0 for st in known)
            if pct:
                levels[r] = round(max(0.05, min(1.5, pct / normal)), 2)
            else:
                off.append(r)
        if not levels:
            raise IntentionError("Nothing to remember: it's either bright enough in here, nobody's in, or no light is on.")
        iid = e.new_id(room, name)
        e.save(iid, {"name": name.strip(), "levels": {room: levels}, "off": {room: off}})
        rt.step_intention(room)

    def refresh(self, room: str) -> None:
        """After every rebuild: saved states follow what the history now says. Anything that moved goes in the log."""
        for line in self.rt.intentions.refresh(room, self.rt.found.all(room)):
            self.rt.echo.log_causal_event(room, "(states)", 0, 0, "history", line)
