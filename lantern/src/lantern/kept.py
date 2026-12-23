"""Things worked out from a room's history (its states, the shape of its day, its daylight), kept until something changes.

Working one out can take seconds on a small box. While the hourly job redoes the history, what was known before still
stands, and the job works out the new answer in its own thread before anyone asks for it. So nothing that drives the
lights ever waits for the past.
"""

from __future__ import annotations

import threading
from collections import defaultdict
from typing import Any, Callable


class Kept:
    def __init__(self, busy: Callable[[str], bool]) -> None:
        self._busy = busy  # is this room's history being redone right now?
        self._kept: dict[str, tuple[Any, Any, Any]] = {}  # room -> (history it came from, settings, answer)
        self._one: dict[str, threading.Lock] = defaultdict(threading.Lock)

    def get(self, room: str, history: Any, settings: Any, make: Callable[[], Any], fresh: bool = False) -> Any:
        """`fresh` is for the job itself: it never settles for the previous history."""
        def good(old: tuple[Any, Any, Any] | None) -> bool:
            return old is not None and old[1] == settings and (old[0] == history or (not fresh and self._busy(room)))

        if good(old := self._kept.get(room)):
            return old[2]
        with self._one[room]:  # two pages asking at once: work it out once
            if good(old := self._kept.get(room)):
                return old[2]
            out = make()
            self._kept[room] = (history, settings, out)
            return out

    def last(self, room: str) -> Any | None:
        """Whatever is known, at no cost. For the engine, which must never wait."""
        old = self._kept.get(room)
        return old[2] if old else None
