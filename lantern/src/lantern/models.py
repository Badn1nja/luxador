"""Core domain models for Lantern."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, Field


class ColorOutput(BaseModel):
    """Resolved color target for a light or role."""

    mode: Literal["kelvin", "rgb", "keep"] = "kelvin"
    kelvin: int | None = None
    rgb: tuple[int, int, int] | None = None
    stage: str = "steady"
    schema_name: str = "sun"


class BrightnessSpec(BaseModel):
    """Parsed brightness expression from a compact rule."""

    kind: Literal["fixed", "target_lux", "ramp", "dim", "off"]
    value: float = 0.0
    min_pct: float = 0.0
    max_pct: float = 100.0
    end_value: float | None = None
    floor_pct: float = 0.0
    raw: str = ""


class ConditionSpec(BaseModel):
    """Parsed condition / time-window expression from a compact rule."""

    kind: Literal["any", "time", "zone", "state"] = "any"
    start_minutes: int | None = None
    end_minutes: int | None = None
    zone_name: str | None = None
    state_name: str | None = None
    raw: str = "any"


class ParsedRule(BaseModel):
    """Single compiled rule from `ROLE :: CONDITION :: BRIGHTNESS :: SCHEMA`."""

    role: str
    condition: ConditionSpec
    brightness: BrightnessSpec
    schema_name: str
    priority: int = 0
    source_layer: str = "base"
    raw: str = ""


class OverlayConfig(BaseModel):
    """Conditional higher-priority rule group (e.g. TV watching, bedtime)."""

    name: str
    when: str
    priority: int = 20
    time_warp_minutes: int = 0
    blend_minutes: float = 4.0  # ease in/out over this long instead of snapping
    rules: list[ParsedRule] = Field(default_factory=list)


class SignalSpec(BaseModel):
    """One piece of evidence attached to a room or zone (an HA entity).

    Active rules:  `states: [playing, paused]`, or numeric `above:` / `below:`,
    otherwise on/home/playing/open/true count as active.
    """

    name: str
    source: Literal["ha"] = "ha"
    entity: str | None = None
    states: list[str] = Field(default_factory=list)
    above: float | None = None
    below: float | None = None


class ZoneConfig(BaseModel):
    """A sub-area of a room: presence sensors that say someone is there + signals that say what they're doing."""

    name: str
    presence: list[str] = Field(default_factory=list)
    signals: list[SignalSpec] = Field(default_factory=list)
    lights: list[str] = Field(default_factory=list)  # light groups this zone owns (Standard §1)
    mode: str | None = None  # join | own (None = standard default)
    idle_pct: float | None = None


class PresenceConfig(BaseModel):
    """Room > Zone presence and signal mappings."""

    sensors: list[str] = Field(default_factory=list)
    keep: list[str] = Field(default_factory=list)   # these keep a room in use, but never start it
    doors: list[str] = Field(default_factory=list)  # seen with these shut: still in there until one opens
    clear_delay_seconds: int = 180
    asleep_delay_seconds: int | None = None         # a longer delay while the room is asleep
    long_after_minutes: int = 10                    # this long in the room is a long stay...
    long_delay_seconds: int | None = None           # ...and it then takes this long to count as empty
    zones: dict[str, ZoneConfig] = Field(default_factory=dict)
    signals: list[SignalSpec] = Field(default_factory=list)  # room-level signals (not tied to a zone)


class RoomConfig(BaseModel):
    """Complete parsed room specification."""

    room: str
    friendly_name: str = ""
    presence: PresenceConfig = Field(default_factory=PresenceConfig)
    lux_sensor: str | None = None
    lux_peak_sensor: str | None = None  # optional "24h max" sensor; None = worked out from history
    media_sensor: str | None = None  # the first of media_sensors (kept for older readers)
    media_sensors: list[str] = Field(default_factory=list)
    media_kinds: dict[str, Literal["tv", "music"]] = Field(default_factory=dict)  # which are for watching, which for listening
    bedtime_entity: str | None = None  # on = the room is asleep
    standard: dict[str, Any] = Field(default_factory=dict)  # `standard:` block: engine + per-light settings
    bulb_lux_gain: dict[str, float] = Field(default_factory=dict)
    punch_half_life_minutes: float = 45.0
    bulbs: dict[str, list[str]] = Field(default_factory=dict)
    rules: list[ParsedRule] = Field(default_factory=list)
    overlays: list[OverlayConfig] = Field(default_factory=list)

    def spot_of(self, light: str) -> str:
        """The spot this light belongs to, or "" for the room in general."""
        return next((name for name, z in self.presence.zones.items() if light in z.lights), "")

    def players(self, kind: str) -> list[str]:
        """The media players of one kind. One that hasn't been sorted yet counts as a TV."""
        return [e for e in self.media_sensors if self.media_kinds.get(e, "tv") == kind]


class PunchState(BaseModel):
    """What someone did to a light by hand. Only what they changed is held: off, on, a level or a colour, and Lantern
    keeps doing the rest. A room can also be set to let a new level wear off: then it's a difference (`delta_pct`)."""

    role: str
    delta_pct: float = 0.0
    pushed_at: datetime
    half_life_minutes: float = 45.0
    off: bool = False
    on: bool = False  # just switched on: Lantern picks the level, for the time of day
    level: float | None = None  # held at exactly this
    kelvin: int | None = None
    rgb: tuple[int, int, int] | None = None
    until: datetime | None = None  # back to automatic then, if the room hasn't emptied before
    seen: bool = False  # someone has been in since
    actor: str = "user"

    @property
    def held(self) -> bool:
        """Whether the light is on or off is up to this, not to who's in or how dark it is."""
        return self.off or self.on or self.level is not None

    @property
    def coloured(self) -> bool:
        return bool(self.kelvin or self.rgb)


class BrightnessBreakdown(BaseModel):
    """Transparent causal breakdown answering 'Why am I at X%?'."""

    base_pct: float = 0.0
    time_warp_minutes: int = 0
    overlay_delta_pct: float = 0.0
    learned_baseline_pct: float = 0.0
    active_punch_pct: float = 0.0
    final_pct: int = 0
    rule_matched: str = "unoccupied/off"
    bucket_key: str = "default"
    notes: list[str] = Field(default_factory=list)
    trace: list[dict[str, Any]] = Field(default_factory=list)  # Standard §4: one entry per pipeline stage


class RoleEvaluation(BaseModel):
    """Evaluated target for one room role."""

    role: str
    entities: list[str]
    on: bool
    brightness_pct: int
    color: ColorOutput
    breakdown: BrightnessBreakdown
    offline_entities: list[str] = Field(default_factory=list)
    hands_off: bool = False  # disabled or 'ignore' pinned: never send a command
    zone: str | None = None
    transition_s: int | None = None
    by_person: bool = False  # Lantern sends it, but someone chose it
    own_level: bool = False  # Lantern sets the colour, and leaves the brightness as it is
    separate: bool = False   # one thing at a time, for bulbs that can't change both at once


class RoomInputs(BaseModel):
    """Live or simulated environment inputs for evaluating a room."""

    occupied: bool = True
    ambient_lux: float = 120.0
    media_state: str = "off"
    playing: list[str] = Field(default_factory=list)  # "tv", "music"
    bedtime: bool = False
    visit_minutes: float = 1440.0  # since someone came in
    came_in_dark: bool = True      # it was dark when they did, and has been since
    zones: dict[str, bool] = Field(default_factory=dict)
    entity_states: dict[str, dict[str, Any]] = Field(default_factory=dict)
    idle_minutes: float = 0.0
    signature: str = ""
    learned_state: str | None = None  # the current discovered state's intent (sleep, evening, ...)
    state_name: str | None = None
    lux_source: str = "sensor"
    warnings: list[str] = Field(default_factory=list)
    sun_elev: float | None = None
    sun_share: float | None = None  # 0 at night, 1 when the sun is at its highest today
    darkness: float | None = None  # smoothed darkness from the runtime (Standard §4 stage 2)


class StateConfidence(BaseModel):
    """What the room is doing, from the discovered state it's in (no hardcoded guesses)."""

    inferred_state: str
    state_source: str = "none"  # "state" = from a discovered state, "presence" = only presence known


class RoomEvaluation(BaseModel):
    """Complete evaluation snapshot for a room."""

    room: str
    timestamp: datetime
    effective_time: datetime
    active_overlays: list[str] = Field(default_factory=list)
    roles: dict[str, RoleEvaluation] = Field(default_factory=dict)
    confidence: StateConfidence
