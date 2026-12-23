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
| `max_pct` | 100 | min–100 | brightness when fully dark, in rooms without their own `rhythm` |
| `shape` | 0.8 | 0.3–3 | curve bend: < 1 rises early (gentle), > 1 rises late |
| `night_from` / `night_to` | 23:00 / 06:00 | HH:MM | the night window |
| `night_max_pct` | 35 | 0–100 | cap on brightness during the night window |
| `wind_down_min` | 120 | 0–300 | minutes over which the cap eases down to the night level before `night_from` |
| `wake_up_min` | 45 | 0–180 | minutes over which it eases back up after `night_to` |
| `colour_by` | `clock` | `clock` · `sun` | `clock` = the `colour_schema`: the same colours at the same hours, all year. `sun` = from `warmest_k` with the sun down to `coolest_k` when it's at its highest that day, in a smooth arc (needs the house's location) |
| `colour_schema` | `sun` | a schema name | colour by time of day for `natural` lights, with `colour_by: clock` |
| `warmest_k` / `coolest_k` | 2200 / 5000 | 1500–4000 / 2500–6500 | the two ends for `colour_by: sun`; `coolest_k` is never below `warmest_k` |
| `darkness_source` | `ambient` | `ambient` · `sun` | `ambient` = room lux minus what our own lights add; `sun` = sun elevation only |

**Darkness** `d` (0 = bright, 1 = dark) from ambient lux, on a log scale:
`d = clamp((log(bright_lux) − log(lux)) / (log(bright_lux) − log(dark_lux)), 0, 1)`.
With no usable lux sensor, the sun decides: elevation ≥ 10° → 0, ≤ −6° → 1, linear between.
**Curve:** `d = 0` → off; otherwise `min_pct + (top − min_pct) × d^shape`, never above the night cap at that minute. `top` is the
room's `rhythm` at that time of day, or `max_pct` without one.

### Room · light sensor

| Setting | Default | Range | Meaning |
|---|---|---|---|
| `lux_sensor` | — | a sensor | the one sensor that says how bright the room is. None = the sun decides |
| `lux_peak_sensor` | — | a sensor | optional: your own "24h max". Used while it reports; otherwise the peak comes from history. Shown only, never used for a light level |
| `dark_lux` / `bright_lux` | the house's | as in `curve` | this room's own points, for a sensor in a dim or very bright spot. `bright_lux` must be above `dark_lux` |
| `rhythm` | — | 24 × 1–100 | the brightest the room goes at each hour, joined by straight lines. None = flat at `max_pct` |
| `lux_base` | — | 0–5000 | what the room's indoor sensor reads in the dark with every lamp off (its floor) |
| `daylight` | — | `A` ≥ 0, `B` 0.1–5 | indoor daylight ≈ A × sin(sun)^B; used to *predict* daylight when the sensor is unavailable |

`rhythm` is learned (`rhythm.py`) from hours when someone was in, awake, and the sun was down: the median over days of the
brightest light, needing 3 days for an hour and 3 hours for a shape. Hours without evidence are joined up from their
neighbours. Levels Lantern set never count. It's offered on the room's Now page, never applied by itself.

`lux_base` and `daylight` are learned, and only used after **Use what was learned**. The room's `lux_sensor` is **indoor** (daylight + lamps). Ambient daylight = reading − `lux_base` − Σ lamp `lux_gain` × level.

**Readings** (`readings.py`, `/api/rooms/<room>/readings`) is the one place raw sensors become facts. Unavailable,
unknown, negative or non-numeric values are "not reporting". The words follow the engine's darkness, so they match what
the lights do: **dark** `d ≥ 0.85`, **dim** `0 < d < 0.85`, **bright** `d = 0`, **sunny** when daylight is also at least
3 × `bright_lux`.

### Room · who's in (`presence`)

A room is in use when one of its sensors sees someone. A sensor can be anything that says so: a presence sensor, a switch, a
media player, a person or device tracker, or a sensor that names the room someone is in (its state is this room's name).

| Setting | Default | Range | Meaning |
|---|---|---|---|
| `clear_delay_seconds` | 180 | ≥ 0 | unseen for this long = empty |
| `keep` | [] | sensors | these keep a room in use, and never start it |
| `doors` | [] | door sensors | someone seen with every door shut is still in until one opens, or 6 hours go by without seeing them. The first 90 s after a door moves don't count: they may be on their way out |
| `long_after_minutes` | 10 | 1–240 | how long in the room is a long stay |
| `long_delay_seconds` | — | ≥ 0 | after a long stay, unseen for this long = empty. Never shorter than `clear_delay_seconds` |
| `bedtime_entity` | — | an entity | on = the room is asleep |
| `asleep_delay_seconds` | — | ≥ 0 | the same, while the room is asleep |
| `media_kinds` | {} | player → `tv` · `music` | what each player is for. Sorted once from what Home Assistant says it is; yours to put right. Players are only listened to, never controlled |

### Room · changes by hand, and sleep (`rooms.<name>`)

| Setting | Default | Range | Meaning |
|---|---|---|---|
| `by_hand` | `empty` | `empty` · `time` · `fade` | how long a change made outside Lantern lasts: until the room empties, for `by_hand_min` (or until it empties, if that's sooner), or wearing off with a half-life of 45 min |
| `by_hand_min` | 120 | 5–720 | minutes, for `time` |
| `switched_on` | `adapt` | `adapt` · `keep` | a light that's switched on without saying how bright: gets the level for the time of day, or stays as it came on |
| `automations_hold` | false | bool | an automation's change is kept like one by hand. It never counts as evidence |
| `asleep_pct` | 5 | 1–100 | how bright the lights are that may come on while the room is asleep |
| `asleep_kelvin` | 2200 | 1500–6500 | and their colour |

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
| `curve` | `natural` | `natural` · `brightness_only` · `colour_only` · `fixed` · `switch` | natural = curve + colour; brightness_only = leave colour alone; colour_only = on, off and colour, and leave how bright alone; fixed = `fixed_pct` whenever needed; switch = on/off only |
| `comes_on` | `dark` | `dark` · `arrival` · `long` · `state` · `hand` | when it comes on by itself: whenever it's needed; only when someone walks into the dark (not when it gets dark around them); only once someone has been in for `long_after_minutes`; only in a state that uses it; never, only by hand. It goes off by itself either way |
| `asleep` | `off` | `off` · `dim` · `only` | while the room is asleep: stays off; at `asleep_pct` when it would be on; the same, and off the rest of the day |
| `once` | false | bool | gets its level and colour when it comes on, and keeps those until it goes off |
| `separate` | false | bool | brightness first, then colour, for bulbs that ignore one of the two when they come together |
| `fixed_pct` | 80 | 1–100 | level for `fixed` |
| `scale` | 1.0 | 0.25–2.0 | multiplies the curve (this lamp brighter/dimmer than the room) |
| `offset_pct` | 0 | −50–50 | added after scaling |
| `min_pct` / `max_pct` | 0 / 100 | 0–100 | final clamp while on |
| `kelvin_offset` | 0 | −1000–1000 | warmer (−) / cooler (+) than the schema |
| `soft_start` | `first_of_day` | `never` · `first_of_day` · `always` | when to fade in from off |
| `soft_start_speed` | `normal` | `fast` 2 s · `normal` 20 s · `slow` 2 min · `sunrise` 15 min | how long that fade takes |
| `lux_gain` | — | 0–5000 | lux this light adds at the room's sensor at 100 %; learned (Use what was learned) or set by hand. Unset = the room file's `bulb_lux_gain` |

## 3. Who wins (precedence, lowest first)

1. **Built-in defaults** (this document)
2. **Config files**: `settings.yaml`, `rooms/*.yaml`
3. **UI settings** (stored in Lantern's database)
4. **Locks**: a locked setting can't be changed by 3, by a reset, or by any future auto-tuning, until unlocked.

At run time, on top of the settings: the **switch** (§7) of the light's spot or room, if it isn't on automatic, replaces everything up to changes by
hand. Otherwise the room's **state** (§6), then **layers** (TV, party, sleep, wake, seasonal lift; each eases in and
out), then **pins** from learned patterns (pinned / off / ignore for a light in a learned pattern; a moment unlike any pattern
matches none), then **changes by hand**. A pin does outrank a change that's wearing off.

**Changes by hand.** Only what someone changed is held, and Lantern keeps minding the rest:

| Someone… | Held | Still Lantern's |
|---|---|---|
| sets a level | that level, exactly | the colour |
| picks a colour | that colour | the brightness |
| switches it off | off | |
| switches it on, without saying how bright | on, also in daylight | the level for the time of day, and the colour. With `switched_on: keep`, only the colour |

* It lasts until the room empties, or as `by_hand` says. Set in Lantern it's always until the room empties.
* Switched on in a room where nobody has been seen, a light stays on until someone has been in and left: maybe nothing in there
  can see them. From Lantern's own page it's 6 hours at most.
* Back to about the level it would have anyway (within 3 %) is automatic again.
* Falling asleep and waking up let go of everything set by hand before it, and so does a new word about the room or spot (§7).
* Who did it is worked out from Home Assistant's context. A person and a switch or remote count. An automation doesn't, unless
  `automations_hold` is on. Adaptive Lighting never does.
* A bulb that reports late where Lantern's own fade had got to isn't a person. One that someone sets while Lantern is fading
  it is theirs, and a command that was already on its way is taken back.

## 4. The pipeline (every tick, every light)

Each stage appears in the light's **trace** ("why is this light at 42 %?"), in this order:

| # | Stage | Does |
|---|---|---|
| 1 | `presence` | room occupied? zone occupied (for `own` zones)? → needed / idle / off |
| 1b | `area` | only when the room or the light's spot is switched (§7): on = as if fully dark, for every light; off = 0; alone = nothing is sent. States, layers and pins are skipped |
| 2 | `darkness` | `d` from ambient lux (or the sun), smoothed so a passing cloud doesn't flick lights |
| 3 | `curve` | general curve with the room's shape of the day → base level; night cap, eased in and out |
| 3b | `asleep` | only while the room is asleep: `asleep_pct` for the lights meant for it, 0 for the others. States, layers, pins and the seasonal lift are skipped |
| 4 | `light` | whether it's one to come on now (`comes_on`), then the light's curve mode, × scale, + offset |
| 4b | `intention` | the room's state, if one is on: × its share of the usual level, or the light's own share, warmer/cooler, or off for lights it silences. `fixed` and `switch` lights keep their level |
| 5 | `layers` | TV / party / sleep / wake blended by weight; seasonal lift |
| 6 | `clamp` | the light's min/max and the night cap: limits on what Lantern does by itself |
| 7 | `manual` | what a person did (§3): exactly the level or colour they set, for as long as it's held, whether or not anyone's seen. No limit holds this back |
| 8 | `pins` | pattern pin / off / ignore, when the moment fits a learned pattern |
| 9 | `output` | colour within what the bulb can do; `once` lights keep what they came on with; fade time (soft start/stop); only sent if anyone could see the difference (1 % or 50 K), and never while a fade is still on its way there |

## 5. Invariants (always true; tested)

* What a person sets is what the light goes to and stays at, day or night. A light switched off by hand isn't switched on again
  while someone is in.
* What was decided just before someone changed a light is never carried out after it.
* Out of touch with Home Assistant, Lantern does nothing at all: not knowing isn't the same as nobody in.
* A bulb is only ever set once: a Home Assistant group that shares bulbs with another light is left alone.

* Nobody present (after the clear delay) → the light is off, unless pinned, the room or its spot is switched on, or someone set it or
  switched it on since the room was last empty (§3).
* A room that's asleep only has the lights on that are meant for it, or that someone switches on.
* A light with `enabled: false`, or `ignore` pinned, or in a room or spot that's left alone, is never sent a command.
* Output never exceeds the light's `max_pct`, or the night cap during the night window (pins excepted).
* Dry run sends nothing to Home Assistant, not even what a person sets in Lantern; the page says so and offers to turn it off.
* Dry run is the app's `dry_run` option or the switch in Lantern, whichever changed last.
* An unchanged target is never re-sent, except when someone uses the room's switch.
* The engine takes one look at a time, so an "off" is never overtaken by an earlier "on".

## 6. States

(Called *intentions* in the code and API.) A state is something a room does again and again, kept as a **lean on the
general curve**, never a fixed level: a light at half of normal gets 30 % when the curve says 60 %, and 40 % when it says
80 %. In a room bright enough to need no light, it stays off.

**What's playing tells them apart.** The TV, music and quiet are three different moments, so an evening with music is never averaged
into one with a film. With both on, it's the TV.

**They come from the room's history** (`found.py`, `room_states.py`), not from a list. Learned patterns that amount to the
same thing are joined, and one counts once it has happened on 3 days. Until you name it, a state is called after when and
where it happens, and follows the history if that changes. Each light's level is what it was, divided by what the curve
would have given at that same moment. What counts:

* Levels Lantern set never count. Which lights are on or off counts from anyone else.
* How bright counts only if a person or an unknown device set it, or if nobody knows who did and the house has no
  Adaptive Lighting. Otherwise only on and off are learned, and the page says so.
* Days that disagree are not averaged: that light follows the curve.
* Changing one saves it. Your own level for a light always wins over the learned one, and can be undone.
* One you hide ("not a state") stays hidden.

| Setting | Default | Range | Meaning |
|---|---|---|---|
| `auto` | false | bool | let it set the lights whenever the room is recognised to be in it |
| `scale` | 1.0 | 0.05–1.5 | share of the usual level (the night cap and each light's `max_pct` still apply) |
| `kelvin_offset` | 0 | −2000–2000 | warmer (−) / cooler (+) than usual, for lights that follow the colour schema |
| `learned` | {} | room → light → share | what the history says; 0 = off. Redone every hour |
| `levels` | {} | room → light → 0.05–1.5 | your own share for a light, used instead of `learned` |
| `off` | {} | room → light groups | lights you keep off meanwhile |
| `patterns` | {} | room → learned patterns | the patterns in the history this state is made of |
| `triggers` | [] | `media` (`tv` · `music` · `any`) · `entity` · `schedule` | what else starts it |

**Who wins:** a person's choice (until the room empties, at most 6 h) › triggers, by priority › recognised, for states with
`auto` on, after the room has looked like it for 2 minutes › none. Choosing *Just the curve* holds off the others. A moment
unlike every state matches none. While a state is on, layers that react to media (`media == playing`) step aside.

**Guesses only ask.** They need a change by a known Home Assistant user, at a level close to the state's, in a
situation where that state was on during earlier days. Changes by Lantern, Adaptive Lighting, automations or unknown
devices are never clues. The same change on 3 days that matches nothing is offered as a new state. Changes made
*during* a state on 3 days are offered as its new `scale`, or as that light's new share if it has its own.

## 7. Switching a room or a spot

(`places.py`; a room is an *area* in the code and API, a spot is a zone with lights.) A place follows its sensors (`auto`)
until someone says otherwise.

| Word | Every light in the place | Until, unless told otherwise |
|---|---|---|
| `on` | the curve at `d = 1`: the room's `rhythm` or `max_pct`, under the night cap, whoever is or isn't seen | `empty`, or 6 hours |
| `off` | 0 | `empty`; `changed` if nobody's in |
| `alone` | never sent anything | `changed` |

* **A light goes by the nearest word:** its spot's, then its room's. **The newest word counts:** a word about the room takes back
  those about its spots, except `alone`. "Keep it that way" (the same word, `until: changed`) takes nothing back.
* `auto` for a spot whose room is switched makes it the exception: it follows its sensors, until the room's word goes.
* `empty` = the first time someone has been in and the room is empty again. For a spot it's the room that counts, too. `changed` = until the next word.
* A new word replaces the old one and any changes by hand; later changes by hand apply on top of it. It takes effect at once,
  with a 2 s fade.
* It's stored, so it survives a restart. Used while out of touch with Home Assistant, it happens once we're back.
* Lantern sets these levels, so they never count as evidence for states or the shape of the day. A single light someone sets
  in Lantern (`remote.py`) does count: that level is a person's choice.
* `POST /api/rooms/<room>/lights {light?, level?, kelvin?}` sets one light, or all of them; without a level or warmth it goes
  back to automatic. `POST /api/house/dry_run {on, rooms?}`: `rooms` are the ones Lantern runs, the others are left alone.
* `POST /api/rooms/<room>/switch {spot?, mode, until?}` · `POST /api/house/switch {mode: auto|off}`, which skips what's left
  alone and, for `off`, leaves empty rooms on automatic.

**In Home Assistant** (`Controls`, opt-in per room and per spot): an `input_select` helper that shows what goes for that place.
A room's and a spot's that change within 2 s of each other were set together, by a scene say: the spot is then the exception, whichever
is heard first. Lantern keeps what both sides last agreed on; whichever side differs from that has changed, and wins. A renamed helper is found again by its id; a deleted one is let go.

**In use, for Home Assistant** (`InUse`, opt-in per room): an `input_boolean` helper that shows whether Lantern takes the room to be
in use, delays and shut doors included. It only shows: switched by hand, it's put right. `POST /api/house/rooms/<room>/control
{what: switch|in_use, spot?, on}` adds or removes either helper.

## 8. Serviceability

**The lights never wait for the past.** Working the history out (hourly, or after an import) runs in its own thread. Until it's
done, the engine and the pages use what was known before.

* The whole house model is **versioned** (`version: 1`) and validated as one piece; every error is reported
  at once, with its path (e.g. `rooms.lounge.lights.overhead.offset_pct: must be between -50 and 50`).
* **Export / import** the whole model as one JSON file (backup, move to a new install, diff a change).
* Every light has a **trace** (§4). Nothing is a black box.
* **Health** lists anything that weakens decisions: sensors unavailable, lux fallback, contested lights.
