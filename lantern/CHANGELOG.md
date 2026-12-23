# Changelog

## 0.33.1

- Fixed: a new "in use" helper could show the wrong thing for its first minute.

## 0.33.0

**What you change yourself stays, and Lantern now does nearly everything Adaptive Lighting and Magic Areas do for lights.** What it
doesn't do is in [the comparison](https://github.com/Badn1nja/luxador/blob/main/docs/COMPARISON.md).

**When you change a light yourself**, at the wall, with a remote or in Home Assistant:

- **It stays exactly there** until the room empties. It used to drift back while you were still in. If you liked that, choose
  "Not long: it wears off slowly" on the room's Lights page, or have it last a set time.
- **Only what you changed is kept.** Dim a lamp and its colour still follows the day; pick a colour and its brightness does.
- **A light you just switch on** stays on, also in daylight, at the right level for the time of day. Or as it came on, if you
  choose that.
- What automations do can be kept too, for remotes that work through one. Lantern never learns from those.

**Each light**, on the Lights page:

- **Comes on**: whenever it's dark, only when you walk into the dark, only when you stay a while, only in a state that uses it, or
  only when you switch it on.
- **While the room is asleep**: off, very dim, or a night light that's off the rest of the day.
- Colour only, set once and then left alone, and brightness first and then colour.

**Who's in**, on the Sensors page:

- Sensors that only keep a room in use, doors (someone behind a shut door is still in), and a longer wait after a long stay.
- People, trackers and switches can say someone's in, and so can a sensor that names the room.
- **When the room is asleep**: pick a switch or schedule, and only the lights meant for it come on.

**And:**

- **TV and music are told apart.** An evening with music is a different state from one with a film, and either can start a state.
  Players are only listened to, never controlled. If a room has a speaker, its states are worked out again after the update.
- **Colour can follow the sun** instead of the clock, on Light level.
- **A room can show "in use" in Home Assistant**, for your automations. Add it on the room's Settings page.
- A light Home Assistant no longer has is shown as gone, instead of being sent commands.
- Fixed: a light switched off at the wall while it was fading up could come back on.
- Fixed: a light set by hand just as Lantern was changing it could be put back to Lantern's level.

## 0.32.0

**Spots have a switch of their own.** A spot is a part of a room, such as the sofa or a desk.

- **Automatic, On, Off or Leave alone** for each spot with lights of its own, on the room's Now page. Overview shows it too
  when a spot does something else than its room.
- **A spot can be the exception:** everything off but the desk, or the desk on automatic while the rest of the room is off.
- **The newest word counts:** switching the whole room switches its spots too, except spots you leave alone.
- **In Home Assistant:** a spot can have its own dropdown, next to the room's. They're together on the room's Settings page.
- "All off" also turns off a spot that Lantern runs in a room it otherwise leaves alone.
- A light's card now says so when its room or spot is switched on or off.
- Fixed: taking a room out of Lantern while Home Assistant was away could leave its dropdown behind, and using that
  dropdown afterwards stopped Lantern from setting any light.

## 0.31.0

**Every room has its own page, and you can set the lights yourself.**

- **A new layout.** Along the top: General, then each room. Under it, what you can look at: a room has Now, Lights,
  Sensors, Day, States, Charts and Settings. General has Overview, Light level, Year and Settings. What counts for every room
  is only in General, and what's about one room is only in that room. Home, Tune and Setup are gone; everything on them moved.
- **Set the lights.** On a room's Lights page every light has a slider for brightness, one for warm to cool if it can do
  that, and "Back to automatic". Now has one slider for every light in the room. A light stays where you put it until the
  room empties, also after a restart, and Lantern learns from it like from any change you make.
- **Dry run is a switch in Lantern**, under General › Settings. Turning it off asks which rooms to start with; the others
  are left alone. It used to be only on the Configuration tab in Home Assistant, which still works: the last change counts.
- What each light does by itself, and why it's at its level, are now with the light.
- Your own habits for "dark" and "bright enough" are now used for the room they were learned in, not for every room.

## 0.30.0

**Turn whole rooms on and off.** Every room on Home now has one switch with four choices:

- **Automatic**: Lantern follows who's in and how dark it is, as before.
- **On**: every light, as bright as this time of day allows, even if no sensor sees you. Until the room empties, or for six
  hours at most.
- **Off**: every light, even with someone in. Until the room empties. In a room that's empty already, until you change it.
- **Leave alone**: Lantern doesn't touch the room's lights at all. Handy for trying it out on one room at a time.

"Keep it on" and "Keep it off" make it last until you change it. A lamp you change by hand still wins.

- **All off** and **All automatic** do every room at once. A room that's empty comes on again when someone walks in, and
  rooms you leave alone stay that way.
- **The same switch in Home Assistant.** Setup › Room can add it as a dropdown, for dashboards, automations and voice. Both
  sides stay in step, also after a restart.
- Fixed: something that changed in the moment Lantern was connecting to Home Assistant could be missed.
- A light that's set to be left alone no longer shows up in the log as switched off.

## 0.20.3

The first version tried with dry run off, in a pretend house with its own room, sensors and lights. That turned up faults
dry run had been hiding:

- **Fixed: off by hand stays off.** A light you switched off came back on within a minute. Now it stays off until the room
  empties.
- **Fixed: you can turn a light up at night.** Whatever you set was held down to the night level. Limits now only apply to
  what Lantern does by itself.
- **Fixed: losing Home Assistant leaves the lights alone.** Lantern took it for an empty room and switched them off.
- **Fixed: groups of lights.** If a room had both a group and its bulbs, Lantern set the bulbs twice and undid what you
  did to one of them. It now leaves such groups alone, and Setup › Lights offers to take them out.
- **Fixed: every TV counts.** Only the first media player of a room was recorded. Import history again to fill in the rest.
- **Fixed: the soft start.** A second command cut it short after a few seconds.
- A room's lights come on together, instead of one by one, and get far fewer commands.
- A bulb that lost power, or a command that failed, is put right by itself.
- **New: states that prove themselves.** When a state would have set your lights right at least four times out of five, on
  at least six days, Home asks whether Lantern may do it from now on. It asks once, and "No thanks" is remembered.
- The log calls people by their name in Home Assistant, and lists a change by hand once.

## 0.20.2

- **New: what to expect today.** States shows what the room did so far and what's likely for the rest of the day, and Home
  shows what's next. It goes by past days like today, or by your usual weekday or weekend day if that has proved better.
- It says how often it was right on days it hadn't seen. It never changes a light by itself.
- Home's strip leaves out the hours when nobody is likely to be in and up.

## 0.20.1

- **Fixed:** once an hour Lantern stood still while it worked your history out again, for 15 seconds or more on a small
  box, and lost its connection to Home Assistant. That work now happens beside the engine, so lights and pages carry on.
- Importing history and opening a chart no longer hold up the lights either.
- The hourly work is lighter, and only writes what changed, which is kinder to an SD card.

## 0.20.0

- **One design, five pages:** Home, Charts, States, Tune and Setup. "More" is gone: what was useful in it now sits on the
  page it belongs to.
- **States come only from your history.** Yoga, Film and Relax are no longer made up for you, and "Automatic" isn't a
  state. Ones you had changed are kept. A room's states are what it's seen to do again and again, named after when and
  where, and you can rename them.
- **A state can set the lights by itself.** Turn on "Let it set the lights" and it does, once the room has looked like
  that for two minutes. It's off until you say so.
- **Not 100% from the start.** Each room can have its own brightness for each hour of the day, learned from its history.
  Home offers it; nothing changes until you accept. You can also set any hour by hand.
- **No more jumps at night.** Lights ease down before night starts and back up after it ends, instead of switching
  between the night level and full.
- **Every chart in one blue.** Day, week and year each show what happened next to what was planned, light by light.
- **Fixed:** the plan could sit at 0% because of one old light reading, or when no spot in the room was occupied.
- **Fixed:** merging or removing a light that had its own settings switched the whole house to simpler rules.
- **Plain words** in "why, right now" and in the log. New lights are called what Home Assistant calls them.

## 0.14.0

- **States found in your history.** Setup › States lists things you seem to do that differ from your usual, such as "TV on,
  sofa, 20:00–23:00, lamp at about 30%". Name one, add it to a state you have, or say it's nothing.
- **A level for each light.** A state can now set every light in a room separately, still as a share of normal.
- **Honest about brightness.** If Adaptive Lighting is in the house, old brightness isn't taken as your preference; only
  which lights were on or off is.
- **Suggestions are per light** when the light you keep changing has its own level.
- **Learned patterns can now say "none of these".** Before, the nearest one was always picked, so a pinned light could
  change at a moment that didn't really fit.
- "Intentions" are now called **States** everywhere. Yours are kept.

## 0.13.0

- **One light sensor per room.** Pick it in Setup › Sensors and Lantern works out the rest: daylight without your lamps,
  dark / dim / bright / sunny, the 24-hour high and low, and when you'll next need light. A "24h max" sensor you already
  have can be used as the peak, and is no longer offered as the main sensor.
- **A room can have its own "dark" and "bright enough" points,** and Lantern suggests them if its sensor never sees much
  daylight.
- **Sensors say when they aren't reporting,** in plain words, and Lantern goes by the sun until they're back.
- **Tidier pages, one name.** Everything is just Lantern now: Home, Charts, Setup and Tune, with Data, Patterns and the
  Log under More. Sensors and lights are set up in one place instead of two.
- **Fixed:** the Log mixed local time and UTC, so summer entries could be an hour out.
- **Removed, because nothing used them:** OPNsense and network devices (their recorded minutes are deleted), sensor
  profiles, entities attached to "home", activities, and a light sensor per zone. Rooms that listed a network device
  keep working without it.

## 0.12.1

- **Adding a room is rebuilt.** Home lists your Home Assistant areas with one Add button each. You check the lights and
  sensors, then add the room and import its history from the same page.
- **Pages that need a room say so** and link to adding one, instead of showing half-empty cards.
- **Phone fixes:** long entity names and the seasonal sliders no longer run off the screen.
- Questions such as naming a zone or removing a room now use Lantern's own box, not browser pop-ups.

## 0.12.0

- **Intentions:** tell a room what you're doing (Yoga, Film, Relax, or your own). Each is a share of the usual light,
  never a fixed level. Start one yourself, with a trigger, or say yes when Lantern asks. Edit them in Setup › Intentions.
- **Charts:** day, week and year, with what happened against what was planned.
- **History worth learning from:** every dim is recorded with who or what made it, five-minute detail is kept for two
  years, and changes people make are kept for good.
- **Fixed:** lost dimming history, a flat sun line on the day chart, slow fades and dropped bulbs mistaken for people,
  ignored `LUXADOR_*` settings, and "Apply learned" failing on one bad daylight estimate.
