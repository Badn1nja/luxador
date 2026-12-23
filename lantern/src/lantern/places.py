"""Turning a place on or off.

A place is an area, or a spot inside one. By itself it follows its sensors, until someone says otherwise:

    on      every light on, as bright as this time of day allows, whoever is or isn't seen there
    off     every light off, even with someone in
    alone   Lantern leaves the lights as they are, whatever happens

What was said is kept under the place's name: "living_room", or "living_room/desk" for a spot in it. A light goes by the
nearest place something was said about: its spot first, then its area. The newest word still counts, so saying something
about the area takes back what was said about its spots, except for spots that are to be left alone.

A spot can also be told to follow its sensors while the rest of its area is switched. That's the only time "auto" is kept;
it goes when the area's word does.
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel

from . import ha_bridge

logger = logging.getLogger("lantern.places")

Mode = Literal["auto", "on", "off", "alone"]
Until = Literal["empty", "changed"]  # until the room empties, or until someone changes it
ON_HOURS = 6      # "on, until the room empties" ends by itself if nobody is ever seen to leave
LOOK_SECONDS = 60  # between looks for a control that seems to be gone
AT_ONCE_SECONDS = 2  # controls that change this close together were set by one scene or automation, not one after the other


class Said(BaseModel):
    mode: Mode
    until: Until
    at: datetime
    seen: bool = False  # someone has been in since

    def why(self, spot: str = "") -> str:
        """How it reads next to a light."""
        if self.mode == "alone":
            return f"{say_spot(spot) or 'this room'} is left alone"
        return f"{say_spot(spot) or 'the whole room'} is switched {self.mode}, until " + (
            "someone changes it" if self.until == "changed" else "the room empties" if spot else "it empties")


def say_spot(spot: str) -> str:
    return spot.replace("_", " ")


def split(place: str) -> tuple[str, str]:
    area, _, spot = place.partition("/")
    return area, spot


class Places:
    def __init__(self, store: Any) -> None:
        self.store = store
        m = store.load_model("_house", "said")
        self.said: dict[str, Said] = {k: Said.model_validate(v) for k, v in json.loads(m[1]).items()} if m else {}

    def _save(self) -> None:
        self.store.save_model("_house", "said", json.dumps({k: v.model_dump(mode="json") for k, v in self.said.items()}))

    def mode(self, place: str) -> Mode:
        """What goes for this place: what was said about it, or else about its area."""
        for k in (place, split(place)[0]):
            if k in self.said:
                return self.said[k].mode
        return "auto"

    def within(self, place: str) -> list[str]:
        """What something was said about: this place, and the spots in it."""
        return [k for k in self.said if k == place or k.startswith(place + "/")]

    def switched(self, area: str) -> bool:
        """Is there anything here to put back on automatic?"""
        return any(k == area or self.said[k].mode != "alone" for k in self.within(area))

    def for_lights(self, area: str) -> dict[str, tuple[str, str]]:
        """What the engine needs: spot (or "" for the area itself) -> (mode, why)."""
        return {(spot := split(k)[1]): (self.said[k].mode, self.said[k].why(spot)) for k in self.within(area)}

    def only_longer(self, place: str, mode: Mode, until: Until | None) -> bool:
        """"Keep it that way" changes how long, not what."""
        return until == "changed" and place in self.said and self.said[place].mode == mode

    def say(self, place: str, mode: Mode, until: Until | None, occupied: bool, now: datetime | None = None) -> Said | None:
        """Without `until`: until the room empties. Off for a room that's empty already can only mean: until I say so."""
        now, (area, spot) = now or datetime.now(timezone.utc), split(place)
        if not spot and not self.only_longer(place, mode, until):
            for k in self.within(area):
                if k != area and self.said[k].mode != "alone":
                    del self.said[k]
        if until is None:
            until = "changed" if mode == "off" and not occupied else "empty"
        if mode == "auto" or (mode == "off" and until == "empty" and not occupied):
            self.said.pop(place, None)
            if spot and self.mode(area) != "auto":
                self.said[place] = Said(mode="auto", until="changed", at=now, seen=occupied)
        else:
            was = self.said.get(place)
            at = was.at if was and was.mode == mode else now
            self.said[place] = Said(mode=mode, until="changed" if mode == "alone" else until, at=at, seen=occupied)
        self._save()
        return self.said.get(place)

    def step(self, area: str, occupied: bool, now: datetime | None = None) -> list[tuple[str, str]]:
        """Let go of what was only for this visit. Returns the spots ("" for the area itself) it let go of, and why."""
        now, before, ended = now or datetime.now(timezone.utc), len(self.said), []
        for k in self.within(area):
            s, why = self.said[k], None
            if s.until != "empty":
                continue
            if s.seen and not occupied:
                why = "the room emptied"
            elif s.mode == "on" and now - s.at > timedelta(hours=ON_HOURS):
                why = f"it was on for {ON_HOURS} hours"
            elif occupied and not s.seen:
                s.seen = True
                self._save()
            if why:
                del self.said[k]
                ended.append((split(k)[1], why))
        if area not in self.said:  # nothing left for a spot to be the exception to
            for k in [k for k in self.within(area) if self.said[k].mode == "auto"]:
                del self.said[k]
        if len(self.said) != before:
            self._save()
        return ended

    def forget(self, place: str) -> None:
        for k in self.within(place):
            del self.said[k]
        self._save()


class Controls:
    """The same switch in Home Assistant, for areas and spots that asked for one: a dropdown helper, so it works in dashboards,
    automations and by voice. Whichever side changed since they last agreed wins."""

    NAMES: dict[Mode, str] = {"auto": "Automatic", "on": "On", "off": "Off", "alone": "Leave alone"}

    def __init__(self, rt: Any) -> None:
        self.rt = rt
        m = rt.echo.load_model("_house", "ha_controls")
        self.made: dict[str, dict[str, str]] = json.loads(m[1]) if m else {}  # place -> id, entity, agreed
        self._again: dict[str, float] = {}
        self._hold: dict[str, datetime] = {}  # area -> don't set its spots' controls before then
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

    async def add(self, place: str, area_name: str) -> None:
        if place in self.made:
            return
        made = await self.rt.bridge.ws_command({"type": "input_select/create", "name": f"Lantern {area_name} {say_spot(split(place)[1])}".strip(),
                                                "icon": "mdi:lightbulb-auto", "options": list(self.NAMES.values())})
        entity = await self._entity(made["id"])
        self.made[place] = {"id": made["id"], "entity": entity, "agreed": "auto"}
        self._save()
        try:  # put it in the area too, so Home Assistant shows it with the room's other things
            areas = await self.rt.bridge.ws_command({"type": "config/area_registry/list"}) or []
            here = next((a["area_id"] for a in areas if area_name.casefold() == str(a.get("name", "")).casefold()), None)
            if here:
                await self.rt.bridge.ws_command({"type": "config/entity_registry/update", "entity_id": entity, "area_id": here})
        except Exception as exc:  # it works just as well without
            logger.info("Could not put %s in its area: %s", entity, exc)

    async def remove(self, place: str) -> None:
        c = self.made.get(place)
        if c:
            await self.rt.bridge.ws_command({"type": "input_select/delete", "input_select_id": c["id"]})
            self.made.pop(place, None)
            self._save()

    async def remove_all(self, place: str) -> None:
        """This place's, and those of the spots in it."""
        for k in [k for k in self.made if k == place or k.startswith(place + "/")]:
            await self.remove(k)

    async def step(self) -> None:
        now = datetime.now(timezone.utc)
        for area, c in sorted(self.made.items()):  # an area before its spots: a scene may set the room and an exception to it
            wait = time.monotonic() < self._again.get(area, 0.0)  # only our own next try waits: never what someone picked
            if not self.rt.has_place(area):
                if not wait and self.rt.place_is_gone(area):  # taken out of Lantern while Home Assistant was away
                    self._again[area] = time.monotonic() + LOOK_SECONDS
                    self.rt._start(self.remove(area), f"control {area}")
                continue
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
                    for k in self._set_with(area, st):
                        self.made[k]["agreed"] = ""  # the exception to what's said here: hear it again, after this
                    self._hold[area] = now + timedelta(seconds=AT_ONCE_SECONDS)  # or it's still on its way to us
                    self.rt.say(area, there, by=f"ha_user:{who}" if who else "An automation in Home Assistant")
                c["agreed"], here = there, self.rt.places.mode(area)
                self._save()
            if here != c["agreed"] and not wait and now >= self._hold.get(split(area)[0], now):
                if await self.rt.bridge.call("input_select", "select_option", {"entity_id": c["entity"], "option": self.NAMES[here]}):
                    c["agreed"], self._old_news[area] = here, st.get("last_updated")
                    self._save()
                else:
                    self._again[area] = time.monotonic() + ha_bridge.RETRY_SECONDS

    def _set_with(self, area: str, st: dict[str, Any]) -> list[str]:
        """The spots in this area whose controls someone changed at the same moment, whichever we heard about first."""
        out = []
        for k, c in self.made.items():
            spot = self.rt.bridge.states.get(c["entity"]) or {}
            if k.startswith(area + "/") and (spot.get("context") or {}).get("user_id") in (None, (st.get("context") or {}).get("user_id")):
                with suppress(KeyError, TypeError, ValueError):
                    apart = datetime.fromisoformat(st["last_changed"]) - datetime.fromisoformat(spot["last_changed"])
                    if abs(apart.total_seconds()) <= AT_ONCE_SECONDS:
                        out.append(k)
        return out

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


class InUse:
    """Whether a room is in use, shown in Home Assistant for the rooms that asked for it: an on/off helper that goes along
    with Lantern's own idea of it, delays and doors and all. It only shows: turning it on or off by hand is put right."""

    def __init__(self, rt: Any) -> None:
        self.rt = rt
        m = rt.echo.load_model("_house", "ha_in_use")
        self.made: dict[str, dict[str, str]] = json.loads(m[1]) if m else {}  # room -> id, entity
        self._again: dict[str, float] = {}  # a command that failed: when to try it once more
        self._look: dict[str, float] = {}   # one we can't see: when to look for it again. Once we do see it, there's no wait

    def _save(self) -> None:
        self.rt.echo.save_model("_house", "ha_in_use", json.dumps(self.made))

    async def _entity(self, helper_id: str) -> str | None:
        for e in await self.rt.bridge.ws_command({"type": "config/entity_registry/list"}) or []:
            if e.get("platform") == "input_boolean" and e.get("unique_id") == helper_id:
                return e["entity_id"]
        return None

    async def add(self, room: str, name: str) -> None:
        if room in self.made:
            return
        made = await self.rt.bridge.ws_command({"type": "input_boolean/create", "name": f"Lantern {name} in use", "icon": "mdi:account-check"})
        self.made[room] = {"id": made["id"], "entity": await self._entity(made["id"]) or f"input_boolean.{made['id']}"}
        self._save()

    async def remove(self, room: str) -> None:
        if c := self.made.get(room):
            await self.rt.bridge.ws_command({"type": "input_boolean/delete", "input_boolean_id": c["id"]})
            self.made.pop(room, None)
            self._save()

    async def step(self) -> None:
        for room, c in list(self.made.items()):
            snap, st, now = self.rt.presence_snap.get(room), self.rt.bridge.states.get(c["entity"]) or {}, time.monotonic()
            if room not in self.rt.rooms:
                if now >= self._look.get(room, 0.0) and self.rt.place_is_gone(room):
                    self._look[room] = now + LOOK_SECONDS
                    self.rt._start(self.remove(room), f"in use {room}")
            elif st.get("state") not in ("on", "off"):
                if now >= self._look.get(room, 0.0):
                    self._look[room] = now + LOOK_SECONDS
                    self.rt._start(self._look_for(room, c), f"in use {room}")
            elif now >= self._again.get(room, 0.0) and snap and (want := "on" if snap.occupied else "off") != st["state"]:
                if not await self.rt.bridge.call("input_boolean", f"turn_{want}", {"entity_id": c["entity"]}):
                    self._again[room] = time.monotonic() + ha_bridge.RETRY_SECONDS

    async def _look_for(self, room: str, c: dict[str, str]) -> None:
        """Renamed, removed, or Home Assistant is still starting?"""
        with suppress(Exception):
            there = {h["id"] for h in await self.rt.bridge.ws_command({"type": "input_boolean/list"}) or []}
            if c["id"] not in there:
                self.made.pop(room, None)
            elif found := await self._entity(c["id"]):
                c["entity"] = found
            self._save()
