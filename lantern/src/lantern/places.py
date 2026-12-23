"""Turning a place on or off.

A place is an area now, and can be a spot inside one later. By itself it follows its sensors, until someone says otherwise:

    on      every light on, as bright as this time of day allows, whoever is or isn't seen there
    off     every light off, even with someone in
    alone   Lantern leaves the lights as they are, whatever happens

What was said is kept under the place's name: "living_room", or "living_room/desk" for a spot in it. A light goes by the
nearest place something was said about, its spot first and then its area. That's all a spot adds, so the engine is ready
for it; only areas can be switched so far.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel

from . import ha_bridge

logger = logging.getLogger("lantern.places")

Mode = Literal["auto", "on", "off", "alone"]
Until = Literal["empty", "changed"]  # until the room empties, or until someone changes it
ON_HOURS = 6      # "on, until the room empties" ends by itself if nobody is ever seen to leave
LOOK_SECONDS = 60  # between looks for a control that seems to be gone


class Said(BaseModel):
    mode: Mode
    until: Until
    at: datetime
    seen: bool = False  # someone has been in since

    def why(self) -> str:
        """How it reads next to a light."""
        if self.mode == "alone":
            return "this room is left alone"
        return f"the whole room is switched {self.mode}, until " + (
            "someone changes it" if self.until == "changed" else "it empties")


class Places:
    def __init__(self, store: Any) -> None:
        self.store = store
        m = store.load_model("_house", "said")
        self.said: dict[str, Said] = {k: Said.model_validate(v) for k, v in json.loads(m[1]).items()} if m else {}

    def _save(self) -> None:
        self.store.save_model("_house", "said", json.dumps({k: v.model_dump(mode="json") for k, v in self.said.items()}))

    def mode(self, place: str) -> Mode:
        return self.said[place].mode if place in self.said else "auto"

    def for_lights(self, area: str) -> dict[str, tuple[str, str]]:
        """What the engine needs: spot (or "" for the area itself) -> (mode, why)."""
        return {k[len(area) + 1:]: (s.mode, s.why()) for k, s in self.said.items() if k == area or k.startswith(area + "/")}

    def say(self, place: str, mode: Mode, until: Until | None, occupied: bool, now: datetime | None = None) -> Said | None:
        """Without `until`: until the room empties. Off for a room that's empty already can only mean: until I say so."""
        if until is None:
            until = "changed" if mode == "off" and not occupied else "empty"
        if mode == "auto" or (mode == "off" and until == "empty" and not occupied):
            self.said.pop(place, None)
        else:
            was = self.said.get(place)
            at = was.at if was and was.mode == mode else now or datetime.now(timezone.utc)
            self.said[place] = Said(mode=mode, until="changed" if mode == "alone" else until, at=at, seen=occupied)
        self._save()
        return self.said.get(place)

    def step(self, area: str, occupied: bool, now: datetime | None = None) -> str | None:
        """Let go of what was only for this visit. Returns why, if it did."""
        now, ended = now or datetime.now(timezone.utc), None
        for k, s in list(self.said.items()):
            if s.until != "empty" or not (k == area or k.startswith(area + "/")):
                continue
            if occupied and not s.seen:
                s.seen = True
                self._save()
            elif s.seen and not occupied:
                ended = "the room emptied"
            elif s.mode == "on" and now - s.at > timedelta(hours=ON_HOURS):
                ended = f"it was on for {ON_HOURS} hours"
            else:
                continue
            if ended:
                del self.said[k]
                self._save()
        return ended

    def forget(self, area: str) -> None:
        for k in [k for k in self.said if k == area or k.startswith(area + "/")]:
            del self.said[k]
        self._save()


class Controls:
    """The same switch in Home Assistant, for areas that asked for one: a dropdown helper, so it works in dashboards,
    automations and by voice. Whichever side changed since they last agreed wins."""

    NAMES: dict[Mode, str] = {"auto": "Automatic", "on": "On", "off": "Off", "alone": "Leave alone"}

    def __init__(self, rt: Any) -> None:
        self.rt = rt
        m = rt.echo.load_model("_house", "ha_controls")
        self.made: dict[str, dict[str, str]] = json.loads(m[1]) if m else {}  # place -> id, entity, agreed
        self._again: dict[str, float] = {}
        self._old_news: dict[str, str | None] = {}  # what it said before we set it, until we hear it say something else

    def _save(self) -> None:
        self.rt.echo.save_model("_house", "ha_controls", json.dumps(self.made))

    def entities(self) -> set[str]:
        return {c["entity"] for c in self.made.values()}

    async def _entity(self, helper_id: str) -> str:
        """What it's called now: Home Assistant picks the name, and people change it."""
        for e in await self.rt.bridge.ws_command({"type": "config/entity_registry/list"}) or []:
            if e.get("platform") == "input_select" and e.get("unique_id") == helper_id:
                return e["entity_id"]
        return f"input_select.{helper_id}"

    async def add(self, area: str, name: str) -> None:
        if area in self.made:
            return
        made = await self.rt.bridge.ws_command({"type": "input_select/create", "name": f"Lantern {name}",
                                                "icon": "mdi:lightbulb-auto", "options": list(self.NAMES.values())})
        entity = await self._entity(made["id"])
        self.made[area] = {"id": made["id"], "entity": entity, "agreed": "auto"}
        self._save()
        try:  # put it in the area too, so Home Assistant shows it with the room's other things
            areas = await self.rt.bridge.ws_command({"type": "config/area_registry/list"}) or []
            here = next((a["area_id"] for a in areas if name.casefold() == str(a.get("name", "")).casefold()), None)
            if here:
                await self.rt.bridge.ws_command({"type": "config/entity_registry/update", "entity_id": entity, "area_id": here})
        except Exception as exc:  # it works just as well without
            logger.info("Could not put %s in its area: %s", entity, exc)

    async def remove(self, area: str) -> None:
        c = self.made.get(area)
        if c:
            await self.rt.bridge.ws_command({"type": "input_select/delete", "input_select_id": c["id"]})
            del self.made[area]
            self._save()

    async def step(self) -> None:
        for area, c in list(self.made.items()):
            wait = time.monotonic() < self._again.get(area, 0.0)  # only our own next try waits: never what someone picked
            st = self.rt.bridge.states.get(c["entity"]) or {}
            there = next((m for m, n in self.NAMES.items() if n == st.get("state")), None)
            if there is None:
                if wait:
                    continue
                self._again[area] = time.monotonic() + LOOK_SECONDS
                self.rt._start(self._look_for(area, c), f"control {area}")  # beside the lights, not in front of them
                continue
            if self._old_news.get(area) == st.get("last_updated"):
                there = c["agreed"]
            here, who = self.rt.places.mode(area), (st.get("context") or {}).get("user_id")
            if there != c["agreed"]:
                if there != here and (who is None or who != self.rt.bridge.own_user_id):  # else it's our own word coming back
                    self.rt.say(area, there, by=f"ha_user:{who}" if who else "An automation in Home Assistant")
                c["agreed"], here = there, self.rt.places.mode(area)
                self._save()
            if here != c["agreed"] and not wait:
                if await self.rt.bridge.call("input_select", "select_option", {"entity_id": c["entity"], "option": self.NAMES[here]}):
                    c["agreed"], self._old_news[area] = here, st.get("last_updated")
                    self._save()
                else:
                    self._again[area] = time.monotonic() + ha_bridge.RETRY_SECONDS

    async def _look_for(self, area: str, c: dict[str, str]) -> None:
        """Renamed, removed, or Home Assistant is still starting?"""
        try:
            there = {h["id"] for h in await self.rt.bridge.ws_command({"type": "input_select/list"}) or []}
            if c["id"] in there:
                c["entity"] = await self._entity(c["id"])
            else:
                del self.made[area]  # someone removed it, and that's fine
            self._again.pop(area, None)
            self._save()
        except Exception as exc:
            logger.info("Could not look for %s: %s", c["entity"], exc)
