"""The mind (fork, from Mr. Frog's background mind): Redde's own idea runs (Morning Ideas, Routine
Suggestions) are its mind already, a model with every tool looking at the day. Frog's was better
grounded, so these runs are told what Frog's knew and held to its rules: no second job, no second
pass over the mail, one better prompt.

What a run is told (`run_note`, `pre_llm_call`, cron only):
- the month and season where they are (from their location: no temperate seasons in the tropics);
- the people who matter, their dates within six weeks with ages, key people gone quiet (`people.py`);
- the home and car as sensed now (`home.py`, `car.py`): who's home, the weather coming, the car's
  charge; sources that stopped answering;
- their usual towns (`places.towns`) and the errands waiting at a place (`places.errands`);
- Frog's rules: an idea needs two independent things it checked, named in its why; silence over
  common advice, stale topics and routine reminders; no guessed personal facts; a local event or
  offer looked up first, never a made-up link.

The ideas it writes go through the gate and its judge (`gate.py`, `judge.py`) like any agent's.
Heads-Ups and the Week Ahead get the people's dates only (`people.context`).
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger("redde_push")

#: Redde's idea runs, by how their prompts start (MorningIdeasView.swift).
IDEA_RUNS = re.compile(r"^\s*(Morning ideas\.|Routine suggestions\.)", re.I)
#: The other runs that plan ahead: told the people's dates only.
PLANNING = re.compile(r"^\s*(Heads-ups, \d+ minutes before\.|Week ahead for the user\.)", re.I)

RULES = (
    "Hold each idea to these rules (Mr. Frog's): offer it only when two independent things you checked point to it "
    "(a calendar event and a mail, a birthday and a free evening, the forecast and a plan), and name both in its why. "
    "Prefer NOTHING NEW to common advice, a stale topic or a routine reminder. Don't guess personal facts; an age "
    "only from a date given here. For a local event, offer or place, look it up first and give its link; never "
    "make one up. Never suggest what's already in hand.")

SENSED = ("ha:house.occupied", "ha:weather.precip_next_3h_mm", "ha:weather.today_min",
          "tesla:car1.battery_level", "tesla:car1.plugged_in", "tesla:car1.est_battery_range_km")


def _text(message) -> str:
    if isinstance(message, str):
        return message
    if isinstance(message, list):
        return " ".join(str(p.get("text") or "") for p in message if isinstance(p, dict))
    return ""


def season(lat, today) -> str:
    """The month, and the season when the latitude says one (none in the tropics or unknown)."""
    month = f"It is {today.strftime('%B %Y')}"
    if not isinstance(lat, (int, float)) or isinstance(lat, bool) or -23.44 < lat < 23.44 or not -90 <= lat <= 90:
        return month + "."
    quarter = today.month % 12 // 3
    if lat < 0:
        quarter = (quarter + 2) % 4
    return f"{month}, {('winter', 'spring', 'summer', 'autumn')[quarter]} where they are."


def _sensed(home: Path, now: float) -> list[str]:
    from . import home as sensed
    state = sensed.load(home)
    facts = state.get("facts") or {}
    lines = []
    for subject in SENSED:
        fact = facts.get(subject)
        if fact and now - float(fact.get("at") or 0) < 6 * 3600:
            lines.append(f"{subject} = {fact.get('value')}")
    for row in sensed.stale(state, now)[:3]:
        lines.append(f"{row.get('id')} has stopped answering")
    return lines


def context(home: Path, now: float | None = None) -> list[str]:
    from . import people, places
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now).date()
    lines = []
    try:
        me = places.where(home, now)
        lines.append(season(me.get("lat") if me.get("known") else None, today))
    except Exception:
        lines.append(season(None, today))
    for label, read in (("People", lambda: people.context(home, now)),
                        ("Home and car now", lambda: _sensed(home, now)),
                        ("Their usual towns", lambda: [t["value"] for t in places.towns(home, now)]),
                        ("Errands waiting at a place", lambda: [f"{e['place'].get('n') or e['key']}: "
                                                                + ", ".join(i["text"] for i in e["items"][:4])
                                                                for e in places.errands(home)[:5]])):
        try:
            found = [str(x) for x in read() if x]
        except Exception:
            log.debug("redde-push: mind context %s failed", label, exc_info=True)
            found = []
        if found:
            lines.append(f"{label}: " + "; ".join(found))
    return lines


def run_note(home: Path, message, platform: str = "", now: float | None = None) -> str | None:
    if platform != "cron":
        return None
    text = _text(message)
    if IDEA_RUNS.match(text):
        lines = context(home, now)
        return ("[Redde: what else is known now, as data: " + " | ".join(lines) + ". " + RULES + "]") if lines else \
            f"[Redde: {RULES}]"
    if PLANNING.match(text):
        from . import people
        dates = people.context(home, now)
        if dates:
            return ("[Redde: the people who matter, as data (mention one only when an event bears on them): "
                    + "; ".join(dates) + ".]")
    return None
