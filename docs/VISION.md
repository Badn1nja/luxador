# 🏮 Lantern · vision and where we actually are


## The vision (one sentence)

**Lights that do the obvious thing on their own:** on when someone's in a room and it's dark enough to need
them, as bright as the darkness calls for, warm in the evening, off when you leave, and only one thing
controlling each light. Learned from your house, never a black box.

## The core loop (everything else is optional)

```
presence (room / zone)  ×  darkness (lux, or the sun)  →  general curve  →  each light's settings  →  HA
```

That loop is the product. Data and learning exist to tune it and to show *why*.

## Design rules

New work has to pass all of these. If it can't, it waits.

1. **One name.** It's Lantern. Pages are named after what they do; parts of the code don't get brand names.
2. **Every setting does something.** Nothing is shown, saved or asked for until the lights or charts use it.
3. **Pick once, work out the rest.** One light sensor per room gives daylight, highs, lows, words and the outlook.
   Use a sensor you already have when it's better, and fall back when it drops out.
4. **One set of facts.** Raw sensors are cleaned in one place (`readings.py`), and the engine, pages and learning share
   the same answer.
5. **One place for everything.** What counts for every room is in General, what's about one room is on that room's pages, and
   what's about one light is with that light. Each page answers one question. There's no drawer for leftovers.
6. **Suggest, never silently change.** Say why, let the person decide, and remember a no.
7. **Nothing made up.** States, shapes and levels come from the house's own history, or from you. No presets.
8. **Say when you don't know.** A missing or broken sensor is named, never replaced with a made-up number.
9. **Light only.** Heating, fans and network devices can wait until this is finished.
10. **One look.** The same parts on every page, and one blue for every chart: darker is dimmer, grey is off, empty means
    nothing was recorded. Green, amber and red are only for status, and never without words.

## Phases

| Phase | Goal | Done when |
|---|---|---|
| **0 · Structure** | Lantern knows which lights, sensors and zones belong to which room | Rooms match HA areas; every light owned by one zone |
| **1 · Data** *(we are here)* | Trustworthy record of what the house did, plus the core loop running in **dry run** so you can compare "would do" against reality | A week of real history imported; the timeline shows presence, lux and real light levels; the dry-run trace looks right |
| **2 · Presence** | Room/zone presence you can trust (clear delays, zone ownership, signals) | Presence on the timeline matches what you remember |
| **3 · Lighting** | Dry run off: the core loop drives the bulbs | A week with no "why did it do that?" |
| **4 · Learning** | States and seasonal tuning feed back into the curve | Suggestions you accept, never silent changes |

## Inventory (audit of v0.6.0, cut in v0.7.0)

### ✅ Real and core: keep

| Piece | Why it stays |
|---|---|
| HA bridge (connect, send-on-change, own-change detection, dry run) | The only way anything reaches a bulb |
| Rooms + zones config, room/zone presence with clear delay | Phase 0/2 foundation |
| **Standard engine**: general curve × presence, zone-owned lights, per-light settings, trace | The core loop |
| Curve, light and why pages: curve, room › zones › lights, grid, "why, right now" | The control surface for the core loop |
| History import + live capture + 5-minute grid | Phase 1 itself |
| Data page: timeline, coverage, light heatmap, sleep/wake times | How you *see* Phase 1 data |
| Retention + storage card | Keeps the database from bloating |
| Contested lights (who else touched a light) | Finds the "group warfare" you wanted gone |
| HA areas vs rooms | Phase 0 |

### 🟥 Fake or dead: cut

| Piece | The problem |
|---|---|
| **Sandbox snapshot** (439 lux, frozen light states) shown whenever HA isn't connected | Fake numbers that look real |
| **Tweaks & Guards** (5 tweaks) | Saved to YAML, read by nothing |
| "Rolling Memory & Sleep Guards" card | Decorative: hardcoded 85 % bar |
| `traits` | Parsed, never used |
| Bulb lux-gain *learning* (`bulb_lux_gain` table) | Never called; the static gains stay |
| Heuristic state ("Relaxing", "Working"…) + confirmation banner | Hardcoded guesses (Gemini) |
| 24 h simulator + TV time-warp | Runs the *legacy* rules, so it no longer shows what the engine does |
| Lux drift (`clean_hourly`, `yearly_baselines`) | Superseded by the seasonal table + HA long-term stats |
| `raw_events` tick log, `light_samples`, "Last week says" preview | Duplicates of the 5-minute grid |
| Learned baseline offsets (silent EWMA from manual nudges) | A hidden learner changing brightness: Phase 4, not now |
| "Build Phases" card | Replaced by this page |

### 🅿️ Real but early: park behind one "Insights" drawer (Phase 2–4)

| Piece | Why park it |
|---|---|
| Four overlapping "state" systems: presence patterns, intent model + labels + layering, discovered states + pattern pins | Useful later; right now it's four answers to one question |
| Yearly sun model + seasonal lift | Real maths; off by default; tuning belongs in Phase 3/4 |
| Legacy rules engine, overlays YAML studio, rule add/remove | Kept as the fallback engine; editing UI hidden |

## Pages (v0.31.0)

Two levels: General or a room, then one thing about it.

| General | Holds |
|---|---|
| **Overview** | Each room now with its switch, everything off, what changed and why, adding a room |
| **Light level** | The curve and the night, for every room |
| **Year** | The sun and the seasonal lift |
| **Settings** | Dry run, storage, a copy of the settings |

| A room | Holds |
|---|---|
| **Now** | Its switch and those of its spots, all its lights at once, its state, today so far and next, what Lantern would like to ask, what changed and why |
| **Lights** | Each light: setting it, what it does by itself, why it's at its level. Which lights are in the room |
| **Sensors** | Presence, spots, the light sensor with its own dark and bright points, TV and music, daylight and lamps |
| **Day** | The shape of the day, and a typical day |
| **States** | Today and what to expect from it, a usual day, each state's lights, and the evidence behind them |
| **Charts** | Day, week and year: what happened next to what was planned |
| **Settings** | Name, history and import, the switch in Home Assistant, removing it |

Replaced in v0.31.0: Home, Tune and Setup, which mixed what counts for every room with what's about one.

Cut in v0.20.0: More (Data, Patterns, Log), whose useful parts moved to the page they belong to, and the made-up states.
Cut in v0.13.0, because nothing used them: OPNsense and network devices, sensor profiles, entities attached to "home",
activities (states replaced them) and a light sensor per zone.

API: dead endpoints removed. Every number on screen comes from Home Assistant or your
history; offline, the screens say so.

## States: one idea, three steps

A state joins what used to be two things: patterns Lantern learned and intentions you made up.

1. **Find and use** *(built, v0.20.0)*: a room's states are read from its history, each light with its own level. You can
   rename one, change it, or let it set the lights.
2. **Predict** *(built, v0.20.2)*: States and Now show what to expect from the rest of today, next to what happened, with
   how often such a forecast was right (`forecast.py`, see phase1-data 1.4). It's only shown; it never sets a light.
3. **Act** *(built, v0.20.3)*: Now offers to let a state set the lights once it has proved itself: right at least four
   times out of five, on at least six days, each judged by the other days (`found.py`, `kept_to`).

## Switching rooms (built, v0.30.0)

What Magic Areas does with a light group, a presence hold and a "light control" switch per area is one switch here: automatic,
on, off or leave alone (STANDARD §7). It's on Overview, on the room's Now page and, if you want, in Home Assistant. Spots in a room have the same switch *(built, v0.32.0)*: a spot can be the exception to
its room, and the newest word counts.

## Setting the lights (built, v0.31.0)

Lantern is also the remote control: each light, or all of them, to a level and a warmth that holds until the room empties.

## Next to Adaptive Lighting and Magic Areas (built, v0.33.0)

Nearly everything the two do for lights is here too. What isn't is listed in
[COMPARISON.md](COMPARISON.md). Speakers and TVs are only listened to: what's playing tells one state from another.

## Next: a clearer layout, temperature and air (planned)

Written out in [PLAN-COMFORT.md](PLAN-COMFORT.md). They're shown, never controlled: Lantern stays about light.

## Charts (built)

Day, week and year on one page (`charts.py`), all drawn the same way: time by light level, in one blue. "Planned" is the
engine re-run with today's settings as if someone were in, using the measured lux where there is one, so tuning the curve
shows how it would have fitted the past. Hourly sums (`hourly` table, about 9,000 small rows per room per year) are kept
forever, so years stay separate.

## The Activity layer (original proposal)

> **Built in a simpler form as states** (docs/STANDARD.md §6): found in each room's history, and a *share* of the
> one general curve instead of a library of separate curves. Per-zone activities are still open.

The structure gains one level: **HOME › ROOM › ZONE › ACTIVITY**. An activity is something you *do* in a zone
(watching TV on the sofa, working at the desk, a party) and its main job is to **pick a curve**.

```yaml
zones:
  sofa:
    lights: [loungetv]
    activities:
      tv:    { when: "media == playing", curve: relax }     # softer, warmer
  desk_kwn:
    lights: [kwn_desk, kw_desk_led]
    activities:
      work:  { when: "zone.desk_kwn == on", curve: focus }  # crisper, cooler
```

* **Curves become a small library** at house level: `general` (today's curve), plus e.g. `relax`, `focus`,
  `party`; each is the same handful of settings (dark/bright lux, min/max, shape, colour schema).
* A zone uses `general` unless one of its activities is on; then its lights follow that activity's curve.
  Party is just another activity with a colourful curve; "both" = party on the accents, focus on the desk.
* **Activities are suggested from the data, never required:** "What goes together" already shows "TV on goes
  with the sofa, weekdays 20:00–22:00" and "desk active weekdays 17:00–20:00"; one click turns that into an
  activity. Learned patterns stay under the hood as the evidence, not as a concept you manage.

