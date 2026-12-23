"""Working the history out again takes a while on a small box. The lights and pages must not wait for it."""

import threading
import time
from datetime import datetime

import pytest

from lantern import datalab as d
from lantern import found as f
from lantern import main as lux_main
from lantern.echo import EchoStore
from synth import TZ, household
from test_history_groundwork import client  # noqa: F401  (its app)

SLOW = 1.0
LIMIT = 0.8 * SLOW  # anything that waited for the slow work waited at least SLOW; the rest is a busy test machine


def _slow(fn):
    def run(*a, **k):
        time.sleep(SLOW)
        return fn(*a, **k)
    return run


@pytest.fixture(autouse=True)
def quick_ticks(monkeypatch):
    monkeypatch.setenv("LANTERN_TICK_SECONDS", "1")


@pytest.fixture
def busy(client, monkeypatch):  # noqa: F811
    """An app with ten days of history, on a box where finding states takes long enough to notice."""
    rt = lux_main.runtime
    rt.echo.store_history(d.normalize_history(household(10, datetime.now(TZ).replace(second=0, microsecond=0))))
    monkeypatch.setattr(d, "discover_states", _slow(d.discover_states))
    monkeypatch.setattr(f, "find", _slow(f.find))
    rt.ticks, tick = [], rt.tick_once

    async def counted():
        await tick()
        rt.ticks.append(time.perf_counter())

    monkeypatch.setattr(rt, "tick_once", counted)
    rt.settings["tick_seconds"] = 0.05
    time.sleep(1.1)  # until the pause it had already begun is over
    return client


def _in_background(client):  # noqa: F811
    job = threading.Thread(target=lambda: client.post("/api/datalab/lounge/rebuild"))
    job.start()
    return job


def test_lights_and_pages_carry_on_while_the_history_is_worked_out(busy):
    rt, waits, before = lux_main.runtime, [], time.perf_counter()
    job = _in_background(busy)
    while job.is_alive():
        a = time.perf_counter()
        assert busy.get("/api/rooms").status_code == 200
        waits.append(time.perf_counter() - a)
        time.sleep(0.02)
    end = time.perf_counter()
    assert end - before > 2 * SLOW and rt.datalab.states("lounge")["k"] > 0  # the work did get done
    assert max(waits) < LIMIT, f"a page waited {max(waits):.1f} s"
    ticks = [before] + [t for t in rt.ticks if t >= before] + [end]
    assert max(b - a for a, b in zip(ticks, ticks[1:])) < LIMIT, "the lights stood still"


def test_what_was_known_still_stands_meanwhile_and_nothing_is_worked_out_twice(busy, monkeypatch):
    rt = lux_main.runtime
    busy.post("/api/datalab/lounge/rebuild")
    before, calls, find = rt.found.room("lounge"), [], f.find
    assert before["states"]
    monkeypatch.setattr(f, "find", lambda *a: calls.append(1) or find(*a))
    job = _in_background(busy)
    while "lounge" not in rt.datalab.redoing:
        time.sleep(0.01)
    a = time.perf_counter()
    assert rt.found.room("lounge") is before and time.perf_counter() - a < LIMIT
    job.join()
    assert rt.found.room("lounge") is not before and len(calls) == 1


def test_a_name_given_while_it_works_is_kept(busy):
    rt = lux_main.runtime
    busy.post("/api/datalab/lounge/rebuild")
    job = _in_background(busy)
    while "lounge" not in rt.datalab.redoing:
        time.sleep(0.01)
    time.sleep(SLOW / 3)
    key = rt.datalab.name_state("lounge", 0, "Quiet hours")["keys"]
    job.join()
    assert [s["name"] for s in rt.datalab.states("lounge")["states"] if s["keys"] == key] == ["Quiet hours"]


def test_only_what_changed_is_written(tmp_path):
    s = EchoStore(tmp_path / "t.db")
    day = [{"slot": f"2026-12-01T{h:02d}:00", "intent": None, "lights": {"lamp": h}, "_note": h} for h in range(24)]
    s.replace_slots("r", day)
    n = s._conn.total_changes
    s.replace_slots("r", day)
    assert s._conn.total_changes == n
    s.replace_slots("r", [{**x, "lights": {"lamp": 99}} if x["slot"].endswith("T05:00") else x for x in day[1:]])
    assert s._conn.total_changes == n + 2  # one gone, one different
    assert [x["lights"]["lamp"] for x in s.load_slots("r")][:6] == [1, 2, 3, 4, 99, 6]


def test_settings_kept_in_memory_follow_every_write(tmp_path):
    s = EchoStore(tmp_path / "t.db")
    assert s.load_model("r", "x") is None and s.get_structure("k") == {}
    s.save_model("r", "x", "1")
    s.put_structure("k", "a", {"n": 1})
    s.get_structure("k")["a"]["n"] = 5  # changing what you were given changes nothing stored
    assert s.load_model("r", "x")[1] == "1" and s.get_structure("k") == {"a": {"n": 1}}
    s.save_model("r", "x", "2")
    s.delete_structure("k", "a")
    assert s.load_model("r", "x")[1] == "2" and s.get_structure("k") == {}


def test_the_database_is_only_rewritten_when_it_pays(tmp_path):
    s = EchoStore(tmp_path / "t.db")
    s.store_history([(f"sensor.{i}", "2026-01-01T00:00:00+00:00", "x" * 4000, "") for i in range(4000)])
    assert not s.worth_vacuum()
    s._conn.execute("DELETE FROM ha_history")
    s._conn.commit()
    assert s.worth_vacuum()
    s.vacuum()
    assert not s.worth_vacuum()
