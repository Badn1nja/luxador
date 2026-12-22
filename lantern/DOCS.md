# 🏮 Lantern

Lights that follow presence and darkness, learned from your house. Open it from the **Lantern** sidebar panel.

## First start

- Starts in **dry run**: it computes and logs what it would do, but never touches your bulbs. Leave it on
  for the first week while Lantern records data, and turn it off on the Configuration tab when you're happy.
- Your house is set up on the **Setup** tab: add rooms (from a Home Assistant area or blank), add zones, and attach
  presence sensors, a lux sensor, media devices and lights to the room or a zone. The setup is stored in Lantern's
  own database; there are no config files to edit. (An install from before v0.10 has its old room files imported
  once, then they are ignored.)
- Each room needs **one light sensor**. Lantern works out the rest from it: how much is daylight and how much is your
  lamps, whether the room is dark, dim, bright or sunny, the highest and lowest in 24 hours, and when you'll next need
  light. If you already have a "24h max" sensor you can pick that too. With no sensor, or while it isn't reporting,
  Lantern goes by the height of the sun and says so.
- If a sensor sits somewhere dim, give the room its own "dark" and "bright enough" points in **Setup › Sensors**.
- Home Assistant access is automatic (Supervisor token); no URL or token needed.

## States

A state is something you do in a room, such as Film or Relax, as a share of the light it would normally get. In
**Setup › States**, Lantern also lists things it found in your history that differ from your usual. Name one and it
becomes a state, with a level for each light. It won't start by itself unless you add a trigger. If Adaptive Lighting is
installed, Lantern only learns which lights you use from old history, because it can't tell who chose the brightness.

## Options

| Option | What |
|---|---|
| `dry_run` | `true` = log only, `false` = drive the lights |
| `tick_seconds` | How often rooms are re-evaluated |

## One controller per light

Take the lights Lantern controls out of Magic Areas, Adaptive Lighting and any automations. Anything that
still writes to them shows up as **fighting** on *Home*, under *Changed by something else*.

## Pages

| Page | Answers |
|---|---|
| Home | What is each room doing, and what are you doing in it? |
| Charts | What happened, against what was planned? |
| Setup | Which sensors and lights belong where? |
| Tune | How much light, when, and why? |
| More | The raw history, learned patterns and the log |
