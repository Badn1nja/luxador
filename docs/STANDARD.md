# The Lantern Standard (v1)

One page that says what every moving part is, who owns it, what it defaults to, and in which order things
happen. The code is built and tested against this document; if they disagree, that's a bug.

## 1. Hierarchy: HOUSE › ROOM › ZONE › LIGHT

| Level | Is | Owns |
|---|---|---|
| **House** | the home | the **general curve** (how much light a level of darkness needs), night cap, colour schema, seasonal lift |
| **Room** | a space with presence sensors and (ideally) one light sensor | its zones, its lights' settings, room presence |
| **Zone** | a part of a room (desk, sofa…), with its own presence sensors | the lights it **owns**; whether it **joins** the room or acts on its **own** |
| **Light** | a *light group*: one or more HA light entities that always move together | its own settings (offset, scale, soft start…) |

Rules:
* Every light is owned by **exactly one** zone. Lights not assigned to a zone belong to the room's implicit
  zone `room`, which always **joins**.
* Zone `mode`:
  * `join`: the zone's lights follow **room** presence (they're on whenever someone is in the room).
  * `own`: the zone's lights follow **that zone's** presence. When the room is occupied but the zone isn't,
    they sit at the zone's `idle_pct` (0 = off).

## 2. Settings

Every setting has a default, a range, and one place it lives.

### House · general curve (`curve`)

| Setting | Default | Range | Meaning |
|---|---|---|---|
| `dark_lux` | 15 | 0.1–2000 | indoor *daylight* at or below this counts as fully dark |
| `bright_lux` | 250 | > dark_lux | at or above this the room needs no light |
| `min_pct` | 10 | 0–100 | brightness the moment the room starts needing light |
| `max_pct` | 100 | min–100 | brightness when fully dark |
| `shape` | 0.8 | 0.3–3 | curve bend: < 1 rises early (gentle), > 1 rises late |
| `night_from` / `night_to` | 23:00 / 06:00 | HH:MM | the night window |
| `night_max_pct` | 35 | 0–100 | cap on brightness during the night window |
| `colour_schema` | `sun` | a schema name | colour by time of day for `natural` lights |
| `darkness_source` | `ambient` | `ambient` · `sun` | `ambient` = room lux minus what our own lights add; `sun` = sun elevation only |

**Darkness** `d` (0 = bright, 1 = dark) from ambient lux, on a log scale:
`d = clamp((log(bright_lux) − log(lux)) / (log(bright_lux) − log(dark_lux)), 0, 1)`.
With no usable lux sensor, the sun decides: elevation ≥ 10° → 0, ≤ −6° → 1, linear between.
**Curve:** `d = 0` → off; otherwise `min_pct + (max_pct − min_pct) × d^shape`.

### Room · light sensor

| Setting | Default | Range | Meaning |
|---|---|---|---|
| `lux_sensor` | — | a sensor | the one sensor that says how bright the room is. None = the sun decides |
| `lux_peak_sensor` | — | a sensor | optional: your own "24h max". Used while it reports; otherwise the peak comes from history. Shown only, never used for a light level |
| `dark_lux` / `bright_lux` | the house's | as in `curve` | this room's own points, for a sensor in a dim or very bright spot. `bright_lux` must be above `dark_lux` |
| `lux_base` | — | 0–5000 | what the room's indoor sensor reads in the dark with every lamp off (its floor) |
| `daylight` | — | `A` ≥ 0, `B` 0.1–5 | indoor daylight ≈ A × sin(sun)^B; used to *predict* daylight when the sensor is unavailable |

`lux_base` and `daylight` are learned, and only used after **Apply learned**. The room's `lux_sensor` is **indoor** (daylight + lamps). Ambient daylight = reading − `lux_base` − Σ lamp `lux_gain` × level.

**Readings** (`readings.py`, `/api/rooms/<room>/readings`) is the one place raw sensors become facts. Unavailable,
unknown, negative or non-numeric values are "not reporting". The words follow the engine's darkness, so they match what
the lights do: **dark** `d ≥ 0.85`, **dim** `0 < d < 0.85`, **bright** `d = 0`, **sunny** when daylight is also at least
3 × `bright_lux`.

### Zone (`zones.<name>`)

| Setting | Default | Range | Meaning |
|---|---|---|---|
| `mode` | `join` | `join` · `own` | see §1 |
| `idle_pct` | 0 | 0–100 | `own` zones: level while the room is occupied but the zone isn't |
| `lights` | [] | light names | the lights this zone owns |

### Light (`lights.<name>`)

| Setting | Default | Range | Meaning |
|---|---|---|---|
| `enabled` | true | bool | false = Lantern never touches this light |
| `curve` | `natural` | `natural` · `brightness_only` · `fixed` · `switch` | natural = curve + colour; brightness_only = leave colour alone; fixed = `fixed_pct` whenever needed; switch = on/off only |
| `fixed_pct` | 80 | 1–100 | level for `fixed` |
| `scale` | 1.0 | 0.25–2.0 | multiplies the curve (this lamp brighter/dimmer than the room) |
| `offset_pct` | 0 | −50–50 | added after scaling |
| `min_pct` / `max_pct` | 0 / 100 | 0–100 | final clamp while on |
| `kelvin_offset` | 0 | −1000–1000 | warmer (−) / cooler (+) than the schema |
| `soft_start` | `first_of_day` | `never` · `first_of_day` · `always` | when to fade in from off |
| `soft_start_speed` | `normal` | `fast` 2 s · `normal` 20 s · `slow` 2 min · `sunrise` 15 min | how long that fade takes |
| `lux_gain` | — | 0–5000 | lux this light adds at the room's sensor at 100 %; learned (Apply learned) or set by hand. Unset = the room file's `bulb_lux_gain` |

## 3. Who wins (precedence, lowest first)

1. **Built-in defaults** (this document)
2. **Config files**: `settings.yaml`, `rooms/*.yaml`
3. **UI settings** (stored in Lantern's database)
4. **Locks**: a locked setting can't be changed by 3, by a reset, or by any future auto-tuning, until unlocked.

At run time, on top of the settings: the room's **state** (§6), then **layers** (TV, party, sleep, wake, seasonal lift; each eases in and
out), then **manual nudges** (decay away over the half-life), then **pins** from learned patterns
(pinned / off / ignore for a light in a learned pattern; a moment unlike any pattern matches none).

## 4. The pipeline (every tick, every light)

Each stage appears in the light's **trace** ("why is this light at 42 %?"), in this order:

| # | Stage | Does |
|---|---|---|
| 1 | `presence` | room occupied? zone occupied (for `own` zones)? → needed / idle / off |
| 2 | `darkness` | `d` from ambient lux (or the sun), smoothed so a passing cloud doesn't flick lights |
| 3 | `curve` | general curve → base level; night cap in the night window |
| 4 | `light` | the light's curve mode, × scale, + offset |
| 4b | `intention` | the state (Relax, Film, Yoga…): × its share of the usual level, or the light's own share, warmer/cooler, or off for lights it silences. `fixed` and `switch` lights keep their level |
| 5 | `layers` | TV / party / sleep / wake blended by weight; seasonal lift |
| 6 | `manual` | the decaying punch from a manual change |
| 7 | `clamp` | the light's min/max |
| 8 | `pins` | pattern pin / off / ignore, when the moment fits a learned pattern |
| 9 | `output` | fade time (soft start/stop); only sent if it changed |

## 5. Invariants (always true; tested)

* Nobody present (after the clear delay) → the light is off, unless pinned.
* A light with `enabled: false`, or `ignore` pinned, is never sent a command.
* Output never exceeds the light's `max_pct`, or the night cap during the night window (pins excepted).
* Dry run sends nothing to Home Assistant.
* An unchanged target is never re-sent.

## 6. States

(Called *intentions* in the code and API.) A state is what someone is doing, as a **lean on the general curve**, never a fixed level: Relax = × 0.5 gives
30 % when the curve says 60 %, and 40 % when it says 80 %. In a room bright enough to need no light, it stays off.

| Setting | Default | Range | Meaning |
|---|---|---|---|
| `scale` | 1.0 | 0.05–1.5 | share of the usual level (the night cap and each light's `max_pct` still apply) |
| `kelvin_offset` | 0 | −2000–2000 | warmer (−) / cooler (+) than usual, for lights that follow the colour schema |
| `off` | {} | room → light groups | lights that stay off meanwhile |
| `levels` | {} | room → light → 0.05–1.5 | a light's own share, used instead of `scale` |
| `patterns` | {} | room → learned patterns | the patterns in your history this state names |
| `triggers` | [] | `media` · `entity` · `schedule` | what starts it by itself |

**Who wins:** a person's choice (until the room empties, at most 6 h) › triggers, by priority › none. Choosing *Normal*
also holds off the triggers. While a state is on, layers that react to media (`media == playing`) step aside.

**Guesses only ask.** They need a change by a known Home Assistant user, at a level close to the state's, in a
situation where that state was chosen on earlier days. Changes by Lantern, Adaptive Lighting, automations or unknown
devices are never clues. The same change on 3 days that matches nothing is offered as a new state. Changes made
*during* a state on 3 days are offered as its new `scale`, or as that light's new share if it has its own.

**Found in the history** (`found.py`). A learned pattern is offered for naming when, on at least 3 days, you use the
lights differently from your usual in that room. Each light's level is what it was, divided by what the curve would have
given at that same moment; "usual" is the same thing across every pattern. What counts:

* Levels Lantern set never count. Which lights are on or off counts from anyone else.
* How bright counts only if a person or an unknown device set it, or if nobody knows who did and the house has no
  Adaptive Lighting. Otherwise only on and off are learned, and the page says so.
* Days that disagree are not averaged: that light is left alone.
* Naming one makes a state, or adds to one you have; what you already set for a light is kept. It never starts by itself
  until you add a trigger. "It's nothing" is remembered.

## 7. Serviceability

* The whole house model is **versioned** (`version: 1`) and validated as one piece; every error is reported
  at once, with its path (e.g. `rooms.lounge.lights.overhead.offset_pct: must be between -50 and 50`).
* **Export / import** the whole model as one JSON file (backup, move to a new install, diff a change).
* Every light has a **trace** (§4). Nothing is a black box.
* **Health** lists anything that weakens decisions: sensors unavailable, lux fallback, contested lights.
