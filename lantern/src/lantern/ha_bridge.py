"""Home Assistant WebSocket & REST Bridge with Context Attribution and Dry-Run support."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable

import httpx
import websockets

from .models import RoleEvaluation

logger = logging.getLogger("lantern.ha_bridge")

RECONNECT_SECONDS = 10
RETRY_SECONDS = 15  # before a light command that failed is tried again
LEVEL_KEYS = {"brightness", "brightness_pct", "brightness_step", "brightness_step_pct", "white", "profile", "effect"}
LATE_SECONDS = 5.0  # a bulb may report where a fade was this long ago (or, for a slow fade, a quarter of its length)
ECHO_SECONDS = 2.0  # after someone changes a light, a bulb may still report where our own fade had got to
_clock = time.monotonic
SECOND_AFTER = 0.3  # between a brightness that's there and the colour that follows it
COLOUR_KEYS = {"color_temp", "color_temp_kelvin", "kelvin", "rgb_color", "rgbw_color", "rgbww_color", "hs_color", "xy_color",
               "color_name", "profile", "effect"}


class HABridge:
    """Flint's link to Home Assistant: reads states, sends light commands (or only logs them in dry run)."""

    def __init__(
        self,
        ha_url: str = "",
        ha_token: str = "",
        dry_run: bool = True,
        on_external_light_change: Callable[..., None] | None = None,
        on_state_change: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        # Auto-detect Supervisor inside Home Assistant Apps (Add-ons)
        sup_token = os.environ.get("SUPERVISOR_TOKEN", "")
        if sup_token and not ha_url:
            self.ha_url = "http://supervisor/core"
            self.ha_token = sup_token
        else:
            self.ha_url = ha_url.rstrip("/")
            self.ha_token = ha_token

        self.dry_run = dry_run
        self.connected = False
        self._http: httpx.AsyncClient | None = None
        self.states: dict[str, dict[str, Any]] = {}
        self._missed: list[dict[str, Any]] = []  # what happened to the lights while out of touch
        self._on_external_light_change = on_external_light_change
        self._stop = False
        self._not_before: dict[str, float] = {}  # entity -> when to try again after a command that failed
        # Last payload we sent per entity: only resend when the target actually changes.
        # Flint never re-asserts an unchanged target, so it can't get into a write war with another controller.
        self._last_sent: dict[str, tuple[str, dict[str, Any]]] = {}
        self._fading_until: dict[str, float] = {}  # entity -> when the fade we asked for is done
        # Recognising our own changes. HA's REST API won't take a caller-chosen context id, so we use
        # (1) the HA user id our token belongs to, and (2) a short window after each command where a
        # brightness matching what we just sent is ours.
        self.own_user_id: str | None = None
        self._recent_cmd: dict[str, tuple[float, int]] = {}  # entity -> (monotonic time, brightness %)
        # A bulb can report its progress all the way through a slow fade: entity -> (fade end, from %, to %)
        self._fades: dict[str, tuple[float, float, int, int, float]] = {}  # entity -> began, length, from, to, over by
        self._theirs: dict[str, tuple[float, int]] = {}  # entity -> when someone last set it, and to what
        self._set_by: dict[str, str] = {}  # entity -> who last set its level (see classify_context, or 'lantern')
        self._for_someone: set[str] = set()  # lights whose level someone chose, on Lantern's own page
        self._calls: dict[str, set[str]] = {}  # context id -> what a light was told: "level", "colour", or nothing but on
        self._last_on: dict[str, int] = {}     # entity -> the level it was last on at: what it comes back to
        self._second: dict[str, asyncio.Task] = {}  # entity -> the colour that follows once the brightness is there
        self._on_state_change = on_state_change
        self.time_zone: str | None = None
        self.latitude: float | None = None
        self.longitude: float | None = None

    @property
    def configured(self) -> bool:
        return bool(self.ha_url and self.ha_token)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.ha_token}",
            "Content-Type": "application/json",
        }

    def _client(self) -> httpx.AsyncClient:
        """One connection for everything. Setting one up is slow, and the lights would wait for it, one by one."""
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(timeout=10.0)
        return self._http

    async def close(self) -> None:
        self._stop = True
        for t in list(self._second.values()):
            t.cancel()
        if self._http:
            await self._http.aclose()

    def ws_url(self) -> str:
        if "supervisor/core" in self.ha_url:
            return "ws://supervisor/core/websocket"
        return self.ha_url.replace("https://", "wss://").replace("http://", "ws://") + "/api/websocket"

    async def _ws_auth(self, ws: Any) -> None:
        auth_req = json.loads(await ws.recv())
        if auth_req.get("type") == "auth_required":
            await ws.send(json.dumps({"type": "auth", "access_token": self.ha_token}))
            auth_res = json.loads(await ws.recv())
            if auth_res.get("type") != "auth_ok":
                raise RuntimeError(f"HA WebSocket auth failed: {auth_res}")

    async def ws_command(self, payload: dict[str, Any], timeout: float = 60.0) -> Any:
        """One-shot WebSocket command (own connection), e.g. recorder/statistics_during_period."""
        async with websockets.connect(self.ws_url(), max_size=64 * 1024 * 1024) as ws:
            await self._ws_auth(ws)
            await ws.send(json.dumps({"id": 1, **payload}))
            while True:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=timeout))
                if msg.get("id") == 1 and msg.get("type") == "result":
                    if not msg.get("success"):
                        raise RuntimeError(f"HA command {payload.get('type')} failed: {msg.get('error')}")
                    return msg.get("result")

    async def fetch_time_zone(self) -> str | None:
        if not self.configured:
            return None
        resp = await self._client().get(f"{self.ha_url}/api/config", headers=self._headers())
        resp.raise_for_status()
        cfg = resp.json()
        self.time_zone = cfg.get("time_zone")
        self.latitude = cfg.get("latitude")
        self.longitude = cfg.get("longitude")
        return self.time_zone

    async def fetch_history(
        self, entity_ids: list[str], start: datetime, end: datetime, chunk_hours: int = 24,
    ) -> list[dict[str, Any]]:
        """Recorder history for entities between start and end (UTC-aware), fetched a day at a time."""
        out: list[dict[str, Any]] = []
        if not self.configured or not entity_ids:
            return out
        t = start
        while t < end:
            t2 = min(end, t + timedelta(hours=chunk_hours))
            resp = await self._client().get(
                f"{self.ha_url}/api/history/period/{t.isoformat()}",
                headers=self._headers(),
                params={"filter_entity_id": ",".join(entity_ids), "end_time": t2.isoformat(),
                        "significant_changes_only": "0"},
                timeout=60.0,
            )
            resp.raise_for_status()
            for series in resp.json() or []:
                out.extend(series)
            t = t2
        return out

    async def fetch_statistics(self, statistic_ids: list[str], start: datetime, end: datetime) -> dict[str, list]:
        """Hourly long-term statistics (mean/min/max) for numeric sensors."""
        if not self.configured or not statistic_ids:
            return {}
        return await self.ws_command({
            "type": "recorder/statistics_during_period",
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
            "statistic_ids": statistic_ids,
            "period": "hour",
            "types": ["mean", "min", "max"],
        }) or {}

    async def fetch_registries(self) -> tuple[list, list, list]:
        """HA's area, device and entity registries (where things physically are)."""
        areas = await self.ws_command({"type": "config/area_registry/list"}) or []
        devices = await self.ws_command({"type": "config/device_registry/list"}) or []
        entities = await self.ws_command({"type": "config/entity_registry/list"}) or []
        return areas, devices, entities

    def is_own_change(self, entity_id: str, ctx: dict[str, Any], new_bri: int) -> bool:
        if self.own_user_id and ctx.get("user_id"):
            return ctx["user_id"] == self.own_user_id  # a known person is never us, even at a matching level
        if is_adaptive_lighting(ctx):
            return False
        if fade := self._fades.get(entity_id):
            began, length, start, end, over = fade
            late = _clock() - began - max(LATE_SECONDS, length / 4)
            behind = start + (end - start) * min(1.0, max(0.0, late / length if length else float(late > 0)))
            if _clock() < over and late < length and min(behind, end) - 2 <= new_bri <= max(behind, end) + 2:
                return True  # somewhere between where our fade was a moment ago and where it's going
        recent = self._recent_cmd.get(entity_id)
        if recent and _clock() - recent[0] < 15.0 and abs(recent[1] - new_bri) <= 2:
            return True
        return False

    async def fetch_initial_states(self) -> None:
        if not self.configured:
            return
        resp = await self._client().get(f"{self.ha_url}/api/states", headers=self._headers())
        resp.raise_for_status()
        fresh = {st["entity_id"]: st for st in resp.json()}
        self.take_snapshot(fresh)
        logger.info("Loaded %d HA entity states", len(fresh))

    def take_snapshot(self, fresh: dict[str, dict[str, Any]]) -> None:
        """Everything as it is now. Recorded too: a sensor that died while we weren't listening sends no event."""
        for entity_id in self.states.keys() - fresh.keys():
            self._gone(entity_id)
        self._missed = [{"entity_id": e, "old_state": self.states[e], "new_state": st} for e, st in fresh.items()
                        if e.startswith("light.") and e in self.states
                        and _extract_bri_pct(self.states[e]) != _extract_bri_pct(st)]
        self.states.update(fresh)
        later = {c["entity_id"] for c in self._missed}
        for entity_id, st in fresh.items():
            if entity_id not in later:
                self._capture(entity_id, st)

    def _gone(self, entity_id: str) -> None:
        """Removed or renamed in Home Assistant: whatever it last said is no longer true."""
        old = self.states.get(entity_id)
        if not old or old.get("state") == "unavailable":
            return
        now = datetime.now(timezone.utc).isoformat()
        self.states[entity_id] = {**old, "state": "unavailable", "last_changed": now, "last_updated": now, "gone": True}
        self._capture(entity_id, self.states[entity_id])

    async def run_ws_loop(self) -> None:
        """Maintain WebSocket subscription to HA state_changed events."""
        if not self.configured:
            logger.info("No HA URL/token configured; running in standalone sandbox mode.")
            return

        while not self._stop:
            try:
                try:
                    await self.fetch_time_zone()
                except Exception as exc:
                    logger.warning("Could not read HA time zone (%s); using system local time", exc)
                async with websockets.connect(self.ws_url()) as ws:
                    await self._ws_auth(ws)
                    # Listen first, then ask how everything is: the other way round, what changes in between is lost.
                    await ws.send(json.dumps({"id": 1, "type": "auth/current_user"}))
                    await ws.send(json.dumps({"id": 2, "type": "subscribe_events", "event_type": "state_changed"}))
                    # What a light was asked for, not just what it did. Refused without admin rights: then it's a good guess.
                    await ws.send(json.dumps({"id": 4, "type": "subscribe_events", "event_type": "call_service"}))
                    early = []
                    while not early or early[-1].get("id") != 2:
                        early.append(json.loads(await ws.recv()))
                    await self.fetch_initial_states()
                    await ws.send(json.dumps({"id": 3, "type": "ping"}))  # what comes before the answer may be older than that
                    catching_up = True
                    self.connected = True
                    missed, self._missed = self._missed, []
                    for change in missed:  # someone used a light while we weren't listening: that still counts
                        self._handle_state_event(change)
                    while not self._stop:
                        msg = early.pop(0) if early else json.loads(await ws.recv())
                        if msg.get("type") == "pong":
                            catching_up = False
                        elif msg.get("id") == 1 and msg.get("type") == "result":
                            self.own_user_id = (msg.get("result") or {}).get("id")
                            logger.info("Lantern acts as Home Assistant user %s", self.own_user_id)
                        elif msg.get("type") == "event" and msg.get("id") == 4:
                            self._heard_call(msg.get("event") or {})
                        elif msg.get("id") == 4 and msg.get("type") == "result" and not msg.get("success"):
                            logger.info("Can't see what lights are asked for, so a switch-on is told from a new level by the level itself")
                        elif msg.get("type") == "event":
                            data = msg.get("event", {}).get("data", {})
                            if not (catching_up and self._known(data)):
                                self._handle_state_event(data)
            except Exception as exc:
                self.connected = False
                logger.warning("HA WebSocket disconnected (%s); retrying in %ss", exc, RECONNECT_SECONDS)
                await asyncio.sleep(RECONNECT_SECONDS)

    def _known(self, data: dict[str, Any]) -> bool:
        """Already part of what we were told when we asked how everything is."""
        new, have = data.get("new_state"), self.states.get(data.get("entity_id") or "")
        try:
            return bool(new and have) and (datetime.fromisoformat(new["last_updated"]) <= datetime.fromisoformat(have["last_updated"]))
        except (KeyError, TypeError, ValueError):
            return False

    def _heard_call(self, event: dict[str, Any]) -> None:
        """Remember what a light was asked for: a scene or a slider says how bright, a plain switch doesn't."""
        data, ctx = event.get("data") or {}, (event.get("context") or {}).get("id")
        if data.get("domain") != "light" or data.get("service") not in ("turn_on", "toggle") or not ctx:
            return
        given = {k for k, v in (data.get("service_data") or {}).items() if v is not None}
        asked = self._calls.setdefault(ctx, set())  # a group passes it on to its bulbs, with the same id
        asked |= {what for what, keys in (("level", LEVEL_KEYS), ("colour", COLOUR_KEYS)) if given & keys}
        while len(self._calls) > 200:
            self._calls.pop(next(iter(self._calls)))

    def _what_changed(self, entity_id: str, old: dict[str, Any] | None, new: dict[str, Any], old_bri: int, new_bri: int,
                      kind: str, asked: set[str] | None) -> tuple[bool, dict[str, Any] | None]:
        """(did they choose this level?, the colour they chose or None)"""
        came_on = old_bri == 0 < new_bri
        if not came_on:
            level = True
        elif asked is not None:
            level = "level" in asked
        else:  # no way to know but by the level: a light that's just switched on comes back as it was, or at full
            level = kind == "user" and min(abs(new_bri - 100), abs(new_bri - self._last_on.get(entity_id, 100))) > 2
        was, now = _colour(old), _colour(new)
        if not now or not new_bri:
            return level, None
        if asked is not None:
            chose = "colour" in asked and (came_on or was != now)
        elif came_on or not was:
            chose = False
        elif kind == "user":
            chose = _colour_far(was, now, 100)
        else:  # a remote, or the bulb rounding what we sent it, or still fading: only a clear step away from ours counts
            _, sent = self._last_sent.get(entity_id) or (None, {})
            ours = _colour({"state": "on", "attributes": sent})
            fading = _clock() < self._fading_until.get(entity_id, 0.0) + LATE_SECONDS
            chose = bool(ours) and not fading and not _colour_far(was, ours, 150) and _colour_far(was, now, 250)
        return level, now if chose else None

    def _handle_state_event(self, data: dict[str, Any]) -> None:
        entity_id = data.get("entity_id")
        new_state = data.get("new_state")
        old_state = data.get("old_state")
        if not entity_id:
            return
        if not new_state:
            self._gone(entity_id)
            return
        self.states[entity_id] = new_state
        if not entity_id.startswith("light."):
            self._capture(entity_id, new_state)
            return

        ctx = new_state.get("context", {}) or {}
        new_bri = _extract_bri_pct(new_state)
        old_bri = _extract_bri_pct(old_state) if old_state else new_bri
        own = self.is_own_change(entity_id, ctx, new_bri)
        if own and new_bri == 0 < old_bri and self._fades.get(entity_id, (0, 0, 0, 0, 0))[3] > 0 and ctx.get("user_id") != self.own_user_id:
            own = False  # off, on its way up: that's the switch on the wall
        if not own and new_bri != old_bri:  # whatever we were doing with this light is over
            over = _clock() + ECHO_SECONDS
            if fade := self._fades.get(entity_id):
                self._fades[entity_id] = (*fade[:4], min(fade[4], over))
            if recent := self._recent_cmd.get(entity_id):
                self._recent_cmd[entity_id] = (min(recent[0], over - 15.0), recent[1])
        kind, actor = classify_context(ctx)
        # A bulb dropping off the network or coming back isn't anyone's decision
        dropout = any((s or {}).get("state") in ("unavailable", "unknown") for s in (old_state, new_state))
        if dropout:
            self._set_by.pop(entity_id, None)
            self._last_sent.pop(entity_id, None)  # it comes back however it likes: tell it again
        elif abs(new_bri - old_bri) > 2 or (new_bri == 0) != (old_bri == 0):
            # Smaller moves are the bulb rounding its own report: the level still belongs to whoever set it
            self._set_by[entity_id] = kind if not own else "user" if entity_id in self._for_someone else "lantern"
        theirs = self._theirs.get(entity_id)
        if own and theirs and _clock() - theirs[0] < ECHO_SECONDS and abs(new_bri - theirs[1]) > 2:
            self.forget([entity_id])  # what we'd just asked for got there after what they did: put theirs back
        by = self._set_by.get(entity_id)
        self._capture(entity_id, {**new_state, "_by": by} if by else new_state)

        if not (own or dropout) and self._on_external_light_change:
            level, colour = self._what_changed(entity_id, old_state, new_state, old_bri, new_bri, kind, self._calls.get(ctx.get("id", "")))
            if new_bri != old_bri or colour:
                self._on_external_light_change(entity_id, old_bri, new_bri, kind, actor, ctx.get("id", ""), level=level, colour=colour)
        if new_bri and not dropout:
            self._last_on[entity_id] = new_bri

    def is_there(self, entity_id: str, level: int, colour: dict[str, Any] | None = None) -> None:
        """Someone put it there, and there it may stay: nothing to send until it should be somewhere else."""
        _, was = self._last_sent.get(entity_id) or (None, {})
        self._theirs[entity_id] = (_clock(), level)
        self._stop_second(entity_id)
        self._fading_until.pop(entity_id, None)
        if level <= 0:
            self._last_sent[entity_id] = ("turn_off", {"entity_id": entity_id})
            return
        payload = {**{k: v for k, v in was.items() if not (colour and k in ("color_temp_kelvin", "rgb_color"))}, **(colour or {}),
                   "entity_id": entity_id}
        if "brightness_pct" in was or (self.states.get(entity_id) or {}).get("attributes", {}).get("brightness") is not None:
            payload["brightness_pct"] = level
        self._last_sent[entity_id] = ("turn_on", payload)

    def _capture(self, entity_id: str, state: dict[str, Any]) -> None:
        if not self._on_state_change:
            return
        try:
            self._on_state_change(entity_id, state)
        except Exception as exc:  # never let capture break the event loop
            logger.warning("state capture failed for %s: %s", entity_id, exc)

    async def apply_role(self, eval_role: RoleEvaluation, transition_seconds: int = 3) -> list[dict[str, Any]]:
        """Dispatch capability-safe light service calls (or dry-run log payloads)."""
        commands, calls = self.plan_role(eval_role, transition_seconds)
        await asyncio.gather(*calls)  # together, or a room comes on one lamp at a time
        return commands

    def plan_role(self, eval_role: RoleEvaluation, transition_seconds: int = 3) -> tuple[list[dict[str, Any]], list[Any]]:
        """What to say, and the calls that say it, still to be awaited. Worked out in the same breath as the evaluation:
        with anything in between, someone's change could come in and be overruled by what was decided just before it."""
        commands: list[dict[str, Any]] = []
        calls: list[Any] = []
        if eval_role.hands_off:
            return commands, calls  # Standard §5: disabled / ignored lights are never sent anything
        if eval_role.transition_s is not None:
            transition_seconds = eval_role.transition_s
        for entity_id in eval_role.entities:
            if entity_id in eval_role.offline_entities or (self.connected and entity_id not in self.states):
                continue  # out of reach, or Home Assistant doesn't have it any more
            (self._for_someone.add if eval_role.by_person else self._for_someone.discard)(entity_id)

            st = self.states.get(entity_id, {})
            attrs = st.get("attributes", {})
            supported = set(attrs.get("supported_color_modes", []))

            if not eval_role.on or eval_role.brightness_pct <= 0:
                service = "turn_off"
                payload: dict[str, Any] = {"entity_id": entity_id}
                if "onoff" not in supported and supported:
                    payload["transition"] = transition_seconds
            else:
                service = "turn_on"
                payload = {"entity_id": entity_id}
                # Only attach brightness/color if the entity supports more than pure on/off
                if supported and supported != {"onoff"}:
                    if not eval_role.own_level:
                        payload["brightness_pct"] = eval_role.brightness_pct
                    payload["transition"] = transition_seconds
                    if eval_role.color.mode == "kelvin" and eval_role.color.kelvin:
                        if "color_temp" in supported:
                            payload["color_temp_kelvin"] = _within(eval_role.color.kelvin, attrs)
                        elif "rgb" in supported or "xy" in supported:
                            if eval_role.color.rgb:
                                payload["rgb_color"] = list(eval_role.color.rgb)
                    elif eval_role.color.mode == "rgb" and eval_role.color.rgb:
                        if "rgb" in supported or "xy" in supported or "hs" in supported:
                            payload["rgb_color"] = list(eval_role.color.rgb)
                        elif "color_temp" in supported:
                            payload["color_temp_kelvin"] = _within(2200, attrs)

            if service == "turn_off" and st.get("state") == "off":
                self._last_sent.setdefault(entity_id, (service, payload))  # off already: nothing to say
            changed = self._worth_sending(entity_id, service, payload)
            commands.append({
                "domain": "light", "service": service, "data": payload,
                "dry_run": self.dry_run, "sent": changed,
            })
            if not changed:
                continue
            self._last_sent[entity_id] = (service, payload)
            if not self.dry_run and self.configured:
                self._fading_until[entity_id] = _clock() + float(payload.get("transition", 0))
                sent_bri = 0 if service == "turn_off" else int(payload["brightness_pct"]) if "brightness_pct" in payload \
                    else _extract_bri_pct(st) or self._last_on.get(entity_id, 100)
                self._recent_cmd[entity_id] = (_clock(), sent_bri)
                self._fades[entity_id] = (_clock(), float(payload.get("transition", 0)), _extract_bri_pct(st), sent_bri, float("inf"))
                calls.append(self._command(entity_id, service, payload, eval_role.separate))

        return commands, calls

    def _worth_sending(self, entity_id: str, service: str, payload: dict[str, Any]) -> bool:
        """Only what someone could see. And a fade that's under way is left to finish, unless it's now going somewhere else:
        a new command would cut it short."""
        now = _clock()
        if now < self._not_before.get(entity_id, 0.0):
            return False
        was_service, was = self._last_sent.get(entity_id) or (None, {})
        if service != was_service:
            return True
        if service == "turn_off":
            return False
        fading = now < self._fading_until.get(entity_id, 0.0)
        if abs(payload.get("brightness_pct", 100) - was.get("brightness_pct", 100)) > (5 if fading else 0):
            return True
        return not fading and _colour_moved(was, payload)

    def forget(self, entities: Iterable[str]) -> None:
        """Say it again, whatever was said before: someone just asked for it."""
        for e in entities:
            self._stop_second(e)
            for kept in (self._last_sent, self._fading_until, self._not_before):
                kept.pop(e, None)

    def _stop_second(self, entity_id: str) -> None:
        if t := self._second.pop(entity_id, None):
            t.cancel()

    async def _command(self, entity_id: str, service: str, payload: dict[str, Any], separate: bool = False) -> None:
        self._stop_second(entity_id)
        if (self._last_sent.get(entity_id) or (None, None))[1] is not payload:
            return  # someone changed this light in the meantime
        colour = {k: payload[k] for k in ("color_temp_kelvin", "rgb_color") if k in payload}
        if separate and colour and "brightness_pct" in payload:  # half the time for each
            half = payload.get("transition", 0) / 2
            payload = {**{k: v for k, v in payload.items() if k not in colour}, "transition": half}
            self._second[entity_id] = asyncio.create_task(self._then(entity_id, half, {"entity_id": entity_id, "transition": half, **colour}))
        if await self.call("light", service, payload):
            self._not_before.pop(entity_id, None)
        else:  # it never got there, so it isn't done: try again shortly
            self._last_sent.pop(entity_id, None)
            self._recent_cmd.pop(entity_id, None)
            self._not_before[entity_id] = _clock() + RETRY_SECONDS
            self._stop_second(entity_id)

    async def _then(self, entity_id: str, wait: float, payload: dict[str, Any]) -> None:
        await asyncio.sleep(wait + SECOND_AFTER)
        self._second.pop(entity_id, None)
        if (self.states.get(entity_id) or {}).get("state") == "on" and not await self.call("light", "turn_on", payload):
            self._last_sent.pop(entity_id, None)

    async def write_logbook(self, name: str, message: str, entity_id: str | None = None) -> None:
        if self.dry_run or not self.configured:
            return
        payload: dict[str, Any] = {"name": name, "message": message}
        if entity_id:
            payload["entity_id"] = entity_id
        await self.call("logbook", "log", payload)

    async def call(self, domain: str, service: str, payload: dict[str, Any]) -> bool:
        try:
            resp = await self._client().post(
                f"{self.ha_url}/api/services/{domain}/{service}", headers=self._headers(), json=payload, timeout=8.0)
            resp.raise_for_status()
            return True
        except Exception as exc:
            logger.error("Service call %s.%s for %s failed: %s", domain, service, payload.get("entity_id"), exc or type(exc).__name__)
            return False


def _within(kelvin: int, attrs: dict[str, Any]) -> int:
    """As close as this bulb can get. One that's asked for more than it can do may do nothing at all."""
    low, high = attrs.get("min_color_temp_kelvin") or 0, attrs.get("max_color_temp_kelvin") or 0
    return max(low, min(high, kelvin)) if high > low else kelvin


def _colour(state: dict[str, Any] | None) -> dict[str, Any] | None:
    """The colour a light is showing, the way you'd ask for it."""
    attrs = (state or {}).get("attributes") or {}
    if (state or {}).get("state") != "on":
        return None
    if attrs.get("rgb_color") and attrs.get("color_mode") in ("hs", "rgb", "xy", "rgbw", "rgbww"):
        return {"rgb_color": list(attrs["rgb_color"])}
    if attrs.get("color_temp_kelvin"):
        return {"color_temp_kelvin": int(attrs["color_temp_kelvin"])}
    return {"rgb_color": list(attrs["rgb_color"])} if attrs.get("rgb_color") else None


def _colour_far(a: dict[str, Any], b: dict[str, Any], kelvin: int) -> bool:
    x, y = a.get("color_temp_kelvin"), b.get("color_temp_kelvin")
    if x and y:
        return abs(x - y) >= kelvin
    if x or y:
        return True  # from white to a colour, or back
    return max(abs(m - n) for m, n in zip(a["rgb_color"], b["rgb_color"])) >= 20


def _colour_moved(a: dict[str, Any], b: dict[str, Any]) -> bool:
    x, y = a.get("color_temp_kelvin"), b.get("color_temp_kelvin")
    if x and y:
        return abs(x - y) >= 50
    p, q = a.get("rgb_color"), b.get("rgb_color")
    if p and q:
        return max(abs(m - n) for m, n in zip(p, q)) >= 6
    return bool(x or p) != bool(y or q) or bool(x) != bool(y)


def is_adaptive_lighting(ctx: dict[str, Any]) -> bool:
    """Adaptive Lighting marks the context id of everything it does with ':al:'."""
    return ":al:" in str(ctx.get("id") or "")


def classify_context(ctx: dict[str, Any]) -> tuple[str, str]:
    """Who changed a light, from HA's context.

    adaptive_lighting -> the Adaptive Lighting integration (checked first: it can carry a parent or user too)
    user        -> a person in the HA UI/app (context.user_id set)
    automation  -> an automation/script/integration reacting to something (context.parent_id set)
    integration -> no user, no parent: a physical switch/remote, or an add-on/integration calling directly
    """
    if is_adaptive_lighting(ctx):
        return "adaptive_lighting", "adaptive_lighting"
    if ctx.get("user_id"):
        return "user", f"ha_user:{ctx.get('user_id')}"
    if ctx.get("parent_id"):
        return "automation", f"automation(parent={str(ctx.get('parent_id'))[:8]})"
    return "integration", "device_or_integration"


def _extract_bri_pct(state_obj: dict[str, Any] | None) -> int:
    if not state_obj:
        return 0
    if state_obj.get("state") != "on":
        return 0
    bri = (state_obj.get("attributes") or {}).get("brightness")
    if bri is None:
        return 100
    return int(round(float(bri) / 2.55))
