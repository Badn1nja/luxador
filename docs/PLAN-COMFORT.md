# Plan: a clearer layout, temperature and air

Not built yet. This is what it will be, in the order it should be built, so each step is finished and useful by itself.

**In one line:** next to how light a room is, Lantern also shows how warm it is and whether the air is good, in plain words, on
pages that each answer one question.

What doesn't change:

* Lantern controls lights, and nothing else. No heating, fans or windows.
* Words come from data, never made up. A sensor that isn't reporting says so.
* One blue chart style, and one way of laying out a page.
* It never guesses silently: what Lantern works out can be seen, and put right.

## Step 1. The layout

### What's unclear now

* Brightness over the day is in four places: *Light level*, *Year*, a room's *Day* and its *Charts*.
* *Settings* means two different things: the whole app under General, and one room's name and helpers.
* What a room is made of is split over *Sensors*, *Lights* and *Settings*.
* A room has seven pages, and there's no place for temperature or air on any of them.

### What it becomes

**General**, about every room:

| Page | The question it answers | Holds |
|---|---|---|
| **Overview** | How is the house right now? | A line per room: who's in, light, temperature, air, and its switch. Under it, *Needs a look*: sensors that stopped, lights something else is driving, questions for you. Then what changed |
| **Lighting** | How should light behave everywhere? | Today's *Light level* and *Year*, in one page: how bright for how dark, the night, colour, the seasons |
| **Comfort** | Which room is warm, cold or stuffy? | Every room side by side, with outside if there's a sensor for it. What counts as cold and warm |
| **Settings** | How does the app itself work? | Dry run, what's kept, a copy of the settings |

**A room**, six pages in place of seven:

| Page | The question it answers | Holds |
|---|---|---|
| **Now** | What's going on, and why? | As today, with temperature and air next to the light |
| **Lights** | What does each light do? | As today, with the shape of the day from *Day* |
| **Comfort** | Is it warm enough, and is the air good? | Now, the last 24 hours, and what's usual at this hour |
| **States** | What does it do again and again? | As today |
| **History** | What happened? | *Charts* and the typical day from *Day*. Light, temperature and air under each other, on the same hours |
| **Setup** | What is this room made of? | Everything you choose once: its name, sensors, spots, lights, helpers for Home Assistant, removing it |

Rules that keep it clear:

* A page answers one question, and its first card is the answer.
* What you look at and what you set up are never on the same page. *Setup* is the only page with sensors to pick.
* A page or card with nothing to show isn't there: no Comfort page for a room without those sensors.
* Old addresses keep working and lead to the page where it went.

**Done when** nothing that can be done now has disappeared (checked against a list of every control there is today), every page
fits a phone, and no setting is in two places.

## Step 2. Temperature

**Sensors.** One temperature sensor per room, as with light, and one for humidity if there is one. *Setup* suggests them from the
room's area. Where there are several, you pick, and it shows what each one reads now.

* **A correction** in degrees. Many sensors sit on a board that warms them, and read a few degrees high. If two sensors in a room
  are more than 3° apart, Setup says so.
* `unknown`, `unavailable`, and values no room can have (below −30°, above 60°) are "not reporting".

**Words.** Cold · Cool · Comfortable · Warm · Hot. The four points between them are set for the house and can differ per room: a
bedroom isn't a bathroom. To start with: 16, 19, 24 and 27 °C. °F if that's what Home Assistant uses.

* The word goes by the average of the last 10 minutes, and changes back only after half a degree, so it doesn't flicker.
* **Which way it's going**: rising or falling, if it moved more than half a degree in the last hour.
* **What's usual**: the middle value for this hour over the last weeks, once there are 7 days. "17.5°, about 2° cooler than usual."
* Humidity shows as Dry, Fine or Damp (below 30 %, above 65 %), and never changes the temperature's word.

**History.** On the 5-minute grid and in the hourly sums, like light. For past years, the hourly statistics Home Assistant already
keeps can be imported, so the year chart isn't empty on the first day.

**Done when** a made-up week in the pretend house gives the right words, a sensor that stops says so within its usual time
between reports, and light behaves exactly as before.

## Step 3. Air

**One score with five words**, the same five the ENS160 sensor uses (after the German environment agency's scale):

| | Word | What to do |
|---|---|---|
| 1 | Excellent | nothing |
| 2 | Good | nothing |
| 3 | Moderate | air the room when it suits |
| 4 | Poor | open a window |
| 5 | Unhealthy | open a window now, and find out what's causing it |

You see the word, and one plain reason when it's 3 or worse: *stuffy*, *fumes* or *dust*. The measurements behind it stay hidden
unless you turn on **Show the measurements** in the room's Setup.

### How it's worked out

1. **If a sensor gives an index itself, that's the score.** An ENS160 does: a number from 1 to 5. Boards that give a word instead
   ("Good") are read too. Some indexes run to 500: Lantern tells which it is from the values it has seen, and you can change it.
2. **Otherwise each measurement gets its own level, and the worst one is the score.** An average would hide a bad one behind two
   good ones. The European index for outdoor air works the same way.
3. **What comes from one gas sensor counts once.** On an ENS160 the index, TVOC and eCO₂ are all worked out from the same signal.
   A real CO₂ sensor is preferred over an estimated one (eCO₂).
4. **Steady.** It goes by the last 10 minutes. It gets worse at once if that says so, and better only after 10 minutes of better air.
5. **Honest.** For the first 3 minutes after power-up, and the first hour of a new ENS160, it says "warming up". With nothing
   usable it says "not known", never "Good".

| Measurement | 1 | 2 | 3 | 4 | 5 | Shown as | From |
|---|---|---|---|---|---|---|---|
| CO₂ or eCO₂, ppm | up to 600 | 800 | 1000 | 1500 | above | stuffy | ENS160 datasheet, table 5 |
| TVOC | | | | | | fumes | to be taken from the German agency's scale |
| PM2.5 and PM10 | | | | | | dust | to be taken from the European index |

Sources: the five words and what they mean are table 6 of the
[ENS160 datasheet](https://cdn.sparkfun.com/assets/3/c/7/5/5/SC-001224-DS-7-ENS160-Datasheet.pdf), its warm-up times table 9. That the
worst measurement decides is how the [European Air Quality Index](https://airindex.eea.europa.eu/AQI) works.

The two empty rows are left open on purpose. Their sources couldn't be read while this was written, and they'll be filled in from
those when it's built, not from memory. Until a measurement has a source for its levels it doesn't count.

**What it isn't.** A rough idea of the air, not a safety device. Carbon monoxide and smoke are never part of it: those need a real
alarm.

**Done when** the score follows a made-up evening of cooking and airing in the pretend house, one bad measurement is never hidden
by good ones, and a sensor stuck on one value for a day is pointed out under *Needs a look*.

## Step 4. What it can do for you

All optional, and off until you turn it on:

* **For Home Assistant**: a helper per room with the air's word, for your own automations (a fan, a message to open a window).
* **As something that starts a state**: "The air is poor" or "It's cold", next to "The TV is on". So a light can turn a colour when
  it's time to open a window, if you want that.
* **In the forecast**: whether a room usually gets stuffy around this time.

Temperature and air don't decide by themselves which state a room is in. They follow from what people do more than they say what
that is, and would split one evening into a warm one and a cool one.

## In which order

| Version | Step | Why then |
|---|---|---|
| 0.34 | The layout | First, so temperature and air get their place once, and don't have to move |
| 0.35 | Temperature and humidity | The simplest sensor, and it sets up what air needs too: words, corrections, charts |
| 0.36 | Air | The score on top of that |
| 0.37 | What it can do for you | Once the words have proved right |

## For whoever builds it

* `readings.py` stays the one place where sensors become facts. New: `comfort.py` for the words and the score, without any Home
  Assistant in it, so it can be tested by itself.
* A room gets `temperature_sensor`, `temperature_offset`, `humidity_sensor`, `air_sensors` (entity → what it measures) and
  `show_measurements`. The house gets the four temperature points. All of it in the versioned model, with defaults and ranges in
  STANDARD §2.
* Which sensor is what comes from its `device_class`: `temperature`, `humidity`, `aqi`, `carbon_dioxide`, `pm25`, `pm10`,
  `volatile_organic_compounds` and `volatile_organic_compounds_parts`. Boards often have no class on their index, so its name
  and values are looked at too. `carbon_monoxide` is never offered.
* The grid (`slots`) gets `temp`, `humidity` and `air`. The hourly sums get the average and the worst of the hour: an average hour
  hides a bad ten minutes.
* None of it is looked at when working out a light's level, and a test holds it to that.
