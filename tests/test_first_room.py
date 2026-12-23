"""A fresh install: connected to Home Assistant, no rooms. Adding the first one from an HA area must work end to end."""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

WEB = Path(__file__).resolve().parent.parent / "lantern" / "src" / "web" / "index.html"


@pytest.fixture()
def fresh(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    monkeypatch.setenv("LANTERN_DB_PATH", str(tmp_path / "l.db"))
    from lantern import main

    monkeypatch.setattr(main, "CONFIG_DIR", tmp_path / "config")

    with TestClient(main.app) as client:
        bridge = main.runtime.bridge

        def state(value, **attrs):
            return {"state": value, "attributes": attrs}

        bridge.states.update({
            "light.bed": state("on", friendly_name="Bed light", brightness=128),
            "binary_sensor.bed": state("on", device_class="occupancy"),
            "sensor.bed_lux": state("12", device_class="illuminance"),
        })

        async def registries():
            return [{"area_id": "bedroom", "name": "Bedroom"}], [], [
                {"entity_id": e, "area_id": "bedroom"} for e in ("light.bed", "binary_sensor.bed", "sensor.bed_lux")]

        monkeypatch.setattr(bridge, "connected", True)
        monkeypatch.setattr(bridge, "fetch_registries", registries)
        yield client


def test_first_room_from_an_area(fresh):
    assert fresh.get("/api/rooms").json()["rooms"] == []
    assert fresh.get("/api/overview").json()["rooms"] == []
    area = fresh.get("/api/house/areas").json()["areas"][0]
    assert area["status"] == "not set up" and area["not_in_any_room"]["lights"] == ["light.bed"]
    p = fresh.get("/api/house/areas/bedroom/propose").json()
    made = fresh.post("/api/house/rooms", json={k: p[k] for k in (
        "room", "friendly_name", "lights", "presence", "lux_sensor", "media_sensors")})
    assert made.status_code == 200, made.text
    room = fresh.get("/api/overview").json()["rooms"][0]
    assert room["room"] == "bedroom" and room["total_roles"] == 1 and room["ambient_lux"] == 12
    assert "lights" not in fresh.get("/api/house/areas").json()["areas"][0]["not_in_any_room"]


def test_every_button_does_something():
    """Whatever a button or control calls has to exist: the pages are put together from text, so nothing else would notice."""
    page = WEB.read_text(encoding="utf-8")
    does, on = set(re.findall(r"\bDO\.(\w+) = ", page)), set(re.findall(r"\bON\.(\w+) = ", page))
    asked = set(re.findall(r"""\bbtn\((?:`[^`]*`|"[^"]*"|[^,()]|\([^()]*\))+, "(\w+)\"""", page)) | set(re.findall(r'data-do="(\w+)"', page))
    assert asked - does == set() and len(asked) > 30
    controls = set(re.findall(r'\bon: "(\w+)"', page)) | set(re.findall(r'data-on="(\w+)"', page))
    assert controls - on == set() and len(controls) > 15


def test_page_uses_no_browser_popups():
    assert not re.findall(r"\b(?:prompt|confirm|alert)\(", WEB.read_text(encoding="utf-8"))
