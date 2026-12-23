"""Home Assistant can put lights in a group, and the group looks like one more light. Lantern sets each bulb once, so a
group that shares bulbs with another light it has is left alone. Setting both would send a bulb two different levels,
and dimming one lamp would look like someone dimmed the whole group."""

from __future__ import annotations

from typing import Any, Iterable


def bulbs_of(entity: str, states: dict[str, dict[str, Any]], _seen: frozenset[str] = frozenset()) -> frozenset[str]:
    """The real bulbs behind a light: itself, or everything in the group."""
    members = ((states.get(entity) or {}).get("attributes") or {}).get("entity_id")
    if not isinstance(members, (list, tuple)) or entity in _seen:
        return frozenset({entity})
    inside = [bulbs_of(m, states, _seen | {entity}) for m in members if str(m).startswith("light.") and m != entity]
    return frozenset().union(*inside) or frozenset({entity})


def doubles(lights: Iterable[str], states: dict[str, dict[str, Any]]) -> set[str]:
    """The lights to leave alone, because the ones that stay already cover some of the same bulbs. Finest first."""
    behind = {e: bulbs_of(e, states) for e in lights}
    covered: set[str] = set()
    out: set[str] = set()
    for e in sorted(behind, key=lambda e: (len(behind[e]), e)):
        if behind[e] & covered:
            out.add(e)
        else:
            covered |= behind[e]
    return out
