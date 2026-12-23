"""Whole days of ordinary life in the pretend house, looked at every two minutes: clouds, people coming and going,
someone dimming a lamp, power cuts, and Home Assistant dropping out."""

import math
import random
import time
from datetime import datetime, timezone

import pytest
from fake_house import BULBS, CEILING, DESK, GROUPS, LAMP, SOFA, STRIP, TV, Clock, FakeHouse
from test_fake_house import start  # noqa: F401  (fixture)

STEP = 2  # minutes


def live(home, seed: int, hours: float) -> dict:
    """Live there, and return everything that wasn't right."""
    house, rnd, wrong = home.house, random.Random(seed), []
    say = lambda what: wrong.append(f"{house.clock.utc():%a %H:%M} {what}")  # noqa: E731
    empty_for = in_for = dark_for = bright_for = 0
    cloud, here, tv, cut, touched, flips = 0.8, False, False, None, {}, {e: [] for e in BULBS}
    was, unheard, by_hand = home.lit(), 0, set()
    for _ in range(int(hours * 60 / STEP)):
        now = house.clock.utc()
        hour = now.hour + now.minute / 60
        # the sky, and the household
        cloud = min(1.0, max(0.05, cloud + rnd.uniform(-0.12, 0.12)))
        day = round(900 * cloud * max(0.0, math.sin(math.pi * (hour - 7.5) / 9)), 1) if 7.5 < hour < 16.5 else 0.0
        if abs(day - house.daylight) > 1:
            house.day(day)
        up = 7 <= hour < 23.5
        if rnd.random() < (0.03 if here else 0.04 if up else 0.0) or (here and not up):
            here = not here
            house.set(SOFA if hour >= 17 else DESK, "on" if here else "off")
            if not here:
                house.set(SOFA, "off")
                house.set(DESK, "off")
        if (want := here and hour >= 19) != tv:
            house.set(TV, "playing" if want else "off")
            tv = want
        if here and in_for >= 10 and rnd.random() < 0.02:
            lamp = rnd.choice([LAMP, STRIP, CEILING])
            if house.level(lamp) > 0 and lamp != cut:
                to = rnd.choice([0, 20, 40, 60, 100])
                touched[lamp] = (to, abs(house.level(lamp) - to), 0, day)
                by_hand.add(lamp)  # turned up in daylight, it takes a while to go out
                house.dim(lamp, to)
        if cut is None and rnd.random() < 0.004:
            house.power(cut := rnd.choice([LAMP, STRIP]), False)
            touched.pop(cut, None)
        elif cut and rnd.random() < 0.1:
            house.power(cut, True)
            cut = None
        if rnd.random() < 0.01:
            house.refuse = 2
        unheard = 6 if house.refuse else max(0, unheard - STEP)  # a command that failed is on its way again
        if rnd.random() < 0.01:  # out of touch for a few minutes
            n, before = len(house.asked), home.lit()
            house.hang_up(stay_away=True)
            until = time.monotonic() + 5
            while home.rt.bridge.connected and time.monotonic() < until:
                time.sleep(0.002)
            home.pass_time(listen=False, steps=3, minutes=1)
            if len(house.asked) != n or home.lit() != before:
                say("Lantern did something while it was out of touch")
            house.away = False

        home.pass_time(minutes=STEP)
        lit = home.lit()
        in_for, empty_for = (in_for + STEP, 0) if here else (0, empty_for + STEP)
        dark_for = dark_for + STEP if day < 5 else 0
        bright_for = bright_for + STEP if day > 320 else 0

        if empty_for >= 10 and any(lit.values()) and not unheard:
            say(f"nobody has been in for {empty_for} min and it's still on: {lit}")
        if in_for >= 6 and not unheard and dark_for >= 30 and not any(lit.values()):
            say("someone's in, in the dark")
        if in_for and not unheard and bright_for >= 40 and any(v for e, v in lit.items() if e not in by_hand):
            say(f"on in broad daylight ({day} lx): {lit}")
        for lamp, (to, moved, ago, sky) in list(touched.items()):
            if not here or ago >= 12 or abs(day - sky) > 5:
                del touched[lamp]
            else:
                touched[lamp] = (to, moved, ago + STEP, sky)
                easing = 0.6 * ago if 21 <= hour < 23.1 else 0  # everything goes down towards the night
                if abs(lit[lamp] - to) > 5 + 0.3 * moved + easing and not unheard:
                    say(f"{lamp} was set to {to}% by hand and is at {lit[lamp]}% {ago + STEP} min later")
        for e in BULBS:
            if bool(lit[e]) != bool(was[e]) and in_for > STEP and e != cut and e not in touched:
                flips[e] = [t for t in flips[e] if (now - t).total_seconds() < 1800] + [now]
                if len(flips[e]) > 2:
                    say(f"{e} keeps going on and off")
        if not here:
            by_hand.clear()
        was = lit
    if home.asked(*GROUPS):
        say("a group was set, on top of its bulbs")
    span = {e: len(home.asked(e)) / hours for e in BULBS}
    return {"wrong": wrong, "commands_an_hour": span}


@pytest.mark.parametrize("seed", [1, 2])
def test_a_day_in_the_life(start, seed):
    home = start(FakeHouse(Clock(datetime(2026, 11, 17, 6 if seed == 1 else 14, 0, tzinfo=timezone.utc))))
    got = live(home, seed, hours=12)
    assert got["wrong"] == []
    assert max(got["commands_an_hour"].values()) < 20


def switching(home, seed: int, hours: float) -> list[str]:
    """A dark day of switching the whole room by hand, from the page and from Home Assistant, whatever else goes wrong."""
    house, rnd, wrong = home.house, random.Random(seed), []
    assert home.web.post("/api/house/rooms/studio/control", json={"on": True}).status_code == 200
    dropdown, names = home.rt.controls.made["studio"]["entity"], home.rt.controls.NAMES
    here, empty_for, in_for, trouble, cut = False, 60, 0, 0, None
    mode, until, seen, since, asked = "auto", None, False, 0, 0
    for _ in range(int(hours * 60 / STEP)):
        if rnd.random() < 0.06:
            here = not here
            house.set(SOFA, "on" if here else "off")
        if rnd.random() < 0.05:
            new = rnd.choice([m for m in names if m != mode])
            occupied = here or empty_for < 4  # it takes three minutes to be sure nobody's there
            if rnd.random() < 0.5:
                house.pick(dropdown, names[new])
                home.pass_time(seconds=0)  # it reacts to that at once, not at the next look
                until = "empty" if new == "on" or occupied else "changed"
            else:
                until = "changed" if rnd.random() < 0.3 else "empty"
                home.web.post("/api/rooms/studio/switch", json={"mode": new, "until": until})
                home.heard()
                if new == "off" and until == "empty" and not occupied:
                    new = "auto"  # it's empty, so it's off by itself
            mode, seen, since = new, occupied, 0
        if cut is None and rnd.random() < 0.01:
            house.power(cut := rnd.choice([LAMP, STRIP]), False)
        elif cut and rnd.random() < 0.2:
            house.power(cut, True)
            cut = None
        if rnd.random() < 0.01:
            house.refuse = 2
        trouble = 6 if house.refuse else max(0, trouble - STEP)
        if rnd.random() < 0.02:
            house.hang_up()
        home.pass_time(minutes=STEP)
        in_for, empty_for = (in_for + STEP, 0) if here else (0, empty_for + STEP)
        since += STEP
        seen = seen or here
        if mode in ("on", "off") and until == "empty" and ((seen and empty_for >= 4) or (mode == "on" and since > 364)):
            mode = "auto"
        n, asked = asked, len([a for a in house.asked if a["service"].startswith("light.")])
        settled = since >= 6 and not trouble and not (0 < empty_for < 10) and in_for != STEP and not 354 < since < 366
        lit = {e: v for e, v in home.lit().items() if e != cut}
        want = {"on": True, "off": False, "auto": here}.get(mode)
        if settled and want is not None and any(bool(v) != want for v in lit.values()):
            wrong.append(f"{house.clock.utc():%H:%M} {mode} for {since} min, here={here}: {lit}")
        if settled and mode == "alone" and asked != n:
            wrong.append(f"{house.clock.utc():%H:%M} it was to be left alone")
        if settled and house.states[dropdown]["state"] != names[mode]:
            wrong.append(f"{house.clock.utc():%H:%M} the dropdown says {house.states[dropdown]['state']}, it's {mode}")
    return wrong


@pytest.mark.parametrize("seed", [1, 2])
def test_a_day_of_switching(start, seed):
    home = start(FakeHouse(Clock(datetime(2026, 11, 17, 8, 0, tzinfo=timezone.utc))))
    assert switching(home, seed, hours=12) == []
