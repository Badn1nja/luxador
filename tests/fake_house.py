"""A pretend Home Assistant with one room, for trying Lantern out without touching a real light.

It speaks the parts of Home Assistant's API that Lantern uses, over real HTTP and WebSocket, so nothing in Lantern is
swapped out. The room behaves like one: lamps light up the room's own sensor, a group follows its bulbs, a bulb that
lost power ignores what it's told, and someone who dims a lamp shows up as that person.

    python tests/fake_house.py       # then start Lantern with the settings it prints
"""

from __future__ import annotations

import asyncio
import json
import math
import random
import socket
import threading
import time
import uuid
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import uvicorn
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect

TOKEN, LANTERN, PERSON = "a-pretend-house", "user-lantern", "user-someone"
TZ = "Europe/London"
CEILING, LAMP, STRIP, SOCKET = BULBS = ["light.studio_ceiling", "light.studio_lamp", "light.studio_strip", "light.studio_socket"]
EVERYTHING, MOOD = "light.studio_all", "light.studio_mood"          # groups, the way Home Assistant makes them
DESK, SOFA = "binary_sensor.studio_desk", "binary_sensor.studio_sofa"
LUX, CAST, TV = "sensor.studio_light", "media_player.studio_cast", "media_player.studio_tv"
GROUPS = {EVERYTHING: BULBS, MOOD: [LAMP, STRIP]}
MODES = {CEILING: ["color_temp"], LAMP: ["color_temp"], STRIP: ["color_temp", "rgb"], SOCKET: ["onoff"]}
GAIN = {CEILING: 0.9, LAMP: 0.35, STRIP: 0.15, SOCKET: 0.1}          # lux each adds at the room's sensor, per percent


class _Datetime(type(datetime)):
    def __instancecheck__(cls, x: Any) -> bool:
        return isinstance(x, datetime)


class Clock:
    """The house's own time. It runs like any clock, and can be moved on."""

    def __init__(self, at: datetime | None = None) -> None:
        self._at, self._since = at or datetime.now(timezone.utc), time.monotonic()

    def utc(self) -> datetime:
        return (self._at + timedelta(seconds=time.monotonic() - self._since)).astimezone(timezone.utc)

    def on(self, **kw: float) -> None:
        self._at += timedelta(**kw)

    def datetime(self) -> type:
        """A stand-in for the datetime class that goes by this clock."""
        clock, home = self, ZoneInfo(TZ)

        class Now(datetime, metaclass=_Datetime):
            @classmethod
            def now(cls, tz=None):
                return clock.utc().astimezone(tz) if tz else clock.utc().astimezone(home).replace(tzinfo=None)

        return Now


class FakeHouse:
    def __init__(self, clock: Clock | None = None) -> None:
        self.clock = clock or Clock()
        self.states: dict[str, dict[str, Any]] = {}
        self.said: list[dict[str, Any]] = []      # every state there has been, for the history
        self.asked: list[dict[str, Any]] = []     # every service call Lantern made
        self.daylight = 0.0
        self.refuse = 0                           # answer this many service calls with an error
        self.away = False                         # turn new connections down
        self.meanwhile: list[Any] = []            # do these just after answering how everything is
        self.last: dict[str, float] = {}          # how bright each light was: that's how it comes back on
        self.helpers: dict[str, dict[str, Any]] = {}  # dropdowns made through the API: id -> what was asked for, and its entity
        self.admin = True                         # only an admin hears what services are called
        self._sockets: dict[WebSocket, dict[str, int]] = {}  # and which events each listens to: kind -> subscription
        self._loop: asyncio.AbstractEventLoop | None = None
        for e, modes in MODES.items():
            self._put(e, "off", {"supported_color_modes": modes})
        for g, members in GROUPS.items():
            self._put(g, "off", {"supported_color_modes": ["color_temp", "rgb"], "entity_id": list(members)})
        for e in (DESK, SOFA):
            self._put(e, "off", {"device_class": "occupancy"})
        self._put(LUX, "0", {"device_class": "illuminance", "unit_of_measurement": "lx"})
        for e in (CAST, TV):
            self._put(e, "off", {})
        self._put("sun.sun", "below_horizon", {"elevation": -20.0})
        self._put("person.someone", "home", {"user_id": PERSON, "friendly_name": "Alex"})

    # ------------------------------------------------------------ what happens in the house
    def _put(self, entity: str, state: str, attrs: dict[str, Any], user: str | None = None, at: datetime | None = None,
             ctx: str | None = None) -> None:
        old, now = self.states.get(entity), (at or self.clock.utc()).isoformat()
        name = entity.split(".")[1].replace("_", " ").capitalize()
        attrs = {"friendly_name": name, **attrs}
        if old and old["state"] == state and old["attributes"] == attrs:
            return
        new = {"entity_id": entity, "state": state, "attributes": attrs, "last_updated": now,
               "last_changed": old["last_changed"] if old and old["state"] == state else now,
               "context": {"id": ctx or uuid.uuid4().hex, "parent_id": None, "user_id": user}}
        self.states[entity] = new
        self.said.append(new)
        self._event("state_changed", {"entity_id": entity, "old_state": old, "new_state": new})

    def _event(self, kind: str, data: dict[str, Any], **more: Any) -> None:
        for ws, subs in list(self._sockets.items()):
            if self._loop and kind in subs:
                self._loop.create_task(self._tell(ws, {"id": subs[kind], "type": "event", "event": {"event_type": kind, "data": data, **more}}))

    def _asked_for(self, entity: str, user: str | None, on: bool = True, **data: Any) -> str:
        """The service call that comes before what a light does. Both carry the same id."""
        ctx = uuid.uuid4().hex
        self._event("call_service", {"domain": "light", "service": "turn_on" if on else "turn_off", "service_data": {"entity_id": entity, **data}},
                    context={"id": ctx, "parent_id": None, "user_id": user})
        return ctx

    async def _tell(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        with suppress(Exception):
            await ws.send_text(json.dumps(msg))

    def level(self, entity: str) -> float:
        """Percent, as anyone in the room would see it."""
        st = self.states[entity]
        return 0.0 if st["state"] != "on" else (st["attributes"].get("brightness") or 255) / 2.55

    def _light(self, entity: str, pct: float, user: str | None, at: datetime | None = None, ctx: str | None = None,
               **attrs: Any) -> None:
        for e in GROUPS.get(entity, [entity]):
            old = self.states.get(e, {"state": "unavailable"})
            if old["state"] == "unavailable":
                continue  # no power: it hears nothing
            keep = {k: v for k, v in old["attributes"].items() if k not in ("brightness", "color_temp_kelvin", "rgb_color", "color_mode")}
            if pct > 0 and MODES[e] != ["onoff"]:
                was = {k: old["attributes"][k] for k in ("color_temp_kelvin", "rgb_color") if k in old["attributes"]}
                new = {k: v for k, v in attrs.items() if v is not None}
                now = {"color_temp_kelvin": 2700, **was, **new}
                if "rgb_color" in new:  # one or the other
                    now.pop("color_temp_kelvin")
                elif "color_temp_kelvin" in new:
                    now.pop("rgb_color", None)
                keep |= {**now, "color_mode": "rgb" if "rgb_color" in now else "color_temp", "brightness": max(1, round(pct * 2.55))}
                self.last[e] = pct
            self._put(e, "on" if pct > 0 else "off", keep, user, at, ctx)
        self._follow(user, at)

    def _follow(self, user: str | None = None, at: datetime | None = None) -> None:
        """What goes with the bulbs: their groups, and the light they throw on the sensor."""
        for g, members in GROUPS.items():
            members = [e for e in members if e in self.states]
            up = [self.level(e) for e in members if self.states[e]["state"] == "on"]
            dead = all(self.states[e]["state"] == "unavailable" for e in members)
            attrs = {"supported_color_modes": ["color_temp", "rgb"], "entity_id": list(members)}
            if up:
                attrs["brightness"] = round(sum(up) / len(up) * 2.55)
            self._put(g, "unavailable" if dead else "on" if up else "off", attrs, user, at)
        lux = self.daylight + sum(self.level(e) * k for e, k in GAIN.items() if e in self.states)
        self._put(LUX, str(round(lux, 1)), {"device_class": "illuminance", "unit_of_measurement": "lx"}, None, at)

    def _do(self, fn, *args: Any, **kw: Any) -> None:
        """Run it on the house's own loop, and wait until it's done."""
        if not self._loop:
            fn(*args, **kw)
            return

        async def run() -> None:
            fn(*args, **kw)
        asyncio.run_coroutine_threadsafe(run(), self._loop).result(5)

    def set(self, entity: str, state: str, **attrs: Any) -> None:
        self._do(lambda: self._put(entity, state, {**self.states[entity]["attributes"], **attrs}))

    def dim(self, entity: str, pct: float) -> None:
        """Someone does this in the app."""
        self._do(lambda: self._light(entity, pct, PERSON, ctx=self._asked_for(entity, PERSON, pct > 0, brightness_pct=pct)))

    def flick(self, entity: str, on: bool = True, user: str | None = PERSON) -> None:
        """Someone (or an automation: no user, and the call says so) switches it, without saying how bright."""
        self._do(lambda: self._light(entity, self.last.get(entity, 100.0) if on else 0.0, user, ctx=self._asked_for(entity, user, on)))

    def wall(self, entity: str, pct: float) -> None:
        """The switch on the wall, or a remote that talks to the bulb: Home Assistant only sees what the light does."""
        self._do(self._light, entity, pct, None)

    def paint(self, entity: str, **colour: Any) -> None:
        """Someone picks a colour in the app: color_temp_kelvin or rgb_color. The brightness stays."""
        self._do(lambda: self._light(entity, self.level(entity), PERSON, ctx=self._asked_for(entity, PERSON, **colour), **colour))

    def add(self, entity: str, state: str = "off", **attrs: Any) -> None:
        self._do(lambda: self._put(entity, state, attrs))

    def remove(self, entity: str) -> None:
        self._do(self._drop, entity)

    def pick(self, entity: str, option: str, user: str | None = PERSON) -> None:
        """Someone (or an automation: no user) picks this in a dropdown."""
        self._do(lambda: self._put(entity, option, self.states[entity]["attributes"], user))

    def rename(self, entity: str, to: str) -> None:
        def run() -> None:
            next(h for h in self.helpers.values() if h["entity"] == entity)["entity"] = to
            self._put(to, self.states[entity]["state"], self.states[entity]["attributes"])
            self._drop(entity)
        self._do(run)

    def _drop(self, entity: str) -> None:
        old = self.states.pop(entity)
        self._event("state_changed", {"entity_id": entity, "old_state": old, "new_state": None})

    def _helper(self, msg: dict[str, Any]) -> Any:
        """input_select (or input_boolean)/create, /list and /delete, the way Home Assistant's own page uses them."""
        domain, what = msg["type"].split("/")
        if what == "create":
            slug = msg["name"].lower().replace(" ", "_")
            made = {k: msg[k] for k in ("name", "icon", "options") if k in msg} | {"id": slug}
            self.helpers[slug] = {**made, "entity": f"{domain}.{slug}"}
            self._put(f"{domain}.{slug}", msg["options"][0] if "options" in msg else "off",
                      {"friendly_name": msg["name"], **({"options": msg["options"]} if "options" in msg else {})})
            return made
        if what == "delete":
            self._drop(self.helpers.pop(msg[f"{domain}_id"])["entity"])
            return None
        return [{k: v for k, v in h.items() if k != "entity"} for h in self.helpers.values() if h["entity"].startswith(domain + ".")]

    def day(self, lux: float) -> None:
        def run() -> None:
            self.daylight = lux
            self._follow()
        self._do(run)

    def power(self, entity: str, on: bool) -> None:
        """Cut a bulb's power, or give it back: like real ones, it comes up at full whatever it was before."""
        def run() -> None:
            if on:
                self._put(entity, "on", {"supported_color_modes": MODES[entity], "brightness": 255, "color_temp_kelvin": 2700})
            else:
                self._put(entity, "unavailable", {"supported_color_modes": MODES[entity]})
            self._follow()
        self._do(run)

    def hang_up(self, stay_away: bool = False) -> None:
        """Home Assistant restarts, or the network drops."""
        self.away = stay_away

        async def run() -> None:
            for ws in list(self._sockets):
                with suppress(Exception):
                    await ws.close()
        asyncio.run_coroutine_threadsafe(run(), self._loop).result(5)

    def evenings(self, days: int, start: str = "19:00", hours: float = 3.0, seed: int = 1, player: str = TV) -> None:
        """A past: every evening someone sits on the sofa with the TV (or another player) on, dims the lamp and turns the ceiling light off."""
        rnd, home, now = random.Random(seed), ZoneInfo(TZ), self.clock.utc()
        today, light = now.astimezone(home).date(), self.daylight
        first = (now - timedelta(days=days + 1)).isoformat()
        self.said = [{**s, "last_updated": first, "last_changed": first} for s in self.states.values()]  # how it stood then
        h, m = map(int, start.split(":"))
        for back in range(days, -1, -1):
            d = today - timedelta(days=back)

            def at(minutes: float) -> datetime:
                return (datetime(d.year, d.month, d.day, tzinfo=home) + timedelta(minutes=minutes)).astimezone(timezone.utc)
            for k in range(14, 36):  # daylight, every half hour from seven to half past five
                if at(k * 30) < now:
                    self.daylight = round(max(0.0, 600 * math.sin(math.pi * (k / 2 - 8) / 8)), 1)
                    self._follow(None, at(k * 30))
            if not back:
                break
            begin, end = h * 60 + m + rnd.uniform(-10, 10), h * 60 + m + hours * 60 + rnd.uniform(-10, 10)
            self._put(SOFA, "on", {"device_class": "occupancy"}, None, at(begin))
            self._put(player, "playing", self.states[player]["attributes"], None, at(begin + 1))
            self._light(LAMP, 30 + rnd.uniform(-2, 2), PERSON, at(begin + 2))
            self._light(STRIP, 30 + rnd.uniform(-2, 2), PERSON, at(begin + 2.5))
            self._put(player, "off", self.states[player]["attributes"], None, at(end))
            self._light(LAMP, 0, PERSON, at(end + 1))
            self._light(STRIP, 0, PERSON, at(end + 1.5))
            self._put(SOFA, "off", {"device_class": "occupancy"}, None, at(end + 2))
        self.daylight = light
        self._follow()

    # ------------------------------------------------------------ Home Assistant's side of it
    def app(self) -> FastAPI:
        app = FastAPI()

        def check(req: Request) -> None:
            if req.headers.get("authorization") != f"Bearer {TOKEN}":
                raise HTTPException(401)

        @app.get("/api/config")
        async def config(req: Request) -> dict[str, Any]:
            check(req)
            return {"time_zone": TZ, "latitude": 51.5, "longitude": -0.12}

        @app.get("/api/states")
        async def states(req: Request) -> list[dict[str, Any]]:
            check(req)
            now = list(self.states.values())
            if self.meanwhile:  # the answer is on its way, and something happens
                self.meanwhile.pop(0)()
            return now

        @app.get("/api/history/period/{start:path}")
        async def history(start: str, req: Request, filter_entity_id: str, end_time: str) -> list[list[dict[str, Any]]]:
            check(req)
            a, b = datetime.fromisoformat(start.replace(" ", "+")), datetime.fromisoformat(end_time.replace(" ", "+"))
            out = []
            for e in filter_entity_id.split(","):
                rows = [(datetime.fromisoformat(s["last_updated"]), s) for s in self.said if s["entity_id"] == e]
                before = [s for t, s in rows if t <= a][-1:]
                series = before + [s for t, s in rows if a < t <= b]
                if series:
                    out.append(series)
            return out

        @app.post("/api/services/{domain}/{service}")
        async def call(domain: str, service: str, req: Request) -> list[Any]:
            check(req)
            body = await req.json()
            self.asked.append({"at": self.clock.utc(), "service": f"{domain}.{service}", **body, "refused": self.refuse > 0})
            if self.refuse:
                self.refuse -= 1
                raise HTTPException(500)
            if domain == "light":
                e = body["entity_id"]
                pct = 0.0 if service == "turn_off" else body.get("brightness_pct", self.level(e) or 100)
                self._light(e, pct, LANTERN, ctx=self._asked_for(e, LANTERN, pct > 0, **{k: v for k, v in body.items() if k != "entity_id"}), color_temp_kelvin=body.get("color_temp_kelvin"), rgb_color=body.get("rgb_color"))
            if domain == "input_boolean":
                self._put(body["entity_id"], service.removeprefix("turn_"), self.states[body["entity_id"]]["attributes"], LANTERN)
            if domain == "input_select":
                self._put(body["entity_id"], body["option"], self.states[body["entity_id"]]["attributes"], LANTERN)
            return []

        @app.post("/pretend")
        async def pretend(req: Request) -> dict[str, float]:
            """Make something happen: {"entity": …, "state": …}, {"entity": …, "dim": 30} as a person, or {"daylight": 200}."""
            b = await req.json()
            if "daylight" in b:
                self.daylight = float(b["daylight"])
                self._follow()
            elif "dim" in b:
                self._light(b["entity"], float(b["dim"]), PERSON, ctx=self._asked_for(b["entity"], PERSON, brightness_pct=b["dim"]))
            else:
                self._put(b["entity"], b["state"], self.states[b["entity"]]["attributes"])
            return {e: round(self.level(e)) for e in BULBS} | {"lux": float(self.states[LUX]["state"])}

        @app.websocket("/api/websocket")
        async def socket_(ws: WebSocket) -> None:
            await ws.accept()
            if self.away:
                await ws.close()
                return
            await ws.send_text(json.dumps({"type": "auth_required"}))
            with suppress(WebSocketDisconnect, RuntimeError):
                ok = json.loads(await ws.receive_text()).get("access_token") == TOKEN
                await ws.send_text(json.dumps({"type": "auth_ok" if ok else "auth_invalid"}))
                while ok:
                    msg = json.loads(await ws.receive_text())
                    if msg["type"] == "ping":
                        await ws.send_text(json.dumps({"id": msg["id"], "type": "pong"}))
                        continue
                    if msg["type"] == "subscribe_events":
                        if msg["event_type"] != "state_changed" and not self.admin:
                            await ws.send_text(json.dumps({"id": msg["id"], "type": "result", "success": False, "error": {"code": "unauthorized"}}))
                            continue
                        self._sockets.setdefault(ws, {})[msg["event_type"]] = msg["id"]
                    result = {
                        "auth/current_user": {"id": LANTERN},
                        "config/area_registry/list": [{"area_id": "studio", "name": "Studio"}],
                        "config/device_registry/list": [],
                        "config/entity_registry/list": [{"entity_id": e, "area_id": "studio"} for e in self.states if "studio" in e]
                        + [{"entity_id": h["entity"], "platform": h["entity"].split(".")[0], "unique_id": i} for i, h in self.helpers.items()],
                        "recorder/statistics_during_period": {},
                    }.get(msg["type"])
                    if msg["type"].startswith(("input_select/", "input_boolean/")):
                        result = self._helper(msg)
                    await ws.send_text(json.dumps({"id": msg["id"], "type": "result", "success": True, "result": result}))
            self._sockets.pop(ws, None)

        return app

    def open(self, port: int = 0) -> str:
        """Start it, and say where it is."""
        sock = socket.socket()
        sock.bind(("127.0.0.1", port))
        self._server = uvicorn.Server(uvicorn.Config(self.app(), log_level="error"))

        async def serve() -> None:
            self._loop = asyncio.get_running_loop()
            await self._server.serve(sockets=[sock])
        self._thread = threading.Thread(target=lambda: asyncio.run(serve()), daemon=True)
        self._thread.start()
        until = time.monotonic() + 10
        while not self._server.started and time.monotonic() < until:
            time.sleep(0.01)
        return f"http://127.0.0.1:{sock.getsockname()[1]}"

    def close(self) -> None:
        self._server.should_exit = True
        self._thread.join(5)


if __name__ == "__main__":
    house = FakeHouse()
    house.evenings(14)
    where = house.open(8124)
    print(f"""A pretend house with one room, Studio, and two weeks of evenings to import. Start Lantern in it with:

    LANTERN_HA_URL={where}  LANTERN_HA_TOKEN={TOKEN}  LANTERN_DRY_RUN=false

Make things happen by posting to {where}/pretend, e.g. {{"entity": "{SOFA}", "state": "on"}}""", flush=True)
    with suppress(KeyboardInterrupt):
        while True:
            time.sleep(60)
    house.close()
