# 🏮 Lantern

Lights that follow presence and darkness, learned from your house. Open it from the **Lantern** sidebar panel.

## First start

- Starts in **dry run**: it computes and logs what it would do, but never touches your bulbs. Leave it on
  for the first week while Lantern records data, and turn it off on the Configuration tab when you're happy.
- Add rooms on **Home**, from a Home Assistant area or by hand. Change them in **Setup**: sensors, lights, and spots in
  the room such as a sofa or desk. The setup is stored in Lantern's
  own database; there are no config files to edit. (An install from before v0.10 has its old room files imported
  once, then they are ignored.)
- Each room needs **one light sensor**. Lantern works out the rest from it: how much is daylight and how much is your
  lamps, whether the room is dark, dim, bright or sunny, the highest and lowest in 24 hours, and when you'll next need
  light. If you already have a "24h max" sensor you can pick that too. With no sensor, or while it isn't reporting,
  Lantern goes by the height of the sun and says so.
- If a sensor sits somewhere dim, give the room its own "dark" and "bright enough" points in **Setup › Sensors**.
- Home Assistant access is automatic (Supervisor token); no URL or token needed.

## Turning a room on or off

Every room on **Home** has a switch:

| Choice | What it does | Until |
|---|---|---|
| Automatic | follows who's in and how dark it is | |
| On | every light, as bright as this time of day allows, even if no sensor sees you | the room empties, or six hours |
| Off | every light, even with someone in | the room empties; for an empty room, until you change it |
| Leave alone | Lantern doesn't touch these lights | you change it |

**Keep it on** or **Keep it off** makes it last until you change it. If you change one lamp by hand meanwhile, that lamp
does what you set. With more than one room, **All off** and **All automatic** do them all, except rooms you leave alone.

**Trying Lantern on real lights?** Set every room but one to *Leave alone*, then turn dry run off.

**From Home Assistant:** *Setup › Room › Add it* makes a dropdown such as `input_select.lantern_living_room` with the same
four choices. In an automation, use the action *Select: Select option* on it.

## States

A state is something a room does again and again, such as "Weekday evening, TV and sofa". Lantern finds them in the
room's own history, once something has happened on at least three days. None are made up. On **States** you can see when
each one happens and what each light does then, as a share of what the curve would give.

A state only sets the lights if you turn on **Let it set the lights**. Once one has proved itself, Home asks if you want
that: it has to have been right at least four times out of five, on at least six days, each judged by the other days. You can also rename it, change any light, say it's
the same as another, or hide it. If Adaptive Lighting is installed, Lantern only learns which lights you use from old
history, because it can't tell who chose the brightness.

**Today** at the top of States shows what the room did so far and what's likely for the rest of the day; Home shows what's
next. It also says how often that was right on days it hadn't seen, next to simply expecting your usual weekday or weekend
day. It's only a forecast: it never changes a light. It needs three days of history, and gets a score after about six.

## The shape of the day

The curve decides whether a room needs light. The shape of the day decides how bright it goes at each hour. It starts
flat. Once a room has three days of history after dark, **Home** offers the shape its lights really had, and **Tune** lets
you change any hour. Before and after the night, lights ease between the two levels.

## Options

| Option | What |
|---|---|
| `dry_run` | `true` = log only, `false` = drive the lights |
| `tick_seconds` | How often rooms are re-evaluated |

## When you change a light yourself

You win. The light goes to exactly what you set, at any hour, and drifts back slowly while you stay in the room. If you
switch it off, it stays off until the room empties.

## Groups of lights

If a room has a Home Assistant group as well as the lights in it, Lantern sets the lights and leaves the group alone, so
no bulb is told two things at once. **Setup › Lights** shows which, and can take them out for you.

## One controller per light

Take the lights Lantern controls out of Magic Areas, Adaptive Lighting and any automations. If something else keeps
writing to them, *Home* says so. An automation that should switch a whole room can use the room's dropdown instead (see
*Turning a room on or off*).

## Pages

| Page | Answers |
|---|---|
| Home | What is each room doing, why, and what's next? |
| Charts | What happened, next to what was planned? |
| States | What does this room do again and again, and what do its lights do then? |
| Tune | How bright, when? |
| Setup | Which sensors and lights belong to the room, and what history is there? |
