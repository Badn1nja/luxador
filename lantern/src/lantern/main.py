"""FastAPI application for Lantern (HTTP UI, 24h sandbox, hot-reload YAML, and telemetry)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any, Literal

import uvicorn
import yaml
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from .datalab import RANGES, DataLab
from .places import Controls, InUse, Mode, Places, Until, say_spot, split
from .resolver import standard_darkness
from .seasonal import sun_elevation, sun_share
from .standard import (
    SOFT_START_SECONDS,
    STANDARD_VERSION,
    HouseModel,
    LightSettings,
    brightest,
    build_house,
    curve_points,
    deep_merge,
    locked_hits,
    night_lid,
    paths_in,
    suggest_thresholds,
)
from .seasonal import LIMITS as SEASONAL_LIMITS
from .seasonal import SeasonalConfig, SeasonalModel, clean_overrides
from .datalab import series as d_series
from .ha_bridge import HABridge
from .kept import Kept
from .house import area_entities, classify, house_overview, lux_summary, media_kind, sensor_kind
from .charts import Charts, parse_day
from .echo import EchoStore
from .intentions import DAYS as WEEKDAYS
from .intentions import IntentionEngine, IntentionError
from .models import ColorOutput, PunchState, RoleEvaluation, RoomConfig, RoomInputs
from .forecast import Forecast
from .found import Found
from .groups import bulbs_of, doubles
from .rhythm import Shape
from .room_states import RoomStates, StateEdit, StateRef
from .readings import Readings, combine_media, number
from .remote import Remote
from .structure import Structure, StructureError, propose_room
from .presence import PresenceSnapshot, PresenceTracker, room_words
from .resolver import evaluate_overlay_condition, resolve_room

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")
logger = logging.getLogger("lantern.main")


def _adopt_old_env() -> None:
    """Renamed from Luxador: the old LUXADOR_* environment variables keep working (LANTERN_* wins)."""
    for k, v in list(os.environ.items()):
        if k.startswith("LUXADOR_"):
            os.environ.setdefault("LANTERN_" + k[len("LUXADOR_"):], v)


_adopt_old_env()

BASE_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = BASE_DIR / "web"

# Running as a Home Assistant app (add-on): Supervisor writes the Configuration-tab options here,
# mounts the app's own config folder at /config (addon_configs/<slug> on the host) and persistent
# storage at /data.
HA_OPTIONS_PATH = Path(os.environ.get("LANTERN_HA_OPTIONS", "/data/options.json"))
IS_HA_APP = HA_OPTIONS_PATH.exists()
CONFIG_DIR = Path(os.environ.get("LANTERN_CONFIG_DIR", "/config" if IS_HA_APP else str(BASE_DIR / "config")))
DEFAULT_CONFIG_DIR = BASE_DIR / "default_config"


def _ha_options() -> dict[str, Any]:
    if not IS_HA_APP:
        return {}
    try:
        return json.loads(HA_OPTIONS_PATH.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        logger.warning("Could not read %s: %s", HA_OPTIONS_PATH, exc)
        return {}


def _load_settings() -> dict[str, Any]:
    path = CONFIG_DIR / "settings.yaml"
    data = (yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}) or {}
    ha_opts = _ha_options()
    if ha_opts:
        # The HA Configuration tab wins over settings.yaml for the things it exposes
        for key in ("dry_run", "tick_seconds"):
            if key in ha_opts:
                data[key] = ha_opts[key]
    default_db = "/data/lantern.db" if IS_HA_APP else str(BASE_DIR / data.get("db_path", "data/lantern.db"))
    return {
        "ha_url": os.environ.get("LANTERN_HA_URL", data.get("ha_url", "")),
        "ha_token": os.environ.get("LANTERN_HA_TOKEN", data.get("ha_token", "")),
        "dry_run": os.environ.get("LANTERN_DRY_RUN", str(data.get("dry_run", True))).lower() == "true",
        "tick_seconds": int(os.environ.get("LANTERN_TICK_SECONDS", data.get("tick_seconds", 5))),
        "db_path": os.environ.get("LANTERN_DB_PATH", default_db),
        "host": data.get("host", "0.0.0.0"),
        "port": int(os.environ.get("LANTERN_PORT", data.get("port", 8099))),
        "presence_settle_seconds": float(data.get("presence_settle_seconds", 45)),
        "outdoor_lux_sensor": str(data.get("outdoor_lux_sensor") or ""),
        "sun_entity": str(data.get("sun_entity") or "sun.sun"),
        "time_zone": str(data.get("time_zone") or ""),
        "max_states": int(data.get("max_states", 28) or 28),
        "detail_days": int(data.get("detail_days", 90) or 90),
        "history_days": max(int(data.get("history_days", 730) or 730), int(data.get("detail_days", 90) or 90)),
        "latitude": data.get("latitude"),
        "longitude": data.get("longitude"),
        "seasonal": dict(data.get("seasonal") or {}),
        "curve": dict(data.get("curve") or {}),
    }


def plain_why(breakdown: dict[str, Any]) -> str:
    """One short line for the log: what decided a light's level, from the engine's own steps."""
    steps = {t["stage"]: t for t in breakdown.get("trace") or []}
    if "area" in steps:
        return ", ".join(steps[s]["note"] for s in ("area", "manual") if s in steps)
    if "darkness" not in steps:
        return breakdown["rule_matched"]
    dark = steps["darkness"]["out"] or 0
    bits = [f"someone's in and it's {dark:.0%} dark" if dark > 0 else "bright enough without it"]
    bits += [steps[s]["note"] for s in ("intention", "manual", "pins") if s in steps]
    if dark > 0 and "night" in steps.get("curve", {}).get("note", ""):
        bits.append(steps["curve"]["note"].split(", ", 1)[-1])
    return ", ".join(bits)


class EngineRuntime:
    """Holds live loaded configs, active punches, Luxie DB, and HA bridge."""

    def __init__(self) -> None:
        self.settings = _load_settings()
        self.echo = EchoStore(self.settings["db_path"])
        # The house structure lives in Echo. Old rooms/*.yaml + schemas.yaml are read once, then ignored.
        self._by_itself = False  # a change to a room's setup that nobody asked for
        self.structure = Structure(self.echo, log=self._log_structure)
        migrated = self.structure.migrate(CONFIG_DIR, DEFAULT_CONFIG_DIR if DEFAULT_CONFIG_DIR.exists() else BASE_DIR / "config")
        for item in migrated:
            logger.info("Migrated into the database: %s", item)
        self._fold_zone_overrides()
        self.intentions = IntentionEngine(self.echo)
        self.places = Places(self.echo)  # areas and spots someone switched on, off, or told Lantern to leave alone
        self._at_once: set[str] = set()  # areas someone is waiting for
        self.wake = asyncio.Event()  # look now, not at the next tick
        self._ticking = asyncio.Lock()
        m = self.echo.load_model("_house", "left_alone")
        self.left_alone: set[str] = set(json.loads(m[1]) if m else [])  # groups of lights that are here already
        self.schemas, self.rooms, self.structure_errors = self.structure.bundle(self.left_alone)
        self._jobs: set[asyncio.Task] = set()
        self.punches: dict[str, dict[str, PunchState]] = {}
        self.sim_overrides: dict[str, RoomInputs] = {}
        self.last_commands: dict[str, list[dict[str, Any]]] = {}
        self.last_applied_bri: dict[tuple[str, str], int] = {}
        self.mode_entered_at: dict[str, datetime] = {}
        self.mode_key: dict[str, tuple] = {}
        self.overlay_weights: dict[str, dict[str, float]] = {}
        self.overlay_weights_at: dict[str, datetime] = {}
        self.presence = PresenceTracker(settle_seconds=self.settings["presence_settle_seconds"])
        self.presence_snap: dict[str, PresenceSnapshot] = {}
        self.bridge = HABridge(
            ha_url=self.settings["ha_url"],
            ha_token=self.settings["ha_token"],
            dry_run=self.settings["dry_run"],
            on_external_light_change=self._handle_external_light_change,
            on_state_change=self._state_seen,
        )
        m = self.echo.load_model("_house", "dry_run")
        chosen = json.loads(m[1]) if m else {}
        if chosen.get("option") == self.settings["dry_run"]:  # chosen on the page, and not changed in Home Assistant since
            self.bridge.dry_run = chosen["on"]
        self.controls = Controls(self)
        self.in_use = InUse(self)
        self.settled: dict[tuple[str, str], tuple[int, ColorOutput]] = {}  # lights that are set once: how they came on
        self.visits: dict[str, dict[str, Any]] = {}  # room -> since when someone's in, and whether it was dark
        self.asleep: dict[str, bool] = {}
        self.remote = Remote(self)  # lights someone set on the page
        self.datalab = DataLab(self.echo, self.rooms, self.settings, self.bridge)
        self.last_active_at: dict[str, datetime] = {}
        self._live_state_cache: dict[str, dict[str, Any] | None] = {}
        self.darkness_ema: dict[str, tuple[float, datetime]] = {}
        self.found = Found(self)  # states seen in the history
        self.states = RoomStates(self)
        self.forecast = Forecast(self)  # what today is likely to look like
        self.shape = Shape(self)
        self.light_learned = Kept(self.datalab.redoing.__contains__)  # what Readings learned
        self.datalab.look_again, self.datalab.on_rebuilt = self._look_again, self.states.refresh
        self.on_dates: dict[tuple[str, str], str] = {}
        self.last_vacuum: datetime | None = None
        # Not connected to Home Assistant: inputs are "nothing known" (empty room, no lux), never made-up numbers.
        # Tests and development can still post inputs to /api/rooms/{room}/inputs.
        for rname, rcfg in self.rooms.items():
            self.sim_overrides[rname] = RoomInputs(occupied=False, ambient_lux=0.0, zones={z: False for z in rcfg.presence.zones})

    def _state_seen(self, entity: str, state: dict[str, Any]) -> None:
        if entity in self.controls.entities():
            self.wake.set()
        self.datalab.capture(entity, state)

    def has_place(self, place: str) -> bool:
        area, spot = split(place)
        return area in self.rooms and (not spot or spot in self.rooms[area].presence.zones)

    def place_is_gone(self, place: str) -> bool:
        """Really taken out, not just impossible to load right now."""
        area, spot = split(place)
        raw = self.structure.rooms_raw().get(area)
        return raw is None or bool(spot and spot not in ((raw.get("presence") or {}).get("zones") or {}))

    def word(self, area: str, light: str) -> str:
        """What goes for this light: what was said about its spot, or else about its area."""
        return self.places.mode(f"{area}/{self.rooms[area].spot_of(light)}")

    def spots(self, area: str) -> list[dict[str, Any]]:
        """The spots that can be switched: the ones with lights of their own."""
        rcfg, here = self.rooms[area], self.current_inputs(area)
        on = {e for e, s in self.bridge.states.items() if s.get("state") == "on"} if self.live else set()
        out = []
        for name, z in rcfg.presence.zones.items():
            mine, said = [ents for light, ents in rcfg.bulbs.items() if light in z.lights], self.places.said.get(f"{area}/{name}")
            if mine:
                out.append({"spot": name, "total": len(mine), "on_now": sum(any(e in on for e in ents) for ents in mine) if self.live else None,
                            "occupied": bool(here.zones.get(name)) if z.presence else None, "own": z.mode == "own",
                            "mode": self.places.mode(f"{area}/{name}"), "said": said.model_dump(mode="json") if said else None})
        return out

    def say(self, place: str, mode: str, until: str | None = None, by: str = "you") -> None:
        """Someone switches an area or a spot on, off, back to automatic, or tells Lantern to leave it alone."""
        area, spot = split(place)
        longer = self.places.only_longer(place, mode, until)
        if self.live or not self.bridge.configured:
            self.update_presence(area, datetime.now())  # someone may have walked in just now
        # out of touch: go by who was there last, and do it once we're back
        now = self.places.say(place, mode, until, area in self.presence_snap and self.presence_snap[area].occupied)
        if not longer:
            lights = {n: ents for n, ents in self.rooms[area].bulbs.items() if not spot or self.rooms[area].spot_of(n) == spot}
            for n in lights:
                self.punches.get(area, {}).pop(n, None)  # the newest word counts
            self.bridge.forget(e for ents in lights.values() for e in ents)
            self._at_once.add(area)
        what = f"{say_spot(spot)}: ".capitalize() if spot else ""
        said = {"on": "Switched on", "off": "Switched off", "alone": "Left alone from now on", "auto": "Automatic again"}[mode]
        self.echo.log_causal_event(area, "(spot)" if spot else "(area)", 0, 0, by, (what + said.lower() if spot else said)
            + ("" if mode == "auto" or not now or mode == "alone" else ", until someone changes it" if now.until == "changed" else ", until the room empties"))

    def ask_now(self, area: str) -> None:
        """Someone is waiting for this room: next time round, get there quickly."""
        self._at_once.add(area)

    def set_dry_run(self, on: bool) -> None:
        self.bridge.dry_run = on
        self.echo.save_model("_house", "dry_run", json.dumps({"on": on, "option": self.settings["dry_run"]}))
        self.bridge.forget(self.lights())  # nothing "sent" in dry run ever got there
        logger.info("Dry run is %s", "on: the lights are left untouched" if on else "off: Lantern sets the lights")

    def room_settings(self, room: str) -> RoomModel:
        house = self.house_model()
        return (house.rooms.get(room) if house else None) or RoomModel()

    def _handle_external_light_change(
        self, entity_id: str, old_bri: int, new_bri: int, kind: str, actor: str, ctx_id: str = "",
        level: bool = True, colour: dict[str, Any] | None = None,
    ) -> None:
        """Something other than Lantern changed one of our lights. `level`: they chose this level, it isn't just how the
        light came on. `colour`: the colour they chose.

        Always recorded as a foreign write (-> 'Contested lights'). Only a *person* (HA user, or a physical
        switch/remote, which HA can't tell apart from an integration) is learned from. An automation's change is
        another controller fighting us, unless the room is told to keep those too: some remotes work that way.
        In dry-run nothing we computed is on the bulbs, so nothing is kept either.
        """
        now = datetime.now()
        for rname, rcfg in self.rooms.items():
            for role, entities in rcfg.bulbs.items():
                if entity_id not in entities:
                    continue
                moved, rs = new_bri != old_bri, self.room_settings(rname)
                if moved:
                    self.echo.record_foreign_write(entity_id, kind, actor, old_bri, new_bri, room=rname, context_id=ctx_id)
                if moved and level and kind in ("user", "integration"):  # how a light comes back on isn't what anyone likes
                    self._record_correction(rname, role, entity_id, kind, actor, old_bri, new_bri)
                why = "Lantern leaves this light alone" if self.evaluate_room(rname, now=now)["evaluation"]["roles"][role]["hands_off"] \
                    else "noticed; in dry run Lantern only watches" if self.bridge.dry_run \
                    else "something else is driving this light too, so nothing is learned from it" \
                    if kind == "adaptive_lighting" or (kind == "automation" and not rs.automations_hold) else None
                if why:
                    if moved:
                        self.echo.log_causal_event(rname, role, old_bri, new_bri, actor, why, entity_id=entity_id, ts=now)
                    continue
                expected = self.last_applied_bri.get((rname, role), 0)
                level = level or (new_bri > 0 and rs.switched_on == "keep")
                if moved and (not level or abs(new_bri - expected) >= 3 or (new_bri > 0) != (expected > 0)):
                    self.by_hand(rname, role, new_bri, actor=actor, now=now, level=level, colour=colour)
                elif colour:
                    self.colour_by_hand(rname, role, colour, actor, now)
                p = self.punches.get(rname, {}).get(role)
                if new_bri <= 0 or level:
                    self.bridge.is_there(entity_id, new_bri, colour if p and p.coloured else None)
                else:  # it's on, however "off" was the last thing we said
                    self.bridge.forget([entity_id])
                self.ask_now(rname)  # someone is standing there
                self.wake.set()

    def _record_correction(self, room: str, role: str, entity_id: str, kind: str, actor: str, old: int, new: int) -> None:
        """Keep a person's change with the situation it was made in. Recording only: nothing here moves a light."""
        try:
            attrs = (self.bridge.states.get(entity_id) or {}).get("attributes") or {}
            cid = self.echo.record_correction(
                room, role, entity_id, kind, actor, old, new, kelvin=attrs.get("color_temp_kelvin"),
                lantern_pct=self.last_applied_bri.get((room, role)),
                context={**self.situation(room), "normal_pct": self.normal_level(room, role)})
            if cid is not None and kind == "user":  # only a known person is a clue to what someone is doing
                self.intentions.person_changed(room, cid)
        except Exception as exc:  # bookkeeping must never stop the lights
            logger.warning("could not record the change to %s: %s", entity_id, exc)

    def situation(self, room: str) -> dict[str, Any]:
        """What the room looks like right now: stored with every correction and every state."""
        inp = self.current_inputs(room)
        local = datetime.now(self.datalab.tz())
        state = self.live_state(room) or {}
        return {
            "local": local.strftime("%Y-%m-%dT%H:%M"), "weekday": local.weekday(),
            "lux": inp.ambient_lux if inp.lux_source == "sensor" else None, "sun_elev": inp.sun_elev,
            "darkness": inp.darkness, "occupied": inp.occupied, "zones": sorted(z for z, on in inp.zones.items() if on),
            "media": inp.media_state, "playing": inp.playing, "bedtime": inp.bedtime, "state_id": state.get("id"),
            "state_name": state.get("name"), "intent": state.get("intent"), "dry_run": self.bridge.dry_run,
            "intention": (self.intentions.active(room) or {}).get("id"),
        }

    def normal_level(self, room: str, role: str) -> int:
        """What the plain curve gives this light now: no intention, layers, pins or manual nudge."""
        ev = resolve_room(self.rooms[room], self.schemas, self.current_inputs(room), datetime.now(), overlay_weights={},
                          seasonal=self.seasonal_now(datetime.now()), house=self.house_model())
        return ev.roles[role].brightness_pct

    def step_intention(self, room: str) -> bool:
        try:
            inp = self.current_inputs(room)
            seen = self.found.now(room) if any(i.auto for i in self.intentions.here(room)) else None
            return self.intentions.step(room, inp.occupied, inp.media_state, inp.entity_states, self.situation(room),
                                        looks_like=(seen or {}).get("id"), playing=inp.playing)
        except Exception as exc:  # never let an intention stop the lights
            logger.warning("intention for %s failed: %s", room, exc)
            return False

    def after_choice(self, room: str, name: str) -> None:
        # The nudge that led here is what the intention now stands for: keeping both would count it twice
        self.punches.pop(room, None)
        self.echo.log_causal_event(room, "(states)", 0, 0, "you", f"State: {name}")
        self.step_intention(room)

    def normal_moved(self) -> None:
        """The curve was changed, and saved states are shares of it: work those out again, beside everything else."""
        async def job() -> None:
            await asyncio.sleep(0.5)  # a slider sends several
            for room in [r for r in self.rooms if any(i.learned.get(r) for i in self.intentions.all())]:
                await asyncio.to_thread(self.found.room, room)
                self.states.refresh(room)
        self._start(job(), "normal")

    def _start(self, coro: Any, name: str) -> None:
        for t in [t for t in self._jobs if t.get_name() == name]:
            t.cancel()  # the newer one covers it
        t = asyncio.create_task(coro, name=name)
        self._jobs.add(t)
        t.add_done_callback(self._jobs.discard)

    def lights(self) -> dict[str, tuple[str, str]]:
        """Every light that was added, the ones left alone too: entity -> (room, what it's called there)."""
        return {e: (r, g) for r, raw in self.structure.rooms_raw().items() for g, ents in raw["bulbs"].items() for e in ents}

    def check_groups(self) -> None:
        """Never set a bulb twice (groups.py). What Home Assistant doesn't mention stays as it was."""
        states, all_ = self.bridge.states, self.lights()
        leave = doubles((e for e in all_ if e in states), states) | {e for e in self.left_alone if e in all_ and e not in states}
        if leave == self.left_alone:
            return
        changed = leave ^ self.left_alone
        self.left_alone = leave
        self.echo.save_model("_house", "left_alone", json.dumps(sorted(leave)))
        self.reload()
        for e in sorted(changed & all_.keys()):
            room, name = all_[e]
            self._log_structure(room, f"{name.replace('_', ' ').capitalize()} is " + (
                "a group of lights that are here already, so it's left alone" if e in leave else "set by Lantern again"))
        self._start(self.look_back({all_[e][0] for e in changed & all_.keys()}), "groups")

    def check_players(self) -> None:
        """Every media player is for watching or for listening. Sorted once, when Home Assistant first says what it is."""
        sorted_ = {}
        for room, raw in self.structure.rooms_raw().items():
            new = {e: media_kind(e, st) for e in raw["media_sensors"] if e not in (raw.get("media_kinds") or {})
                   and (st := self.bridge.states.get(e)) and st.get("state") not in ("unavailable", "unknown")}
            if new:
                name = lambda e: (self.bridge.states[e].get("attributes") or {}).get("friendly_name") or e  # noqa: E731
                self._by_itself = True
                try:
                    self.structure.update_room(room, media_kinds=new, what=", ".join(
                        f"{name(e)} counts as {'music' if k == 'music' else 'a TV'}" for e, k in new.items()))
                finally:
                    self._by_itself = False
                sorted_[room] = "music" in new.values()
        if sorted_:
            self.reload()
        if any(sorted_.values()):  # the history has to be told apart too
            self._start(self.look_back({r for r, music in sorted_.items() if music}), "players")

    def groups_here(self) -> dict[str, dict[str, Any]]:
        """For Setup, per room: the groups left alone, what they double, and the bulbs nothing else reaches."""
        states, all_ = self.bridge.states, self.lights()
        by = {b: e for e in all_ if e not in self.left_alone for b in bulbs_of(e, states)}
        out: dict[str, dict[str, Any]] = {}
        for e in sorted(self.left_alone & all_.keys()):
            room, name = all_[e]
            here, bulbs = out.setdefault(room, {"groups": {}, "missing": []}), sorted(bulbs_of(e, states))
            here["groups"][name] = sorted({all_[by[b]][1] for b in bulbs if b in by})
            here["missing"] += [b for b in bulbs if b not in by and b not in here["missing"]]
        return out

    def check_new_light(self, entity: str) -> None:
        states, all_ = self.bridge.states, self.lights()
        new = bulbs_of(entity, states)
        for e, (room, name) in all_.items():
            if e != entity and e not in self.left_alone and new & bulbs_of(e, states):
                name = name.replace("_", " ")
                raise StructureError(f"That's a group, and {name} is one of its lights that's already here" if len(new) > 1 else
                                     f"It's part of {name}, which is already here. Remove {name} first to set its bulbs one by one")

    def reload(self) -> None:
        before = self.datalab.tracked()
        self.schemas, self.rooms, self.structure_errors = self.structure.bundle(self.left_alone)
        self.datalab.rooms = self.rooms
        for e in self.datalab.tracked() - before:  # how it is now, or it'd be unknown until it changes
            if e in self.bridge.states:
                self.datalab.capture(e, self.bridge.states[e])
        for rname, rcfg in self.rooms.items():  # a newly added room starts as "nothing known"
            self.sim_overrides.setdefault(rname, RoomInputs(occupied=False, ambient_lux=0.0, zones={z: False for z in rcfg.presence.zones}))

    def _log_structure(self, room: str, what: str) -> None:
        who = "flint" if self._by_itself else "you"
        self.echo.log_causal_event(room, "(structure)", 0, 0, who, what)

    def _fold_zone_overrides(self) -> None:
        """Before v0.10, moving a light between zones was stored as a UI setting. Zone ownership now lives in the
        structure: carry any such setting across once, then drop it from the settings."""
        ov = self.house_overrides()
        changed = False
        for rname, r in list((ov.get("rooms") or {}).items()):
            zones = r.pop("zones", None)
            if not zones:
                continue
            changed = True
            for zname, z in zones.items():
                try:
                    fields = {k: z[k] for k in ("lights", "mode", "idle_pct") if k in z}
                    if fields:
                        self.structure.update_zone(rname, zname, **fields)
                except (KeyError, StructureError) as exc:
                    logger.warning("Could not carry zone setting %s/%s across: %s", rname, zname, exc)
        if changed:
            self.echo.save_model("_house", "house_overrides", json.dumps(ov))

    def _track_activity(self, room_name: str, inputs: dict[str, Any], ev: dict[str, Any], now: datetime) -> None:
        lights_on = any(
            self.bridge.states.get(e, {}).get("state") == "on"
            for ents in self.rooms[room_name].bulbs.values() for e in ents
        )
        if inputs.get("occupied") or lights_on or inputs.get("media_state") in ("playing", "buffering"):
            self.last_active_at[room_name] = now

    def seasonal_model(self) -> SeasonalModel:
        lat = self.settings.get("latitude")
        lon = self.settings.get("longitude")
        if lat in (None, "") or lon in (None, ""):
            lat, lon = self.bridge.latitude, self.bridge.longitude
        tz_name = self.settings.get("time_zone") or self.bridge.time_zone or "UTC"
        return SeasonalModel(float(lat) if lat not in (None, "") else None,
                             float(lon) if lon not in (None, "") else None,
                             tz_name, SeasonalConfig.from_settings(self.seasonal_settings()))

    def seasonal_overrides(self) -> dict[str, Any]:
        m = self.echo.load_model("_house", "seasonal_overrides")
        return json.loads(m[1]) if m else {}

    # ---------------------------------------------------------------- the house model (Standard)
    def house_overrides(self) -> dict[str, Any]:
        m = self.echo.load_model("_house", "house_overrides")
        return json.loads(m[1]) if m else {}

    def house_locks(self) -> list[str]:
        m = self.echo.load_model("_house", "house_locks")
        return json.loads(m[1]) if m else []

    def house(self) -> tuple[HouseModel | None, list[str]]:
        return build_house(self.settings, self.rooms, self.house_overrides())

    def house_model(self) -> HouseModel | None:
        model, errors = self.house()
        if errors:
            logger.warning("House model invalid (%s); rooms fall back to their legacy rules", "; ".join(errors))
        return model

    def sun_now(self, now: datetime) -> float | None:
        if self.live:
            return ((self.bridge.states.get(self.settings.get("sun_entity") or "sun.sun") or {})
                    .get("attributes") or {}).get("elevation")
        return self.sun_at(now)

    def sun_at(self, now: datetime) -> float | None:
        """The sun's height at any time, computed. (sun_now is HA's live reading: only ever true for this moment.)"""
        model = self.seasonal_model()
        if not model.located:
            return None
        local = now if now.tzinfo else now.replace(tzinfo=self.datalab.tz())
        return round(sun_elevation(model.lat, model.lon, local), 1)

    def step_darkness(self, room_name: str, now: datetime) -> None:
        """Stage 2 smoothing: an exponential average with a ~5 min time constant (no flicker on passing clouds)."""
        house = self.house_model()
        if not house or room_name not in house.rooms:
            return
        inp = self.current_inputs(room_name, smoothed=False)
        raw, _ = standard_darkness(house, self.rooms[room_name], inp)
        prev = self.darkness_ema.get(room_name)
        if prev is None or not self.live:
            self.darkness_ema[room_name] = (raw, now)  # sandbox: follow the slider immediately
            return
        dt = max(0.0, (now - prev[1]).total_seconds())
        a = min(1.0, dt / 300.0)
        self.darkness_ema[room_name] = (prev[0] + (raw - prev[0]) * a, now)

    def sun_share_at(self, now: datetime) -> float | None:
        """How far along its way up the sun is, or None when we don't know where we are."""
        model = self.seasonal_model()
        if not model.located:
            return None
        local = now.astimezone(self.datalab.tz()) if now.tzinfo else now.replace(tzinfo=self.datalab.tz())
        return sun_share(model.lat, model.lon, local, model.tz_name)

    def step_visit(self, room: str, here: RoomInputs, now: datetime) -> None:
        """Since when someone's in, and whether they walked into the dark. Once it's been bright, that's over."""
        dark = (here.darkness or 0) > 0
        if not here.occupied:
            self.visits.pop(room, None)
        elif room not in self.visits:
            self.visits[room] = {"since": now, "dark": dark}
        else:
            self.visits[room]["dark"] &= dark

    def step_asleep(self, room: str, asleep: bool) -> bool:
        """Going to sleep, or waking up, is newer than anything set by hand before it. True if it just changed."""
        was, self.asleep[room] = self.asleep.get(room), asleep
        if was is None or was == asleep:
            return False
        self.punches.pop(room, None)
        self.echo.log_causal_event(room, "(area)", 0, 0, "flint", "The room is asleep" if asleep else "The room is awake again")
        return True

    def seasonal_locks(self) -> list[str]:
        m = self.echo.load_model("_house", "seasonal_locks")
        return json.loads(m[1]) if m else []

    def seasonal_settings(self) -> dict[str, Any]:
        """settings.yaml, with anything tuned live in the UI layered on top."""
        return {**(self.settings.get("seasonal") or {}), **self.seasonal_overrides()}

    def seasonal_now(self, now: datetime) -> dict[str, Any]:
        model = self.seasonal_model()
        local = now.astimezone(self.datalab.tz()) if now.tzinfo else now.replace(tzinfo=self.datalab.tz())
        return model.now(local)

    def soft_start_seconds(self, room_name: str, role: str, prev: int | None, new: int, now: datetime) -> int:
        """Standard §4 stage 9: fade in from off per the light's soft_start setting."""
        from .standard import DEFAULT_TRANSITION_S

        key, today = (room_name, role), now.strftime("%Y-%m-%d")
        first_today = self.on_dates.get(key) != today
        if new > 0:
            self.on_dates[key] = today
        if not (new > 0 and not prev):
            return DEFAULT_TRANSITION_S
        house = self.house_model()
        rm = house.rooms.get(room_name) if house else None
        ls = (rm.lights.get(role) if rm else None) or LightSettings()
        if ls.soft_start == "always" or (ls.soft_start == "first_of_day" and first_today):
            return SOFT_START_SECONDS[ls.soft_start_speed]
        return DEFAULT_TRANSITION_S

    def current_pins(self, room_name: str) -> dict[str, dict[str, Any]]:
        """Switchboard pins for the learned pattern the room is in right now."""
        return (self.live_state(room_name) or {}).get("links") or {}

    def live_state(self, room_name: str) -> dict[str, Any] | None:
        """The learned pattern (discovered state) the room is in right now, or None."""
        if room_name not in self._live_state_cache:
            self._current_inputs(room_name)
        return self._live_state_cache.get(room_name)

    def _compute_live_state(self, room_name: str, occupied: bool, playing: list[str], zones: dict[str, bool]) -> dict[str, Any] | None:
        last = self.last_active_at.get(room_name)
        since = (datetime.now() - last).total_seconds() / 60.0 if last else None
        try:
            st = self.datalab.live_state(room_name, occupied, playing, zones, since)
        except Exception as exc:  # a broken learned model must never stop the lights
            logger.warning("live state failed for %s: %s", room_name, exc)
            st = None
        self._live_state_cache[room_name] = st
        return st

    @property
    def live(self) -> bool:
        return self.bridge.connected

    def update_presence(self, room_name: str, now: datetime) -> PresenceSnapshot:
        """Advance the ROOM > PRESENCE > ZONE tracker; persist signal changes/episodes only from live data."""
        rcfg = self.rooms[room_name]
        if self.live:
            upd = self.presence.update(rcfg, self.bridge.states, now, asleep=self.is_asleep(rcfg))
        else:
            sim = self.sim_overrides.get(room_name, RoomInputs())
            sim_states = dict(sim.entity_states)
            for me in rcfg.media_sensors:  # let the sandbox TV dropdown drive any signal bound to a media player
                sim_states[me] = {"state": sim.media_state}
            upd = self.presence.update(
                rcfg, sim_states, now,
                zone_overrides=sim.zones, occupied_override=sim.occupied, hold=False, settle_seconds=0,
            )
        upd.snapshot.recorded = self.live
        if self.live:
            for sig in upd.signal_changes:
                self.echo.record_signal_event(room_name, sig.scope, sig.name, sig.source, sig.active,
                                               sig.available, sig.value, ts=now)
        self.presence_snap[room_name] = upd.snapshot
        return upd.snapshot

    def is_asleep(self, rcfg: RoomConfig) -> bool:
        return bool(rcfg.bedtime_entity) and (self.bridge.states.get(rcfg.bedtime_entity) or {}).get("state") == "on"

    def current_inputs(self, room_name: str, smoothed: bool = True) -> RoomInputs:
        inp, now = self._current_inputs(room_name), datetime.now()
        ema = self.darkness_ema.get(room_name) if smoothed else None
        visit = self.visits.get(room_name)
        return inp.model_copy(update={"sun_elev": self.sun_now(now), "sun_share": self.sun_share_at(now),
                                      "darkness": round(ema[0], 4) if ema else None,
                                      **({"visit_minutes": (now - visit["since"]).total_seconds() / 60, "came_in_dark": visit["dark"]} if visit else {})})

    def _current_inputs(self, room_name: str) -> RoomInputs:
        rcfg = self.rooms[room_name]
        snap = self.presence_snap.get(room_name)
        if snap is None:
            snap = self.update_presence(room_name, datetime.now())
        zones = {z: zs.occupied for z, zs in snap.zones.items()}

        if not self.live:
            sim = self.sim_overrides.get(room_name, RoomInputs())
            zmap = {**zones, **sim.zones}
            st = self._compute_live_state(room_name, sim.occupied, sim.playing or (["tv"] if sim.media_state in ("playing", "buffering") else []), zmap)
            return sim.model_copy(update={
                "zones": zmap,
                "signature": snap.signature,
                "learned_state": (st or {}).get("intent"),
                "state_name": (st or {}).get("name"),
                "lux_source": "sandbox",
                "warnings": ["Not connected to Home Assistant: nothing is being read or controlled."],
            })

        states = self.bridge.states
        warnings: list[str] = []
        lux_source = "sensor"
        lux = number(states.get(rcfg.lux_sensor or ""))
        if lux is None:
            lux, lux_source = 0.0, "unavailable"
            if rcfg.lux_sensor:
                st = states.get(rcfg.lux_sensor) or {}
                name = (st.get("attributes") or {}).get("friendly_name") or rcfg.lux_sensor
                warnings.append(f"{name} isn't reporting, so darkness comes from the sun for now")
        media = combine_media(states, rcfg.media_sensors)
        playing = [k for k in ("tv", "music") if combine_media(states, rcfg.players(k)) in ("playing", "buffering")]
        bedtime = self.is_asleep(rcfg)
        unavailable = [s.key for s in snap.signals if not s.available]
        if unavailable:
            warnings.append(f"Not reporting: {', '.join(k.replace('.', ' ').replace('_', ' ') for k in unavailable)}")
        st = self._compute_live_state(room_name, snap.occupied, playing, zones)
        return RoomInputs(
            occupied=snap.occupied,
            ambient_lux=lux,
            media_state=media,
            playing=playing,
            bedtime=bedtime,
            zones=zones,
            entity_states=states,
            idle_minutes=snap.idle_minutes,
            signature=snap.signature,
            learned_state=(st or {}).get("intent"),
            state_name=(st or {}).get("name"),
            lux_source=lux_source,
            warnings=warnings,
        )

    def step_overlay_weights(self, room_name: str, inputs: RoomInputs, now: datetime) -> dict[str, float]:
        """Ease each overlay's weight toward 1 (condition true) or 0 over its blend_minutes."""
        rcfg = self.rooms[room_name]
        weights = self.overlay_weights.setdefault(room_name, {})
        last = self.overlay_weights_at.get(room_name)
        dt = (now - last).total_seconds() if last else None
        self.overlay_weights_at[room_name] = now
        for ov in rcfg.overlays:
            target = 1.0 if evaluate_overlay_condition(ov.when, inputs, now) else 0.0
            cur = weights.get(ov.name)
            if cur is None or ov.blend_minutes <= 0:
                # First sight (startup) or blending disabled: start where we are, don't fade in from scratch
                weights[ov.name] = target
                continue
            if dt is None:
                continue
            step = max(0.0, dt) / (ov.blend_minutes * 60.0)
            weights[ov.name] = min(target, cur + step) if target > cur else max(target, cur - step)
        return dict(weights)

    def evaluate_room(self, room_name: str, now: datetime | None = None) -> dict[str, Any]:
        if room_name not in self.rooms:
            raise KeyError(room_name)
        now = now or datetime.now()
        rcfg = self.rooms[room_name]
        inputs = self.current_inputs(room_name)
        weights = self.overlay_weights.get(room_name)
        ev = resolve_room(
            rcfg,
            self.schemas,
            inputs,
            now,
            punches=self.punches.get(room_name),
            mode_entered_at=self.mode_entered_at.get(room_name),
            overlay_weights=weights,
            seasonal=self.seasonal_now(now),
            house=self.house_model(),
            pins=self.current_pins(room_name),
            intention=self.intentions.active(room_name),
            said=self.places.for_lights(room_name),
            settled={light: s for (r, light), s in self.settled.items() if r == room_name},
        )
        return {
            "evaluation": ev.model_dump(mode="json"),
            "inputs": inputs.model_dump(mode="json"),
            "dry_run": self.bridge.dry_run,
            "ha_connected": self.bridge.connected,
            "overlay_weights": {k: round(v, 2) for k, v in (weights or {}).items()},
            "presence": self.presence_snap[room_name].to_dict() if room_name in self.presence_snap else None,
            "last_commands": self.last_commands.get(room_name, []),
            "room_config": {
                "friendly_name": rcfg.friendly_name,
                "presence": rcfg.presence.model_dump(mode="json"),
                "bedtime_entity": rcfg.bedtime_entity,
                "lux_sensor": rcfg.lux_sensor,
                "media_sensor": rcfg.media_sensor,
                "media_sensors": rcfg.media_sensors,
                "bulb_lux_gain": rcfg.bulb_lux_gain,
                "punch_half_life_minutes": rcfg.punch_half_life_minutes,
                "rules": [r.raw for r in rcfg.rules],
                "overlays": [
                    {
                        "name": o.name,
                        "when": o.when,
                        "priority": o.priority,
                        "time_warp_minutes": o.time_warp_minutes,
                        "blend_minutes": o.blend_minutes,
                        "rules": [r.raw for r in o.rules],
                    }
                    for o in rcfg.overlays
                ],
            },
            "schemas": self.schemas,
        }

    def _hold(self, room: str, role: str, actor: str, now: datetime) -> PunchState:
        """An empty one, that lasts as long as this room is set to."""
        rs = self.room_settings(room)
        return PunchState(role=role, pushed_at=now, actor=actor, seen=self.current_inputs(room).occupied,
                          until=now + timedelta(minutes=rs.by_hand_min) if rs.by_hand == "time" else None)

    def _how_long(self, p: PunchState | None) -> str:
        return "back to automatic" if not p else "it wears off over time" if p.delta_pct else f"it stays that way until {p.until:%H:%M}" if p.until \
            else "it stays that way until the room empties" if p.seen else "it stays that way until someone has been in and left"

    def by_hand(self, room_name: str, role: str, to_pct: float, actor: str = "ui_test", now: datetime | None = None,
                level: bool = True, colour: dict[str, Any] | None = None) -> dict[str, Any]:
        """Someone switched or set a light. What they chose is kept (see `_hold`), and Lantern minds the rest: without a
        `level` of their own it gets the one for this time of day. Back to about where it would be anyway is automatic."""
        now = now or datetime.now()
        wants = lambda: next((r["brightness_pct"] for n, r in self.evaluate_room(room_name, now=now)["evaluation"]["roles"].items() if n == role), 0)  # noqa: E731
        mine = self.punches.setdefault(room_name, {})
        before, old = wants(), mine.pop(role, None)
        self.settled.pop((room_name, role), None)
        plain, to = wants(), max(0.0, min(100.0, to_pct))  # `plain`: what it would be if nobody had touched it
        p = self._hold(room_name, role, actor, now)
        if to > 0 and (colour or (old and before > 0)):  # a new level doesn't undo the colour they chose
            p.kelvin, p.rgb = (colour.get("color_temp_kelvin"), colour.get("rgb_color")) if colour else (old.kelvin, old.rgb)
        if to <= 0:
            p.off = plain > 0
        elif not level:
            p.on = plain <= 0
        elif abs(to - plain) >= 3 and p.seen and self.room_settings(room_name).by_hand == "fade":
            p.delta_pct, p.half_life_minutes = to - plain, self.rooms[room_name].punch_half_life_minutes
        elif abs(to - plain) >= 3:
            p.level = to
        if p.held or p.delta_pct or p.coloured:
            mine[role] = p
        after = self.evaluate_room(room_name, now=now)["evaluation"]["roles"].get(role)
        if after:
            self.last_applied_bri[(room_name, role)] = after["brightness_pct"]  # said once here, not again as Lantern's doing
        self.echo.log_causal_event(
            room=room_name, role=role, from_bri=before, to_bri=round(to) if level or not after else after["brightness_pct"], actor=actor, ts=now,
            reason=("switched off by hand" if to <= 0 else "changed by hand" if level else "switched on by hand") + f"; {self._how_long(mine.get(role))}",
            breakdown=after["breakdown"] if after else {},
        )
        return {"before": before, "after": after["brightness_pct"] if after else round(to)}

    def colour_by_hand(self, room: str, role: str, colour: dict[str, Any], actor: str, now: datetime) -> None:
        """Only the colour is theirs. The brightness stays Lantern's, or whatever they set it to before."""
        if self.evaluate_room(room, now=now)["evaluation"]["roles"][role]["color"]["mode"] == "keep":
            return  # Lantern never sets this one's colour anyway
        mine = self.punches.setdefault(room, {})
        new = self._hold(room, role, actor, now)
        mine[role] = (mine.get(role) or new).model_copy(update={
            "kelvin": colour.get("color_temp_kelvin"), "rgb": tuple(colour["rgb_color"]) if colour.get("rgb_color") else None,
            "actor": actor, "until": new.until, "seen": new.seen, "pushed_at": now})
        level = self.last_applied_bri.get((room, role), 0)
        self.echo.log_causal_event(room, role, level, level, actor, f"its colour was changed by hand; {self._how_long(mine[role])}", ts=now)

    def _look_again(self, room: str) -> None:
        """A room's history was redone: work out everything that comes from it, before anyone needs it."""
        self.found.room(room, fresh=True)
        self.forecast.learn(room)
        self.shape.learned(room, fresh=True)
        Readings(self, room).learned(fresh=True)

    def _tidy(self) -> bool:
        """Drop what's past its time. Returns whether there's any history to work with."""
        self.echo.apply_retention({"ha_history": self.settings["detail_days"], "slot_archive": self.settings["history_days"]})
        now = datetime.now(self.datalab.tz()).replace(tzinfo=None)
        if 3 <= now.hour < 5 and (self.last_vacuum is None or now - self.last_vacuum >= timedelta(days=7)) and self.echo.worth_vacuum():
            self.last_vacuum = now  # nothing else can use the database meanwhile, so only at night
            self.echo.vacuum()
        return bool(self.echo.history_span()["rows"])

    async def look_back(self, rooms: set[str] | None = None) -> None:
        """The hourly job: tidy up, then work every room's history out again."""
        if not await asyncio.to_thread(self._tidy):
            return
        for room in [r for r in self.rooms if rooms is None or r in rooms]:
            try:
                await self.datalab.redo(room)
            except Exception as exc:  # one room's trouble is not the others'
                logger.exception("Could not work out the history of %s: %s", room, exc)

    async def tick_once(self) -> None:
        async with self._ticking:  # one at a time: an "off" must never be overtaken by the "on" from just before it
            await self._tick()

    async def _tick(self) -> None:
        if self.bridge.configured and not self.live:
            return  # out of touch isn't the same as nobody in: leave everything exactly as it is
        if self.live:
            self.check_groups()
            self.check_players()
            await self.controls.step()
        now = datetime.now()
        for rname in list(self.rooms):
            self.update_presence(rname, now)
            self.step_darkness(rname, now)
            self.step_visit(rname, self.current_inputs(rname), now)
            here = self.current_inputs(rname)
            turned = self.step_asleep(rname, here.bedtime)
            self.step_overlay_weights(rname, here, now)
            for spot, why in self.places.step(rname, here.occupied):
                self.echo.log_causal_event(rname, "(spot)" if spot else "(area)", 0, 0, "flint",
                                           f"{say_spot(spot)}: automatic again, {why}".capitalize() if spot else f"Automatic again: {why}")
            self.remote.step(rname, here.occupied, now)
            eased = self.step_intention(rname) or turned
            at_once = rname in self._at_once
            self._at_once.discard(rname)
            data = self.evaluate_room(rname, now=now)
            ev = data["evaluation"]
            inputs = data["inputs"]

            # Animated schemas run off time-in-mode: restart the clock when the overlay set / state changes
            key = (tuple(ev["active_overlays"]), inputs.get("learned_state"))
            if self.mode_key.get(rname) != key:
                self.mode_key[rname] = key
                self.mode_entered_at[rname] = now

            if self.live:
                self._track_activity(rname, inputs, ev, now)
            moves: list[RoleEvaluation] = []
            for role, r_dict in ev["roles"].items():
                if r_dict["hands_off"]:
                    self.last_applied_bri.pop((rname, role), None)
                    continue
                prev_bri = self.last_applied_bri.get((rname, role))
                new_bri = r_dict["brightness_pct"]
                if new_bri <= 0:
                    self.settled.pop((rname, role), None)
                elif (rname, role) not in self.settled:
                    self.settled[(rname, role)] = (new_bri, ColorOutput.model_validate(r_dict["color"]))
                if self.live and not any(self.bridge.states.get(e, {}).get("state", "unavailable") not in ("unavailable", "unknown") for e in r_dict["entities"]):
                    self.last_applied_bri[(rname, role)] = new_bri
                    continue  # nothing there to set, so nothing happened
                # Log real moves only: on/off, or a change of 2 %+ (target_lux jitter would flood the audit log)
                if prev_bri is not None and ((prev_bri == 0) != (new_bri == 0) or abs(new_bri - prev_bri) >= 2):
                    self.echo.log_causal_event(
                        room=rname,
                        role=role,
                        from_bri=prev_bri,
                        to_bri=new_bri,
                        actor="flint",
                        reason=plain_why(r_dict["breakdown"]),
                        breakdown=r_dict["breakdown"],
                        ts=now,
                    )
                self.last_applied_bri[(rname, role)] = new_bri
                rev_obj = RoleEvaluation.model_validate(r_dict)
                rev_obj.transition_s = self.soft_start_seconds(rname, role, prev_bri, new_bri, now)
                if eased and prev_bri and new_bri:  # a trigger started or ended: drift there, don't jump
                    rev_obj.transition_s = max(rev_obj.transition_s, 20)
                if at_once:
                    rev_obj.transition_s = SOFT_START_SECONDS["fast"]
                moves.append(rev_obj)
            planned = [self.bridge.plan_role(m) for m in moves]
            self.last_commands[rname] = [c for cmds, _ in planned for c in cmds]
            await asyncio.gather(*(call for _, calls in planned for call in calls))
        if self.live:
            await self.controls.step()  # an area that let go by itself: the dropdown says so too
            await self.in_use.step()


runtime: EngineRuntime | None = None


async def _background_loop() -> None:
    assert runtime is not None
    while True:
        try:
            await runtime.tick_once()
        except Exception as exc:
            logger.exception("Engine tick error: %s", exc)
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(runtime.wake.wait(), runtime.settings["tick_seconds"])
        runtime.wake.clear()


async def _hourly_loop() -> None:
    """Beside the engine, never in front of it: it takes a while, and lights have to react meanwhile."""
    assert runtime is not None
    while True:
        try:
            await runtime.look_back()
        except Exception as exc:
            logger.exception("Hourly job error: %s", exc)
        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global runtime
    runtime = EngineRuntime()
    ws_task = asyncio.create_task(runtime.bridge.run_ws_loop())
    tick_task = asyncio.create_task(_background_loop())
    hourly_task = asyncio.create_task(_hourly_loop())
    try:
        yield
    finally:
        ws_task.cancel()
        tick_task.cancel()
        hourly_task.cancel()
        for job in list(runtime._jobs):
            job.cancel()
        await runtime.bridge.close()
        runtime.echo.close()


app = FastAPI(title="Lantern", version="0.1.0", lifespan=lifespan)


class SwitchBody(BaseModel):
    spot: str | None = None  # None = the whole area
    mode: Mode
    until: Until | None = None


class HouseSwitchBody(BaseModel):
    mode: Literal["auto", "off"]


class ControlBody(BaseModel):
    what: Literal["switch", "in_use"] = "switch"
    spot: str | None = None
    on: bool


class LightBody(BaseModel):
    light: str | None = None  # None = every light in the room
    level: float | None = Field(None, ge=0, le=100)
    kelvin: int | None = Field(None, ge=1500, le=10000)


class DryRunBody(BaseModel):
    on: bool
    rooms: list[str] | None = None  # turning it off: the rooms Lantern sets the lights in. The others are left alone


class PunchRequest(BaseModel):
    role: str
    delta_pct: float
    actor: str = "manual_ui"


class ImportRequest(BaseModel):
    days: int = 10


class StateNameRequest(BaseModel):
    name: str | None = None


class SeasonalTuneRequest(BaseModel):
    values: dict[str, Any] = {}
    reset: bool = False
    locks: dict[str, bool] = {}


class HousePatchRequest(BaseModel):
    patch: dict[str, Any] = {}
    locks: dict[str, bool] = {}
    reset_paths: list[str] = []


class HouseImportRequest(BaseModel):
    overrides: dict[str, Any] = {}
    locks: list[str] = []


class LinkRequest(BaseModel):
    role: str
    mode: str
    brightness: float | None = None
    kelvin: int | None = None
    locked: bool | None = None


@app.get("/", response_class=HTMLResponse)
async def index() -> str:
    html_path = WEB_DIR / "index.html"
    return html_path.read_text(encoding="utf-8")


@app.get("/api/overview")
def get_overview() -> dict[str, Any]:
    assert runtime is not None
    now = datetime.now()
    room_cards = []
    for rname in runtime.rooms:
        st = runtime.evaluate_room(rname, now=now)
        ev = st["evaluation"]
        inp = st["inputs"]
        active_roles = sum(1 for r in ev["roles"].values() if r["on"])
        room_cards.append({
            "room": rname,
            "friendly_name": st["room_config"]["friendly_name"],
            "occupied": inp["occupied"],
            "asleep": inp["bedtime"],
            "held_by": held if (snap := runtime.presence_snap.get(rname)) and (held := snap.held_by) in ("door", "keep") else None,
            "ambient_lux": inp["ambient_lux"],
            "light": Readings(runtime, rname).glance(),
            "media_state": inp["media_state"],
            "inferred_state": ev["confidence"]["inferred_state"],
            "active_overlays": ev["active_overlays"],
            "state_source": ev["confidence"].get("state_source"),
            "signature": inp.get("signature"),
            "warnings": inp.get("warnings", []),
            "active_roles": active_roles,
            "total_roles": len(ev["roles"]),
            "level": max((r["brightness_pct"] for r in ev["roles"].values()), default=0),
            "on_now": sum(any((runtime.bridge.states.get(e) or {}).get("state") == "on" for e in ents)
                          for ents in runtime.rooms[rname].bulbs.values()) if runtime.live else None,
            "state": runtime.states.now(rname),
            "shape": runtime.shape.offer(rname),
            "spots": runtime.spots(rname),
            "said": said.model_dump(mode="json") if (said := runtime.places.said.get(rname)) else None,
        })
    return {
        "rooms": room_cards,
        "dry_run": runtime.bridge.dry_run,
        "ha_connected": runtime.bridge.connected,
    }


@app.get("/api/rooms")
async def list_rooms() -> dict[str, Any]:
    assert runtime is not None
    return {
        "rooms": [
            {"room": r.room, "friendly_name": r.friendly_name, "roles": list(r.bulbs), "zones": list(r.presence.zones)}
            for r in runtime.rooms.values()
        ],
        "dry_run": runtime.bridge.dry_run,
        "ha_connected": runtime.bridge.connected,
    }


@app.get("/api/rooms/{room_name}/state")
async def get_room_state(room_name: str, time_override: str | None = None) -> dict[str, Any]:
    assert runtime is not None
    if room_name not in runtime.rooms:
        raise HTTPException(404, f"Unknown room: {room_name}")
    now = datetime.now()
    if time_override and ":" in time_override:
        h, m = time_override.split(":", 1)
        now = now.replace(hour=int(h), minute=int(m), second=0)
    return runtime.evaluate_room(room_name, now=now)


@app.post("/api/rooms/{room_name}/switch")
async def room_switch(room_name: str, body: SwitchBody) -> dict[str, Any]:
    """Switch an area or a spot in it on or off, back to automatic, or have Lantern leave it alone."""
    place = _place_or_404(room_name, body.spot)
    runtime.say(place, body.mode, body.until)
    await runtime.tick_once()
    said = runtime.places.said.get(place)
    return {"said": said.model_dump(mode="json") if said else None, "spots": runtime.spots(room_name)}


def _place_or_404(room_name: str, spot: str | None) -> str:
    _room_or_404(room_name)
    if not spot:
        return room_name
    if not runtime.has_place(f"{room_name}/{spot}"):
        raise HTTPException(404, f"Unknown spot: {spot}")
    if all(s["spot"] != spot for s in runtime.spots(room_name)):
        raise HTTPException(400, "This spot has no lights of its own yet. Choose them on the Lights page.")
    return f"{room_name}/{spot}"


@app.get("/api/rooms/{room_name}/lights")
def room_lights(room_name: str) -> dict[str, Any]:
    """Where every light is, where Lantern would have it, and what can be set."""
    _room_or_404(room_name)
    said = runtime.places.said.get(room_name)
    return {"lights": runtime.remote.rows(room_name), "dry_run": runtime.bridge.dry_run, "ha_connected": runtime.bridge.connected,
            "occupied": runtime.current_inputs(room_name).occupied, "said": said.model_dump(mode="json") if said else None,
            "spots": runtime.spots(room_name)}


@app.post("/api/rooms/{room_name}/lights")
async def set_room_lights(room_name: str, body: LightBody) -> dict[str, Any]:
    """Set one light, or all of them, until the room empties. Without a level or a warmth: back to automatic."""
    _room_or_404(room_name)
    rows = {r["light"]: r for r in runtime.remote.rows(room_name)}
    if body.light is not None and body.light not in rows:
        raise HTTPException(404, f"Unknown light: {body.light}")
    lights = [n for n, r in rows.items() if (body.light in (None, n)) and not r["hands_off"]]
    if not lights:
        raise HTTPException(400, "Lantern is set to leave " + ("this light" if body.light else "these lights") + " alone")
    runtime.remote.set(room_name, lights, body.level, body.kelvin)
    await runtime.tick_once()
    return await asyncio.to_thread(room_lights, room_name)


@app.post("/api/house/dry_run")
async def house_dry_run(body: DryRunBody) -> dict[str, Any]:
    """Let Lantern set the lights, in the rooms you pick, or have it only watch again."""
    if not body.on and body.rooms is not None:
        for r in runtime.rooms:
            mode = runtime.places.mode(r)
            if (r in body.rooms) == (mode == "alone"):
                runtime.say(r, "auto" if mode == "alone" else "alone")
    runtime.set_dry_run(body.on)
    await runtime.tick_once()
    return {"dry_run": runtime.bridge.dry_run, "left_alone": [r for r in runtime.rooms if runtime.places.mode(r) == "alone"]}


@app.post("/api/house/switch")
async def house_switch(body: HouseSwitchBody) -> dict[str, Any]:
    """Every area at once. Off is for who's in now: a room that's empty comes on again when someone walks in.
    What's left alone stays that way, but a spot that isn't, in a room that is, still counts."""
    rooms = []
    for r in list(runtime.rooms):
        here = [r] if runtime.places.mode(r) != "alone" else [p for s in runtime.spots(r) if runtime.places.mode(p := f"{r}/{s['spot']}") != "alone"]
        for p in here:
            if body.mode == "off" or (runtime.places.switched(p) if p == r else runtime.places.mode(p) != "auto"):
                runtime.say(p, body.mode, "empty")
        if here:
            rooms.append(r)
    await runtime.tick_once()
    return {"rooms": rooms, "left_alone": [r for r in runtime.rooms if r not in rooms]}


@app.post("/api/house/rooms/{room_name}/control")
async def house_control(room_name: str, body: ControlBody) -> dict[str, Any]:
    """Add or remove the switch of an area, or a spot in it, in Home Assistant."""
    place = _place_or_404(room_name, body.spot) if body.on else f"{room_name}/{body.spot}" if body.spot else room_name
    _room_or_404(room_name)
    if not runtime.bridge.connected:
        raise HTTPException(400, "Home Assistant not connected")
    try:
        if body.what == "in_use":
            await (runtime.in_use.add(room_name, runtime.rooms[room_name].friendly_name or room_name) if body.on else runtime.in_use.remove(room_name))
            runtime.wake.set()
        elif body.on:
            await runtime.controls.add(place, runtime.rooms[room_name].friendly_name or room_name)
        else:
            await runtime.controls.remove(place)
    except Exception as exc:
        logger.warning("Home Assistant control for %s: %s", room_name, exc)
        raise HTTPException(502, "Home Assistant didn't accept that. Its log may say why.")
    return await house_structure()


@app.post("/api/rooms/{room_name}/inputs")
async def set_sim_inputs(room_name: str, inputs: RoomInputs) -> dict[str, Any]:
    assert runtime is not None
    if room_name not in runtime.rooms:
        raise HTTPException(404, f"Unknown room: {room_name}")
    runtime.sim_overrides[room_name] = inputs
    await runtime.tick_once()
    return runtime.evaluate_room(room_name)


@app.post("/api/rooms/{room_name}/punch")
async def punch_role(room_name: str, req: PunchRequest) -> dict[str, Any]:
    assert runtime is not None
    if room_name not in runtime.rooms:
        raise HTTPException(404, f"Unknown room: {room_name}")
    if req.role not in runtime.rooms[room_name].bulbs:
        raise HTTPException(404, f"Unknown light: {req.role}")
    now = runtime.evaluate_room(room_name)["evaluation"]["roles"][req.role]["brightness_pct"]
    return runtime.by_hand(room_name, req.role, now + req.delta_pct, actor=req.actor)


@app.get("/api/luxie/{room_name}/logs")
async def get_luxie_logs(room_name: str, limit: int = 50) -> dict[str, Any]:
    assert runtime is not None
    logs = runtime.echo.get_causal_logs(room_name, limit=limit)
    names = {f"ha_user:{a['user_id']}": a.get("friendly_name") for e, st in runtime.bridge.states.items()
             if e.startswith("person.") and (a := st.get("attributes") or {}).get("user_id")}
    for row in logs:
        if str(row["actor"]).startswith("ha_user:"):
            row["actor"] = names.get(row["actor"]) or "Someone, in Home Assistant"
    return {"causal_logs": logs}


class GuessAnswer(BaseModel):
    yes: bool
    name: str | None = None  # needed to name a new one


class SuggestionAnswer(BaseModel):
    accept: bool
    light: str | None = None  # when it's about one light's own share


class RememberBody(BaseModel):
    name: str


class DayBody(BaseModel):
    """The room's own brightest level for each hour. Send one of these."""
    rhythm: list[float] | None = None
    learned: bool = False      # use the shape learned from the history
    night: bool = False        # use the learned night times
    flat: bool = False         # back to one level all day
    dismiss: bool = False      # don't offer it again


@app.delete("/api/rooms/{room_name}/states/{iid}")
async def room_state_forget(room_name: str, iid: str) -> dict[str, Any]:
    """Forget what you changed about a state. If it's in the history it goes back to how it was found."""
    _room_or_404(room_name)
    try:
        runtime.intentions.remove(iid)
    except KeyError:
        raise HTTPException(404, f"Unknown state: {iid}")
    for room in runtime.rooms:
        runtime.step_intention(room)
    return await asyncio.to_thread(room_states, room_name)


@app.get("/api/rooms/{room_name}/states")
def room_states(room_name: str) -> dict[str, Any]:
    """The room's states, worked out from its history, with anything you've said about them."""
    _room_or_404(room_name)
    return {**runtime.states.page(room_name), "weekdays": WEEKDAYS}


@app.post("/api/rooms/{room_name}/states")
async def room_state_edit(room_name: str, body: StateEdit) -> dict[str, Any]:
    _room_or_404(room_name)
    _states(runtime.states.edit, room_name, body)
    return await asyncio.to_thread(room_states, room_name)


@app.post("/api/rooms/{room_name}/states/remember")
async def room_state_remember(room_name: str, body: RememberBody) -> dict[str, Any]:
    _room_or_404(room_name)
    _states(runtime.states.remember, room_name, body.name)
    return await asyncio.to_thread(room_states, room_name)


def _states(fn, *args) -> None:
    try:
        fn(*args)
    except LookupError as exc:
        if isinstance(exc, KeyError):
            raise HTTPException(404, f"Unknown state: {exc.args[0]}")
        raise HTTPException(409, str(exc))
    except IntentionError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/rooms/{room_name}/state/now")
def room_state_now(room_name: str) -> dict[str, Any]:
    """What this room is doing and why, what it looks like, and what Lantern would like to know."""
    _room_or_404(room_name)
    return runtime.states.now(room_name)


@app.post("/api/rooms/{room_name}/state/now")
async def room_state_choose(room_name: str, ref: StateRef) -> dict[str, Any]:
    """Hold a state until the room empties. "normal" = just the curve; nothing = let go."""
    _room_or_404(room_name)
    _states(runtime.states.choose, room_name, ref)
    return await asyncio.to_thread(room_state_now, room_name)


@app.get("/api/rooms/{room_name}/today")
def room_today(room_name: str) -> dict[str, Any]:
    """What the room did today, what to expect from the rest of it, and how often such a forecast is right."""
    _room_or_404(room_name)
    return runtime.forecast.today(room_name)


@app.post("/api/rooms/{room_name}/guess")
async def room_guess_answer(room_name: str, req: GuessAnswer) -> dict[str, Any]:
    _room_or_404(room_name)
    try:
        iid = runtime.intentions.answer(room_name, req.yes, req.name)
    except KeyError:
        raise HTTPException(409, "that question has gone")
    except IntentionError as exc:
        raise HTTPException(400, str(exc))
    if iid:
        runtime.after_choice(room_name, runtime.intentions.get(iid).name)
    return runtime.states.now(room_name)


@app.post("/api/rooms/{room_name}/suggestions/{iid}")
async def room_suggestion_answer(room_name: str, iid: str, req: SuggestionAnswer) -> dict[str, Any]:
    _room_or_404(room_name)
    try:
        runtime.intentions.settle_suggestion(room_name, iid, req.accept, req.light)
    except KeyError:
        raise HTTPException(409, "that suggestion has gone")
    return runtime.states.now(room_name)


@app.get("/api/luxie/{room_name}/corrections")
async def get_corrections(room_name: str, limit: int = 200) -> dict[str, Any]:
    """Changes people made to the lights, newest first, each with the situation it was made in."""
    _room_or_404(room_name)
    return {"corrections": runtime.echo.load_corrections(room_name, limit=max(1, min(limit, 5000)))}


@app.get("/api/presence/{room_name}")
async def get_presence(room_name: str) -> dict[str, Any]:
    assert runtime is not None
    if room_name not in runtime.rooms:
        raise HTTPException(404, f"Unknown room: {room_name}")
    snap = runtime.presence_snap.get(room_name) or runtime.update_presence(room_name, datetime.now())
    return {
        "snapshot": snap.to_dict(),
        "recording": runtime.live,
        "signal_health": runtime.echo.signal_health(room_name),
    }


@app.get("/api/rooms/{room_name}/readings")
def get_readings(room_name: str) -> dict[str, Any]:
    """Everything Lantern reads for this room, cleaned up, in one place: light, people, TV and sun."""
    _room_or_404(room_name)
    return Readings(runtime, room_name).everything()


@app.get("/api/rooms/{room_name}/contested")
async def get_contested(room_name: str, hours: float = 24.0) -> dict[str, Any]:
    _room_or_404(room_name)
    word = {e: runtime.word(room_name, light) for light, ents in runtime.rooms[room_name].bulbs.items() for e in ents}
    rest = runtime.places.mode(room_name)
    return {"lights": [x for x in runtime.echo.contested_lights(room_name, hours=hours)
                       if word.get(x["entity_id"], rest) != "alone"]}  # left alone: nobody to fight with


@app.get("/api/datalab/{room_name}")
def datalab_summary(room_name: str) -> dict[str, Any]:
    """Phase 1 · Data: coverage, light traceback, lux profile, sleep/wake times, learned patterns."""
    assert runtime is not None
    if room_name not in runtime.rooms:
        raise HTTPException(404, f"Unknown room: {room_name}")
    out = runtime.datalab.summary(room_name)
    runtime.current_inputs(room_name)
    out["live_state"] = runtime.live_state(room_name)
    out["ha_connected"] = runtime.bridge.connected
    return out


@app.get("/api/datalab/{room_name}/series")
def datalab_series(room_name: str, range: str = "today", end: str | None = None) -> dict[str, Any]:
    """Time series for the dashboard: today (5-min), week (15-min) or month (hourly)."""
    assert runtime is not None
    if room_name not in runtime.rooms:
        raise HTTPException(404, f"Unknown room: {room_name}")
    if range not in RANGES:
        raise HTTPException(400, f"range must be one of {', '.join(RANGES)}")
    days, bucket = RANGES[range]
    end_dt = datetime.fromisoformat(end) if end else datetime.now(runtime.datalab.tz()).replace(tzinfo=None)
    start_dt = end_dt.replace(hour=0, minute=0) if days is None else end_dt - timedelta(days=days)
    start_s, end_s = start_dt.strftime("%Y-%m-%dT%H:%M"), end_dt.strftime("%Y-%m-%dT%H:%M")
    slots = runtime.echo.load_slots_between(room_name, start_s, end_s)  # reaches into the archive for older dates
    out = d_series(slots, start_s, end_s, bucket)
    out.update({"range": range, "start": start_dt.isoformat(timespec="minutes"), "end": end_dt.isoformat(timespec="minutes")})
    return out


@app.post("/api/datalab/{room_name}/states/{state_id}/name")
async def datalab_name_state(room_name: str, state_id: int, req: StateNameRequest) -> dict[str, Any]:
    assert runtime is not None
    if room_name not in runtime.rooms:
        raise HTTPException(404, f"Unknown room: {room_name}")
    try:
        return runtime.datalab.name_state(room_name, state_id, req.name)
    except KeyError:
        raise HTTPException(404, f"Unknown state {state_id}")


@app.get("/api/house/year")
def datalab_year(year: int | None = None) -> dict[str, Any]:
    """The yearly model: sun for every hour of the year here, and the seasonal compensation it implies."""
    assert runtime is not None
    model = runtime.seasonal_model()
    now = datetime.now(runtime.datalab.tz())
    out = model.year_view(year or now.year)
    out["now"] = model.now(now)
    out["locks"] = runtime.seasonal_locks()
    out["limits"] = SEASONAL_LIMITS
    out["location_source"] = "settings" if runtime.settings.get("latitude") not in (None, "") else (
        "home_assistant" if runtime.bridge.latitude is not None else None)
    return out


def _room_or_404(room_name: str) -> None:
    assert runtime is not None
    if room_name not in runtime.rooms:
        raise HTTPException(404, f"Unknown room: {room_name}")


@app.get("/api/luxie/{room_name}/states")
async def switchboard_states(room_name: str) -> dict[str, Any]:
    """The learned patterns underneath the states."""
    _room_or_404(room_name)
    out = runtime.datalab.states(room_name)
    out["roles"] = list(runtime.rooms[room_name].bulbs)
    runtime.current_inputs(room_name)
    out["live"] = runtime.live_state(room_name)
    return out


@app.get("/api/luxie/{room_name}/states/{state_id}")
def switchboard_state(room_name: str, state_id: int) -> dict[str, Any]:
    _room_or_404(room_name)
    try:
        return runtime.datalab.state_dataset(room_name, state_id)
    except KeyError:
        raise HTTPException(404, f"Unknown state {state_id}")


@app.post("/api/luxie/{room_name}/states/{state_id}/link")
async def switchboard_link(room_name: str, state_id: int, req: LinkRequest) -> dict[str, Any]:
    _room_or_404(room_name)
    try:
        return runtime.datalab.link_state(room_name, state_id, req.role, req.mode, req.brightness, req.kelvin,
                                          locked=req.locked)
    except KeyError:
        raise HTTPException(404, f"Unknown state {state_id}")
    except PermissionError as exc:
        raise HTTPException(423, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


def _drop_path(d: dict[str, Any], path: str) -> None:
    parts = path.split(".")
    for p in parts[:-1]:
        d = d.get(p) if isinstance(d, dict) else None
        if d is None:
            return
    if isinstance(d, dict):
        d.pop(parts[-1], None)


@app.get("/api/house/model")
async def house_model_get() -> dict[str, Any]:
    """The whole house model (Standard v1): effective values, what the UI overrode, locks, and any errors."""
    assert runtime is not None
    model, errors = runtime.house()
    return {"version": STANDARD_VERSION, "model": model.model_dump() if model else None, "errors": errors,
            "overrides": runtime.house_overrides(), "locks": runtime.house_locks(),
            "rooms": {n: {"lights": list(c.bulbs), "zones": list(c.presence.zones)} for n, c in runtime.rooms.items()},
            "curve_points": curve_points(model.curve) if model else []}


@app.post("/api/house/model")
async def house_model_patch(req: HousePatchRequest) -> dict[str, Any]:
    """Change settings. The whole model is re-validated; nothing is saved unless all of it is valid.
    Locked paths (and everything under them) refuse edits and resets until unlocked."""
    assert runtime is not None
    locks = set(runtime.house_locks())
    prior = set(locks)
    for path, on in req.locks.items():
        (locks.add if on else locks.discard)(path)
    hit = locked_hits(paths_in(req.patch) + req.reset_paths, sorted(prior & locks))
    if hit:
        raise HTTPException(423, f"locked: {', '.join(hit)} (unlock first)")
    overrides = deep_merge(runtime.house_overrides(), req.patch)
    for path in req.reset_paths:
        _drop_path(overrides, path)
    model, errors = build_house(runtime.settings, runtime.rooms, overrides)
    if errors:
        raise HTTPException(400, {"errors": errors})
    runtime.echo.save_model("_house", "house_overrides", json.dumps(overrides))
    runtime.echo.save_model("_house", "house_locks", json.dumps(sorted(locks)))
    runtime.normal_moved()
    return await house_model_get()


@app.get("/api/house/model/export")
async def house_model_export() -> dict[str, Any]:
    """One file to back up, diff, or move to a new install."""
    assert runtime is not None
    model, errors = runtime.house()
    return {"lantern_house_model": STANDARD_VERSION, "exported_at": datetime.now().isoformat(timespec="seconds"),
            "effective": model.model_dump() if model else None, "errors": errors,
            "overrides": runtime.house_overrides(), "locks": runtime.house_locks()}


@app.post("/api/house/model/import")
async def house_model_import(req: HouseImportRequest) -> dict[str, Any]:
    assert runtime is not None
    model, errors = build_house(runtime.settings, runtime.rooms, req.overrides)
    if errors:
        raise HTTPException(400, {"errors": errors})
    runtime.echo.save_model("_house", "house_overrides", json.dumps(req.overrides))
    runtime.echo.save_model("_house", "house_locks", json.dumps(sorted(set(req.locks))))
    runtime.normal_moved()
    return await house_model_get()


@app.get("/api/house/curve/suggest/{room_name}")
def curve_suggest(room_name: str) -> dict[str, Any]:
    """Darkness thresholds learned from when you actually switched lights on."""
    _room_or_404(room_name)
    return suggest_thresholds(runtime.echo.load_slots(room_name))


@app.get("/api/flint/{room_name}/lux")
def flint_lux(room_name: str) -> dict[str, Any]:
    """Flint's lux model for a room: sensor health, what each lamp adds, daylight vs sun, and what's applied."""
    _room_or_404(room_name)
    from .lux import learn

    cfg = runtime.rooms[room_name]
    out = learn(runtime.echo.load_slots(room_name), list(cfg.bulbs))
    house = runtime.house_model()
    rm = house.rooms.get(room_name) if house else None
    out["sensor"]["entity"] = cfg.lux_sensor
    out["sensor"]["placement"] = "indoor"
    out["outdoor_sensor"] = runtime.settings.get("outdoor_lux_sensor") or None
    out["applied"] = {
        "lux_base": rm.lux_base if rm else None,
        "daylight": rm.daylight.model_dump() if rm and rm.daylight else None,
        "gains": {r: (rm.lights[r].lux_gain if rm and r in rm.lights else None) for r in cfg.bulbs},
    }
    out["configured_gains"] = {r: cfg.bulb_lux_gain.get(r) for r in cfg.bulbs}
    inp = runtime.current_inputs(room_name)
    if house:
        from .resolver import standard_darkness

        d, note = standard_darkness(house, cfg, inp)
        out["now"] = {"lux": inp.ambient_lux, "lux_source": inp.lux_source, "sun": inp.sun_elev, "darkness": round(d, 2), "note": note}
    return out


@app.post("/api/flint/{room_name}/lux/apply")
async def flint_lux_apply(room_name: str) -> dict[str, Any]:
    """Write the learned lux calibration into the house model (validated; locked values refuse)."""
    _room_or_404(room_name)
    from .lux import learn

    cfg = runtime.rooms[room_name]
    m = learn(runtime.echo.load_slots(room_name), list(cfg.bulbs))
    patch: dict[str, Any] = {}
    if m["lamps"].get("ok"):
        patch["lux_base"] = m["lamps"]["base_lux"]
        patch["lights"] = {r: {"lux_gain": g} for r, g in m["lamps"]["gains"].items() if g is not None}
    if m["daylight"].get("ok"):
        patch["daylight"] = {"A": m["daylight"]["A"], "B": m["daylight"]["B"]}
    if not patch:
        raise HTTPException(400, "nothing learned yet: import more history first")
    return await house_model_patch(HousePatchRequest(patch={"rooms": {room_name: patch}}))


@app.get("/api/rooms/{room_name}/grid")
def room_grid(room_name: str) -> dict[str, Any]:
    """Preview: what every light does for each darkness level x presence situation, right now."""
    _room_or_404(room_name)
    house = runtime.house_model()
    if not house:
        raise HTTPException(400, "house model invalid; fix it first")
    cfg = runtime.rooms[room_name]
    base = runtime.current_inputs(room_name)
    now = datetime.now()
    zones = list(cfg.presence.zones)
    situations = [("away", False, {})] + [("room", True, {z: False for z in zones})] + \
                 [(f"zone:{z}", True, {zz: zz == z for zz in zones}) for z in zones]
    levels = [("bright", 0.0), ("dim", 0.5), ("dark", 1.0)]
    cells = {}
    for sname, occ, zmap in situations:
        for lname, d in levels:
            inp = base.model_copy(update={"occupied": occ, "zones": zmap, "darkness": d, "media_state": "off",
                                          "bedtime": False, "learned_state": None})
            ev = resolve_room(cfg, runtime.schemas, inp, now, house=house, overlay_weights={})
            cells[f"{sname}|{lname}"] = {r: e.brightness_pct for r, e in ev.roles.items()}
    owners = {r: house.owner(room_name, r)[0] for r in cfg.bulbs}
    return {"situations": [s[0] for s in situations], "levels": [l[0] for l in levels], "cells": cells,
            "lights": list(cfg.bulbs), "owners": owners,
            "zone_modes": {z: house.rooms[room_name].zones.get(z).mode if z in house.rooms[room_name].zones else "join"
                           for z in zones}}


@app.get("/api/rooms/{room_name}/day")
def room_day(room_name: str) -> dict[str, Any]:
    """A day at a glance, and its shape: the sun, the room's light, what your lights usually do, and what Lantern would
    do with someone in (the engine itself, on a day with no light reading). Plus what was learned about both."""
    _room_or_404(room_name)
    house = runtime.house_model()
    if not house:
        raise HTTPException(400, "house model invalid; fix it first")
    rhythm, curve, step = house.rooms[room_name].rhythm, house.curve, 15
    now = datetime.now(runtime.datalab.tz())
    today = now.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    lux: dict[int, list[float]] = {}
    slots = runtime.echo.load_slots(room_name)[-14 * 288:]
    for sl in slots:
        if sl.get("lux_in") is not None:
            lux.setdefault(sl["minute_of_day"] // step, []).append(float(sl["lux_in"]))
    got, plan, pts = runtime.shape.learned(room_name), Charts(runtime, room_name), []
    for k in range(1440 // step):
        t = today + timedelta(minutes=k * step)
        pts.append({"minute": k * step, "t": t.strftime("%H:%M"), "sun_elev": runtime.sun_at(t),
                    "lux": round(median(lux[k]), 1) if k in lux else None, "usual": got["usual"][k], "light": plan.plan(t),
                    "top": round(min(brightest(k * step, curve, rhythm), night_lid(k * step, curve)), 1)})
    return {"points": pts, "rhythm": rhythm, "flat": curve.max_pct,
            "learned": {k: got.get(k) for k in ("ok", "days", "hours", "shape", "shares", "by_machine")},
            "night": {"from": curve.night_from, "to": curve.night_to, "cap": curve.night_max_pct,
                      "wind_down": curve.wind_down_min, "wake_up": curve.wake_up_min, "learned": got["night"]},
            "lux_days": len({s["slot"][:10] for s in slots}), "now_minute": now.hour * 60 + now.minute}


@app.post("/api/rooms/{room_name}/day")
async def room_day_set(room_name: str, body: DayBody) -> dict[str, Any]:
    """Give the room its own day: learned, drawn by hand, or flat again."""
    _room_or_404(room_name)
    path = f"rooms.{room_name}.rhythm"
    if body.dismiss:
        runtime.shape.dismiss(room_name)
    elif body.night:
        night = runtime.shape.learned(room_name)["night"]
        if not night:
            raise HTTPException(400, "There aren't enough nights on record yet.")
        await house_model_patch(HousePatchRequest(patch={"curve": {"night_from": night["from"], "night_to": night["to"]}}))
    elif body.flat:
        await house_model_patch(HousePatchRequest(reset_paths=[path]))
    else:
        try:
            patch = runtime.shape.patch(room_name) if body.learned else {"rhythm": body.rhythm}
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        await house_model_patch(HousePatchRequest(patch={"rooms": {room_name: patch}}))
        await asyncio.to_thread(runtime.found.room, room_name)
        runtime.states.refresh(room_name)  # shares of normal move when normal does
    return await asyncio.to_thread(room_day, room_name)


def _charts(room_name: str, light: str | None) -> Charts:
    _room_or_404(room_name)
    if light and light not in runtime.rooms[room_name].bulbs:
        raise HTTPException(404, f"Unknown light: {light}")
    return Charts(runtime, room_name, light or None)


@app.get("/api/rooms/{room_name}/charts/days")
def charts_days(room_name: str, end: str | None = None, days: int = 1, light: str | None = None) -> dict[str, Any]:
    """Planned and actual light, day by day, up to and including `end` (default today)."""
    c = _charts(room_name, light)
    if days not in (1, 7):
        raise HTTPException(400, "days must be 1 or 7")
    today = parse_day(None, runtime.datalab.tz())
    try:
        out = c.days(parse_day(end, runtime.datalab.tz()), days)
    except (ValueError, OverflowError):
        raise HTTPException(400, "end must be a date, YYYY-MM-DD")
    return {**out, "today": today.isoformat()}


@app.get("/api/rooms/{room_name}/charts/year")
def charts_year(room_name: str, year: int | None = None, light: str | None = None) -> dict[str, Any]:
    """A year by week and hour, planned and actual, and hours of use per month against the year before."""
    c = _charts(room_name, light)
    if year is not None and not 1971 <= year <= 2100:
        raise HTTPException(400, "year must be 1971 to 2100")
    return c.year(year or parse_day(None, runtime.datalab.tz()).year)


@app.get("/api/house/seasonal")
async def seasonal_get() -> dict[str, Any]:
    assert runtime is not None
    return {"effective": SeasonalConfig.from_settings(runtime.seasonal_settings()).__dict__ | {"extra": None},
            "from_settings_yaml": runtime.settings.get("seasonal") or {},
            "overrides": runtime.seasonal_overrides(), "limits": SEASONAL_LIMITS,
            "locks": runtime.seasonal_locks()}


@app.post("/api/house/seasonal")
async def seasonal_tune(req: SeasonalTuneRequest) -> dict[str, Any]:
    """Tune the seasonal lift live. Saved in the database (overrides settings.yaml).

    Locked settings can't be changed (by you, a reset, or any future auto-tune) until unlocked: send
    {"locks": {"key": false}} first. A reset keeps locked values.
    """
    assert runtime is not None
    prior_locks = set(runtime.seasonal_locks())
    locks = set(prior_locks)
    for k, on in req.locks.items():
        if k not in SEASONAL_LIMITS and k not in ("enabled", "day_start", "day_end"):
            raise HTTPException(400, f"unknown seasonal setting {k!r}")
        (locks.add if on else locks.discard)(k)
    current = runtime.seasonal_overrides()
    if req.reset:
        effective = SeasonalConfig.from_settings(runtime.seasonal_settings()).__dict__
        merged: dict[str, Any] = {k: effective[k] for k in locks}  # locked values survive a reset
    else:
        # "set it and lock it" in one request is fine; only locks that already existed (and stay) block edits
        blocked = sorted(k for k in req.values if k in prior_locks and k in locks)
        if blocked:
            raise HTTPException(423, f"locked: {', '.join(blocked)} (unlock first)")
        try:
            merged = {**current, **clean_overrides(req.values)}
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, str(exc))
    runtime.echo.save_model("_house", "seasonal_overrides", json.dumps(merged))
    runtime.echo.save_model("_house", "seasonal_locks", json.dumps(sorted(locks)))
    out = await asyncio.to_thread(datalab_year)
    out["locks"] = sorted(locks)
    return out


@app.get("/api/datalab/{room_name}/together")
def datalab_together(room_name: str) -> dict[str, Any]:
    """What goes together: per signal, what's usually true with it, its usual times, and how likely it is now."""
    _room_or_404(room_name)
    from .together import analyse

    slots = runtime.echo.load_slots(room_name)
    return analyse(slots, now=datetime.now(runtime.datalab.tz()).replace(tzinfo=None))


@app.post("/api/datalab/import")
async def datalab_import(req: ImportRequest) -> dict[str, Any]:
    """Pull recorder history (+ long-term lux statistics) from HA, then rebuild every room's grid and model."""
    assert runtime is not None
    if not runtime.bridge.configured:
        raise HTTPException(400, "Home Assistant is not connected")
    if runtime.datalab.status.get("state") == "importing":
        return runtime.datalab.status
    asyncio.create_task(runtime.datalab.import_history(days=max(1, min(req.days, 365))))
    return {"state": "importing", "days": req.days}


@app.post("/api/datalab/{room_name}/rebuild")
async def datalab_rebuild(room_name: str) -> dict[str, Any]:
    assert runtime is not None
    if room_name not in runtime.rooms:
        raise HTTPException(404, f"Unknown room: {room_name}")
    return await runtime.datalab.redo(room_name)



# ============================================================================ the house structure (DB)
class RoomCreate(BaseModel):
    room: str
    friendly_name: str = ""
    lights: dict[str, list[str]] = {}
    presence: list[str] = []
    lux_sensor: str | None = None
    media_sensor: str | None = None
    media_sensors: list[str] = []
    zones: dict[str, dict[str, Any]] = {}


class RoomUpdate(BaseModel):
    friendly_name: str | None = None
    lux_sensor: str | None = None
    lux_peak_sensor: str | None = None
    media_sensors: list[str] | None = None
    media_kinds: dict[str, str] | None = None
    presence: list[str] | None = None
    keep: list[str] | None = None
    doors: list[str] | None = None
    clear_delay_seconds: int | None = None
    asleep_delay_seconds: int | None = None  # below zero: the same as when awake
    long_after_minutes: int | None = Field(None, ge=1, le=240)
    long_delay_seconds: int | None = None    # below zero: no different
    bedtime_entity: str | None = None


class ZoneCreate(BaseModel):
    name: str
    presence: list[str] = []
    lights: list[str] = []
    mode: str | None = None


class ZoneUpdate(BaseModel):
    presence: list[str] | None = None
    lights: list[str] | None = None
    mode: str | None = None
    idle_pct: float | None = None


class LightAdd(BaseModel):
    entity: str
    name: str | None = None
    zone: str = "room"


class LightMove(BaseModel):
    light: str
    zone: str


class LightMerge(BaseModel):
    groups: list[str]
    name: str | None = None


def _structure_change(fn, *args, **kwargs) -> dict[str, Any]:
    assert runtime is not None
    try:
        fn(*args, **kwargs)
    except KeyError as exc:
        raise HTTPException(404, f"not found: {exc}")
    except StructureError as exc:
        raise HTTPException(400, str(exc))
    runtime.reload()
    return {"ok": True, "rooms": runtime.structure.rooms_raw(), "errors": runtime.structure_errors}


@app.get("/api/house/structure")
async def house_structure() -> dict[str, Any]:
    """Every room as stored: light groups, zones, sensors. The database is the source of truth."""
    assert runtime is not None
    return {"rooms": runtime.structure.rooms_raw(), "errors": runtime.structure_errors, "left_alone": runtime.groups_here(),
            "controls": {a: c["entity"] for a, c in runtime.controls.made.items()},
            "in_use": {r: c["entity"] for r, c in runtime.in_use.made.items()},
            "migrated": runtime.echo.get_structure("meta").get("migrated", {}).get("items", [])}


@app.get("/api/house/entities")
async def house_entities() -> dict[str, Any]:
    """Everything in Home Assistant that a room can use, by kind (for pickers)."""
    assert runtime is not None
    out: dict[str, list[dict[str, Any]]] = {"lights": [], "presence": [], "lux": [], "media": [], "doors": [], "switches": [], "trackers": []}
    names = {w for cfg in runtime.rooms.values() for w in room_words(cfg)}
    own = {c["entity"] for c in runtime.in_use.made.values()}  # a room would keep itself in use
    used = {e: r for e, (r, _) in runtime.lights().items()}
    for eid, st in sorted(runtime.bridge.states.items()):
        kind = classify(eid, st) or sensor_kind(eid, st, names)
        if kind and eid not in own:
            name = (st.get("attributes") or {}).get("friendly_name") or eid
            if kind == "lights" and (n := len(bulbs_of(eid, runtime.bridge.states))) > 1:
                name += f" (group of {n})"
            row = {"entity_id": eid, "name": name, "room": used.get(eid)}
            if kind == "lux":  # e.g. an ESPHome "24h max": describes another sensor, so never the room's main one
                row["summary"] = lux_summary(eid)
            out[kind].append(row)
    return {"connected": runtime.bridge.connected, **out}


@app.get("/api/house/areas/{area_id}/propose")
async def house_area_propose(area_id: str) -> dict[str, Any]:
    """A filled-in room for an HA area, to confirm before it's created."""
    assert runtime is not None
    if not runtime.bridge.connected:
        raise HTTPException(400, "Home Assistant not connected")
    areas, devices, entities = await runtime.bridge.fetch_registries()
    area = next((a for a in areas if a["area_id"] == area_id), None)
    if not area:
        raise HTTPException(404, f"no HA area {area_id!r}")
    ents = area_entities(area_id, devices, entities, runtime.bridge.states)
    return propose_room(area.get("name") or area_id, ents, runtime.bridge.states, set(runtime.rooms))


@app.post("/api/house/rooms")
async def house_room_add(req: RoomCreate) -> dict[str, Any]:
    return _structure_change(runtime.structure.add_room, req.room, req.friendly_name, req.lights, req.presence,
                             req.lux_sensor, ([req.media_sensor] if req.media_sensor else []) + req.media_sensors, req.zones)


@app.patch("/api/house/rooms/{room_name}")
async def house_room_update(room_name: str, req: RoomUpdate) -> dict[str, Any]:
    out = _structure_change(runtime.structure.update_room, room_name, **req.model_dump())
    if req.media_kinds:  # the history has to be told apart the same way
        runtime._start(runtime.look_back({room_name}), "players")
    return out


@app.delete("/api/house/rooms/{room_name}")
async def house_room_remove(room_name: str) -> dict[str, Any]:
    """Flint lets go of the room's lights (hands-off, not turned off). History and settings are kept."""
    out = _structure_change(runtime.structure.remove_room, room_name)
    runtime.places.forget(room_name)
    if runtime.bridge.connected:
        with suppress(Exception):  # the room is gone either way
            await runtime.controls.remove_all(room_name)
            await runtime.in_use.remove(room_name)
    return out


@app.post("/api/house/rooms/{room_name}/zones")
async def house_zone_add(room_name: str, req: ZoneCreate) -> dict[str, Any]:
    return _structure_change(runtime.structure.add_zone, room_name, req.name, req.presence, req.lights, req.mode)


@app.patch("/api/house/rooms/{room_name}/zones/{zone}")
async def house_zone_update(room_name: str, zone: str, req: ZoneUpdate) -> dict[str, Any]:
    return _structure_change(runtime.structure.update_zone, room_name, zone, **req.model_dump())


@app.delete("/api/house/rooms/{room_name}/zones/{zone}")
async def house_zone_remove(room_name: str, zone: str) -> dict[str, Any]:
    out = _structure_change(runtime.structure.remove_zone, room_name, zone)
    runtime.places.forget(f"{room_name}/{zone}")
    if runtime.bridge.connected:
        with suppress(Exception):  # the spot is gone either way
            await runtime.controls.remove_all(f"{room_name}/{zone}")
    return out


@app.post("/api/house/rooms/{room_name}/lights")
async def house_light_add(room_name: str, req: LightAdd) -> dict[str, Any]:
    try:
        runtime.check_new_light(req.entity)
    except StructureError as exc:
        raise HTTPException(400, str(exc))
    return _structure_change(runtime.structure.add_light, room_name, req.entity, req.name, req.zone, runtime.bridge.states)


@app.delete("/api/house/rooms/{room_name}/lights/{group}")
async def house_light_remove(room_name: str, group: str) -> dict[str, Any]:
    return _structure_change(runtime.structure.remove_light, room_name, group)


@app.post("/api/house/rooms/{room_name}/lights/ungroup")
async def house_light_ungroup(room_name: str) -> dict[str, Any]:
    """Take out the groups that only repeat lights this room has, keeping every bulb."""
    here = runtime.groups_here().get(room_name)
    if not here:
        raise HTTPException(409, "There are no doubled lights here any more")
    mine = {e for e in runtime.left_alone if runtime.lights().get(e, ("",))[0] == room_name}
    return _structure_change(runtime.structure.ungroup, room_name, mine, here["missing"], runtime.bridge.states)


@app.post("/api/house/rooms/{room_name}/lights/move")
async def house_light_move(room_name: str, req: LightMove) -> dict[str, Any]:
    return _structure_change(runtime.structure.move_light, room_name, req.light, req.zone)


@app.post("/api/house/rooms/{room_name}/lights/merge")
async def house_light_merge(room_name: str, req: LightMerge) -> dict[str, Any]:
    return _structure_change(runtime.structure.merge_lights, room_name, req.groups, req.name)


@app.post("/api/house/rooms/{room_name}/lights/{group}/split")
async def house_light_split(room_name: str, group: str) -> dict[str, Any]:
    return _structure_change(runtime.structure.split_lights, room_name, group, runtime.bridge.states)


@app.get("/api/house/areas")
async def house_areas() -> dict[str, Any]:
    """Phase 0: Home Assistant's areas vs the rooms Lantern is set up for (read-only)."""
    assert runtime is not None
    if not runtime.bridge.connected:
        return {"available": False, "reason": "Home Assistant not connected", "rooms": sorted(runtime.rooms)}
    try:
        areas, devices, entities = await runtime.bridge.fetch_registries()
    except Exception as exc:
        return {"available": False, "reason": f"Could not read HA areas: {exc}", "rooms": sorted(runtime.rooms)}
    return {"available": True, **house_overview(areas, devices, entities, runtime.bridge.states, runtime.rooms)}


@app.get("/api/storage")
async def storage() -> dict[str, Any]:
    """How big the database is, what's in it, and how long each table is kept."""
    assert runtime is not None
    rep = runtime.echo.storage_report()
    rep["retention_days"] = {**rep["retention_days"], "ha_history": runtime.settings["detail_days"],
                             "slots (5-min grid)": runtime.settings["detail_days"],
                             "slot_archive": runtime.settings["history_days"], "corrections": "forever", "intention_log": "forever", "hourly": "forever",
                             "seasonal": "forever (tiny)",
                             "lts_hourly": "forever (tiny)"}
    return rep


def run() -> None:
    settings = _load_settings()
    uvicorn.run("lantern.main:app", host=settings["host"], port=settings["port"], reload=False)


if __name__ == "__main__":
    run()
