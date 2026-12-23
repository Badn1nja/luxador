# Lantern next to Adaptive Lighting and Magic Areas

What the lighting side of both does, and where it is in Lantern. Checked against the source of Adaptive Lighting 1.35.1 and
Magic Areas 4.4.2, for Lantern 0.33.0. It compares what you can do, not how: Lantern has fewer options where one does the job
of several.

✅ the same or better · 🔶 there, but different · ❌ not there

## Adaptive Lighting

| There | In Lantern | |
|---|---|---|
| Brightness by the sun (`min/max_brightness`, `brightness_mode`) | By how dark the room really is, from its light sensor, or the sun without one. One curve with a shape for each room | ✅ |
| Colour by the sun (`min/max_color_temp`) | Light level › Colour: by the clock or by the height of the sun, with your own warmest and coolest | ✅ |
| Which half to adapt (brightness or colour switch) | Per light: both, brightness only, colour only, one fixed level, or just on and off | ✅ |
| `take_over_control`: hands off what you changed | What you changed is kept exactly, and only that: dim a lamp and its colour still follows the day | ✅ |
| `take_over_control_mode` (pause all, or only what changed) | Always only what changed | ✅ |
| `autoreset_control_seconds` | When you change a light yourself › It lasts: until the room empties, a set time, or wearing off | ✅ |
| `adapt_only_on_bare_turn_on`: a switch-on that says how bright is yours | Always so | ✅ |
| `manual_control_on_external_turn_on` | A light you just switch on › Stays as it came on | ✅ |
| `only_once` | Per light: Set it once, then leave it | ✅ |
| `separate_turn_on_commands`, `send_split_delay` | Per light: Brightness first, then colour. The wait is worked out | ✅ |
| `skip_redundant_commands`, `expand_light_groups` | Always so | ✅ |
| Sleep mode (`sleep_brightness`, `sleep_color_temp`) | Sensors › When the room is asleep. You choose which lights may come on | ✅ |
| `sleep_rgb_color`: red at night | White only, down to 1500 K | ❌ |
| `initial_transition`, `transition` | Per light: when to fade in, and how slowly | ✅ |
| `intercept`: right from the first moment | Lantern hears the switch-on and sets the light straight after, so it can come on at its old level for a moment | 🔶 |
| `detect_non_ha_changes`: changes made outside Home Assistant | Always on, for every change Home Assistant hears about. Lantern doesn't ask a light that stays quiet | 🔶 |
| `sunrise/sunset_offset`, `_time`, `min_`, `max_` | Not there. The night has its own hours, with easing before and after | 🔶 |
| `intensity`: one dial over everything | Not there. A room has a slider for all its lights | 🔶 |
| `adapt_delay` | Not there | ❌ |
| `prefer_rgb_color`, `use_xy_for_color_temp` | Not there | ❌ |
| Services `apply`, `set_manual_control`, `change_switch_settings` | Lantern's own pages, and a dropdown per room or spot for automations. No services | 🔶 |

## Magic Areas

| There | In Lantern | |
|---|---|---|
| Presence from the area's sensors, `clear_timeout` | Sensors › Who's in | ✅ |
| `keep_only_entities` | Sensors › Only keeps it in use | ✅ |
| Extended state (`extended_time`, `extended_timeout`) | Sensors › A long stay | ✅ |
| Sleep state (`sleep_entity`, `sleep_timeout`) | Sensors › When the room is asleep | ✅ |
| Wasp in a box | Sensors › Doors. For several doors, and it gives up after 6 hours | ✅ |
| BLE trackers | A person, a tracker, or a sensor that names the room can say who's in | ✅ |
| Presence hold | The room's switch: On, until it empties or for six hours; Keep it on makes it stay. A switch can also be one of its sensors | ✅ |
| Light threshold (`dark_entity`, aggregates) | One light sensor, with the lamps' own light taken off | ✅ |
| Light groups: overhead, task, sleep, accent | Each light has its own settings, and spots group them | ✅ |
| `*_act_on`: only when someone comes in, or also when it gets dark | Per light: Comes on | ✅ |
| `*_states`: only when extended, asleep or accented | Per light: Comes on, While the room is asleep, and states | ✅ |
| Accented state (`accent_entity`) | A state started by a switch or sensor | ✅ |
| Light control switch per area | Automatic, On, Off or Leave alone, per room and per spot | ✅ |
| Area state for automations | An "in use" helper. Not dark, extended or asleep | 🔶 |
| `media_player`: something's on | It's told apart: the TV and music are different states. Players are never controlled | ✅ |
| Floors, interior, exterior and the whole house as areas | All off and All automatic do every room. No floors | 🔶 |
| Fans, climate, covers, moving media to the room you're in, health sensors, averages of sensors | Not lighting, so not there | ❌ |

## Only in Lantern

* It learns from your history: what a room does again and again, how bright each hour usually is, and what to expect today.
* Every light can say why it's at its level.
* Charts of what happened next to what was planned: a day, a week, a year.
* Dry run: see what it would do before it touches a light.
* It takes its own lamps off what the light sensor says, so a room doesn't go bright, then dark, then bright.
