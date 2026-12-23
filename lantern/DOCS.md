# 🏮 Lantern

Lights that follow presence and darkness, learned from your house. Open it from the **Lantern** sidebar panel.

## First start

- Starts in **dry run**: it computes and logs what it would do, but never touches your bulbs. Leave it on
  for the first week while Lantern records data. When you're happy, turn it off in **General › Settings** and pick the rooms
  to start with.
- Add rooms on **General › Overview**, from a Home Assistant area or by hand. Each room gets its own pages, with its lights,
  its sensors, and spots in the room such as a sofa or desk. The setup is stored in Lantern's
  own database; there are no config files to edit. (An install from before v0.10 has its old room files imported
  once, then they are ignored.)
- Each room needs **one light sensor**. Lantern works out the rest from it: how much is daylight and how much is your
  lamps, whether the room is dark, dim, bright or sunny, the highest and lowest in 24 hours, and when you'll next need
  light. If you already have a "24h max" sensor you can pick that too. With no sensor, or while it isn't reporting,
  Lantern goes by the height of the sun and says so.
- If a sensor sits somewhere dim, give the room its own "dark" and "bright enough" points on its **Sensors** page.
- Home Assistant access is automatic (Supervisor token); no URL or token needed.

## Turning a room on or off

Every room has a switch, on **General › Overview** and on its own **Now** page:

| Choice | What it does | Until |
|---|---|---|
| Automatic | follows who's in and how dark it is | |
| On | every light, as bright as this time of day allows, even if no sensor sees you | the room empties, or six hours |
| Off | every light, even with someone in | the room empties; for an empty room, until you change it |
| Leave alone | Lantern doesn't touch these lights | you change it |

**Keep it on** or **Keep it off** makes it last until you change it. If you change one lamp by hand meanwhile, that lamp
does what you set. With more than one room, **All off** and **All automatic** do them all, except rooms you leave alone.

**Trying Lantern on real lights?** When you turn dry run off, it asks which rooms to start with. Tick one; the others are
set to *Leave alone*. Or start smaller: set a room to *Leave alone*, and one spot in it to *Automatic*.

### Spots

A spot is a part of a room, such as the sofa or a desk. Add one on the room's **Sensors** page and choose its lights on
**Lights**. It then has the same four choices on the room's **Now** page.

- A spot goes with its room until you switch the spot itself. So you can turn everything off but the desk, or have the desk
  follow its sensor while the rest of the room is off.
- Switching the whole room switches its spots too, except spots you leave alone.
- "Until the room empties" means the whole room, also for a spot.

**From Home Assistant:** *Add it* on the room's **Settings** page makes a dropdown such as `input_select.lantern_living_room` with the same
four choices. Each spot can have one too. In an automation, use the action *Select: Select option* on it.

## Setting a light

On a room's **Lights** page, every light has a slider for brightness, and one for warm to cool if it can do that. **Every
light** sets them all at once. A light goes to exactly what you choose, at any hour, and stays there until the room empties
(if no sensor ever saw anyone: for six hours). **Back to automatic** lets go of it sooner.

This needs dry run to be off, since in dry run nothing reaches your lights.

## When you change a light yourself

At the wall, with a remote or in Home Assistant, you win too. What you chose is kept, and Lantern minds the rest:

- **Dim a lamp** and it stays exactly there, while its colour still follows the day.
- **Pick a colour** and that stays, while its brightness follows the day.
- **Switch it off** and it stays off.
- **Just switch it on** and it stays on, also in daylight, at the right level for the time of day.

That lasts until the room empties. On the room's **Lights** page you can have it last a set time instead, or wear off slowly.
There you can also have a light you just switch on stay as it came on, and have Lantern keep what automations do, for remotes that
work through one. A light switched on in an empty room stays on until someone has been in and left.

## What each light does by itself

Under **What it does by itself** on the Lights page:

| Setting | What |
|---|---|
| Follows | brightness and colour, only one of them, one fixed level, or just on and off |
| Comes on | whenever it's dark; only when you walk into the dark; only when you stay a while; only in a state that uses it; or only when you switch it on. It always goes off by itself |
| While the room is asleep | stays off, very dim, or very dim and off the rest of the day (a night light) |
| Set it once, then leave it | it gets its level when it comes on, and keeps that until it goes off |
| Brightness first, then colour | for bulbs that ignore one of the two when they come together |

## Who's in

On a room's **Sensors** page, anything that says someone is there can be a sensor: presence, a switch, a person, a tracker, or a
sensor that names the room you're in. For people who sit still there's more:

- **Only keeps it in use**: a sensor that can't say someone came in, only that they're still there.
- **Doors**: someone seen with every door shut is still in, however quiet they are, until one opens.
- **A long stay**: after ten minutes, say, wait longer before the room counts as empty.

**When the room is asleep** takes a switch, schedule or sensor. While it's on, only the lights you chose for it come on, very dim.
Going to sleep or waking up undoes what was set by hand.

**For your automations**, the room's **Settings** page can add a helper that shows whether the room is in use.

## States

A state is something a room does again and again, such as "Weekday evening, TV and sofa". Lantern finds them in the
room's own history, once something has happened on at least three days. None are made up. On **States** you can see when
each one happens and what each light does then, as a share of what the curve would give.

**TV and music** make different states: an evening with music isn't the same as one with a film. Lantern sorts your players itself, and
you can put it right on the room's **Sensors** page. It only listens to them, and never controls them. "The TV is on" and "Music is
playing" can also start a state.

A state only sets the lights if you turn on **Let it set the lights**. Once one has proved itself, the room's Now page asks if you want
that: it has to have been right at least four times out of five, on at least six days, each judged by the other days. You can also rename it, change any light, say it's
the same as another, or hide it. If Adaptive Lighting is installed, Lantern only learns which lights you use from old
history, because it can't tell who chose the brightness.

**Today** at the top of States shows what the room did so far and what's likely for the rest of the day; Now shows what's
next. It also says how often that was right on days it hadn't seen, next to simply expecting your usual weekday or weekend
day. It's only a forecast: it never changes a light. It needs three days of history, and gets a score after about six.

## The shape of the day

The curve decides whether a room needs light. The shape of the day decides how bright it goes at each hour. It starts
flat. Once a room has three days of history after dark, its **Now** page offers the shape its lights really had, and
**Day** lets you change any hour. Before and after the night, lights ease between the two levels.

## Options

| Option | What |
|---|---|
| `dry_run` | On = log only, off = set the lights. The same switch as in General › Settings; the last change counts |
| `tick_seconds` | How often rooms are re-evaluated |

## Groups of lights

If a room has a Home Assistant group as well as the lights in it, Lantern sets the lights and leaves the group alone, so
no bulb is told two things at once. The room's **Lights** page shows which, and can take them out for you.

## One controller per light

Take the lights Lantern controls out of Magic Areas, Adaptive Lighting and any automations. If something else keeps
writing to them, *Overview* says so. An automation that should switch a whole room can use the room's dropdown instead (see
*Turning a room on or off*).

## Pages

**General** is about every room:

| Page | Answers |
|---|---|
| Overview | What is each room doing? Turn rooms on and off, and add one |
| Light level | How bright, for how dark, and at night? |
| Year | What do the seasons change? |
| Settings | Is dry run on? What's kept? A copy of your settings |

**Each room** has:

| Page | Answers |
|---|---|
| Now | What is it doing, why, and what's next? |
| Lights | Where is each light? Set it, choose what it does by itself, and see why it's at its level |
| Sensors | Who's in, how bright is it, what's playing, and which spots are there? |
| Day | How bright does this room go, hour by hour? |
| States | What does it do again and again, and what do its lights do then? |
| Charts | What happened, next to what was planned? |
| Settings | Its name, its history, its switch in Home Assistant, and removing it |
