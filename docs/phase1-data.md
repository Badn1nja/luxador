# Phase 1 · Data — design

Goal: one trustworthy dataset that describes *what the house was doing* and *what the lights were*, every
5 minutes, going back as far as Home Assistant remembers. Everything predictive (intents, wake-up times,
learned light levels) is built on top of it. Garbage in, garbage out, so every number has a known source.

## 1.1 Traceback: where past data comes from

| Source | What | How far back | Used for |
|---|---|---|---|
| HA recorder history (`/api/history/period`) | Every state change + attributes: light on/off, brightness, kelvin, rgb; presence and zone sensors; media player; lux sensors; `sun.sun` elevation; bedtime switch | `recorder: purge_keep_days` (default **10 days**) | The 5-minute grid, labels, model |
| HA long-term statistics (`recorder/statistics_during_period`, hourly mean/min/max) | Numeric sensors with a `state_class`: **indoor + outdoor lux** | Kept forever | Seasonal lux baselines (hour × month) |
| Live capture | Same entities as history, recorded as they change | From now on | Keeps the grid growing past the recorder purge |

Lights have no long-term statistics, so light-level history only reaches back as far as the recorder keeps.
To get more, raise `purge_keep_days` in HA before importing. Lantern keeps its own copy from then on.

All of it lands in one raw table, `ha_history (entity_id, ts, state, attrs)`, whether imported or live, so
there is exactly one source of truth.

## 1.2 The grid: `slots` (one row per room per 5 minutes)

| Column | Meaning | Source |
|---|---|---|
| `slot` | Local start time of the 5-minute slot | HA's configured time zone |
| `minute_of_day`, `weekday`, `daytype` | Clock features (`weekday` / `weekend`) | derived |
| `lux_in` | Indoor lux at slot midpoint | room `lux_sensor` |
| `lux_out` | Outdoor lux | `outdoor_lux_sensor` in settings (optional) |
| `sun_elev` | Sun elevation in degrees | `sun.sun` |
| `occupied` | Any room or zone presence sensor on during the slot | room `presence` |
| `zones` | Zones occupied during the slot | room zones |
| `media` | Any TV or music player playing | room `media_sensors` |
| `lights` | Per-role brightness % at slot midpoint (max of the role's bulbs; 0 = off) | room `bulbs` |
| `set_by` | Who set that level: `lantern`, `user`, `adaptive_lighting`, `automation`, or `integration` (a wall switch, remote or unknown device). Absent for imported history: HA doesn't keep it | HA context, live only |
| `light_max` | Brightest role | derived |
| `intent`, `intent_source` | Rule label (see below) | labeller |

Missing data stays missing (`NULL`), never guessed.

## 1.3 Intents and labels

Intents describe what the house is doing, not what the lights should be:

| Intent | Rule-based label (first pass; your corrections override it) |
|---|---|
| `sleep` | Longest stretch between 19:00 and 11:00 of at least 3 h with no light above 15 % and no TV |
| `nightlight` | A slot inside that sleep stretch where a light was on at 15 % or less |
| `wake` | First 30 min after the sleep stretch ends, if it ends between 04:00 and 12:00 |
| `away` | Nobody present, no lights, not in a sleep stretch |
| `evening` | Active (presence, light or TV), the sun below the horizon (or after 18:00 with no sun data), and after 14:00 or before 04:00; a dark winter morning is `day`, not evening |
| `day` | Any other active slot |

Rule labels are scaffolding: they name what a learned pattern mostly is (its majority intent).

## 1.4 Prediction: kept simple

Three honest tools, no hidden model:

* **Today's forecast** (`forecast.py`): each past day is 96 quarter hours, each with the state the room was in (or nobody in,
  asleep, not sorted). Past days are weighed by how much they're like today: same weekday 1, other day of the same kind
  0.6, weekday against weekend 0.05; halved every 28 days; and down to a twentieth when the last three hours went
  differently. The chance of something is the weighted share of days that had it. To know if that's any good, each of
  the last 28 days is forecast again at 06:00, 12:00 and 18:00 from only the days before it, and so is the plain guess
  "the usual weekday, or weekend day, at this time". The one that was right more often is used; both scores are shown.

* **What goes together** (`together.py`): every signal as yes/no per 5 minutes. For each one: what's usually
  true at the same time (P(B | A) and lift), its usual hours per weekday/weekend, when it typically starts
  (each cluster separately, so a 07:00 and a 17:30 start are never averaged into 12:15), and P(on | this hour,
  this kind of day) as the prediction for *now*.
* **Learned patterns** (discovered states, below): the same grid grouped into recurring contexts, used under
  the hood to suggest structure and to carry pattern pins.

Removed in v0.7: the separate intent model (naive Bayes), arbitration/`intents.yaml`, user intent labels, and
Gemini's hardcoded "Relaxing/Working" guesses. Four answers to one question became one.

## What gets graphed (Charts and States)

1. **What goes together** (table, see 1.4).
1. **Light traceback heatmap:** hour × weekday, median brightness of the brightest role.
2. **Lux by hour:** median indoor vs outdoor lux (and sun elevation).
4. **Wake / sleep times:** one dot per day, with the median band.
5. **Coverage:** days imported, slots, missing-data share per signal, labels per intent.

## Discovered states (the "double helix")

Two strands, wound together:

1. **Context strand:** each 5-minute slot is reduced to time of day (circular), weekday/weekend, daylight,
   presence, each zone, TV, and time since last activity. Identical contexts merge, then a weighted k-means
   finds up to `max_states` (default 28) states. The number is chosen by silhouette: the largest k within
   10 % of the best score, each state covering at least 1 % of the data. Light levels are *not* in the context.
2. **Behaviour strand:** per state, per light role: how often it's on, median brightness and kelvin, and
   brightness **by daylight** (dark → twilight → low sun → daylight). That is each bulb's own learned rule
   for that condition, read-only for now.

States get a plain description ("weekdays · 20–23 · sofa · TV on · active · dark") and a majority intent,
so intent layering still applies. Names you give stick to the state's centre, so they survive rebuilds.

## Roadmap

| Phase | What |
|---|---|
| 0 · Structure | HOUSE → ROOM → ZONE. Room picker in the UI; HA areas compared with configured rooms (read-only). **(built)** |
| 1 · Data | Traceback import, 5-minute grid, rule labels, intent model, discovered states, Data page. **(built)** |
| 2 · Learn presence | Name patterns/states, label ground truth. **(built, grows with use)** |
| 3 · Learn lighting | Feed the arbitrated intent + each state's per-light behaviour into the resolver, starting from an empty room YAML. |
| 4 · Custom event log | Your own markers, "trigger" or "suspected" (e.g. *"Fridays ~17:00, people over"*), logged as events with time/day. They join the context strand as features, so they can split or merge discovered states. Same shape as today's time-range labels. |
| House level | HOUSE → ROOM → ZONE: house-wide states (asleep, away, waking) built from all rooms, which rooms then inherit. Sleep is really a house state, not a lounge state. |

## Storage: nothing grows forever

Measured on a simulated month of live running, one room: the old 5-second tick log was 104 MB/month. Now:

| Data | Kept |
|---|---|
| Raw HA history (`ha_history`) and the 5-minute grid (`slots`) | `detail_days` (default 90), the window the models train on |
| The same grid after that window (`slot_archive`), every 5 minutes, not averaged | `history_days` (default 730) |
| Changes people made (`corrections`), with lux, sun, zones, TV and state at that moment | forever |
| Tick log (`raw_events`, now every 5 min) | 7 days |
| Audit log (`causal_log`, only real moves ≥ 2 %) | 14 days |
| `light_samples`, `foreign_writes` | 30 days |
| `seasonal` (week × hour × daytype sums), `lts_hourly` | forever, about 1 MB per room |

Slots that age out of the detail window are archived whole and folded into `seasonal` exactly once. The database is compacted weekly.
Setup › History shows how much space it takes.

## The yearly model

The sun is computed for every hour of the year from the home's latitude/longitude (24 × 365, cached, ~0.4 s),
so it works from day one and in either hemisphere. Optional **seasonal compensation** (`seasonal.enabled`):

* **Winter lift:** daytime brightness up to +15 % and +300 K on the shortest day, scaled by how short the day
  is versus the equinox, between `day_start` and `day_end`.
* **Summer later:** the evening curve shifts later by a third of how much later sunset is than at the equinox
  (clock time, so DST counts), capped at 45 min. Winter never pulls evenings earlier unless you set
  `winter_earlier_max_min`.

Your own behaviour accumulates in the `seasonal` table alongside it, so the compensation can later be checked
against (and learned from) what you actually did.

## Learned patterns

Patterns are the raw evidence; **States** shows what they add up to. Patterns that are one habit are joined into one state,
and *What goes together* on the same page lists the signals behind them. Names, merges and levels fixed in an older version
are keyed to a pattern's centre in context space (not its number), so they survive every rebuild. A level fixed that way
still applies, and its state has a button to remove it.

## Locks: tunable, not a black box

* **Seasonal lift** is tunable live on Tune, in the year card (sliders, saved in the database, over
  `settings.yaml`), with the arithmetic for today shown underneath.
* The curve, each light and the seasonal settings have a **Keep these as they are** switch. A locked value can't be changed (not by a slider, a reset,
  or any future auto-tuning) until it is unlocked. Future inference only proposes changes to
  unlocked values and says why.
