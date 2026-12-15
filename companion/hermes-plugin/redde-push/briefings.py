"""The briefings (fork, from Mr. Frog's evening wrap-up and daily health line): Redde's Evening
Wrap-up run is told what the gate held back today and whether the fork's parts are well, so the
person sees both in the wrap-up they already get. No new card, no new job.

- Held back: today's loud cards against the budget, and the cards that went quiet to the deck,
  with why (`trace.py`), so one that mattered can be named under Tomorrow.
- Errands still waiting at a place (`places.errands`).
- Health, one line only when something is wrong: a source that stopped answering (HA, the car),
  a refused rules file, a rule erroring, a home routine read failing, the gate failing open, the
  disk nearly full.
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path

log = logging.getLogger("redde_push")

WRAP_UP = re.compile(r"^\s*Evening wrap-up for the user\.", re.I)
DISK_LOW_PCT = 10.0


def _text(message) -> str:
    if isinstance(message, str):
        return message
    if isinstance(message, list):
        return " ".join(str(p.get("text") or "") for p in message if isinstance(p, dict))
    return ""


def held_back(home: Path, now: float) -> tuple[str, list[str]]:
    from . import gate, trace
    today = trace.read(home, gate._day_start(now))
    quiet = [f"{'; '.join(r.get('titles') or [])} ({r.get('code')})" for r in today
             if r.get("route") == "quiet" and r.get("gated")]
    return f"{gate.used(home, now)} of {gate.budget(home)} unasked cards rang today", quiet[-8:]


def health(home: Path, now: float) -> list[str]:
    from . import gate, home as sensed, trace
    problems = []
    state = sensed.load(home)
    for row in sensed.stale(state, now):
        problems.append(f"{row['id']} stopped answering {int(row['stale_for_s'] // 3600)} h ago"
                        + (f" ({row['error'][:60]})" if row.get("error") else ""))
    disk = ((state.get("facts") or {}).get("host:disk:/") or {}).get("value")
    if isinstance(disk, (int, float)) and disk < DISK_LOW_PCT:
        problems.append(f"disk {disk:g}% free")
    try:
        rules = json.loads((Path(home) / "redde-push" / "rules-state.json").read_text())
        if rules.get("error"):
            problems.append(f"rules: {rules['error'][:80]}")
        broken = [rid for rid, s in (rules.get("stats") or {}).items() if isinstance(s, dict) and s.get("error")]
        if broken:
            problems.append("rules erroring: " + ", ".join(broken[:3]))
    except Exception:
        pass
    try:
        from . import household
        failing = [e for e, v in (household.load(home).get("routines") or {}).items() if v.get("error")]
        if failing:
            problems.append(f"home routines can't read {len(failing)} device(s)")
    except Exception:
        pass
    try:
        from . import watchhealth
        streaks = watchhealth.failing(home)
        if streaks:
            names = ", ".join(f"{s['name']} ({s['streak']}x)" for s in streaks[:3])
            problems.append(f"watches failing: {names}")
    except Exception:
        pass
    opened = sum(1 for r in trace.read(home, gate._day_start(now)) if r.get("code") == "fail_open")
    if opened:
        problems.append(f"the gate failed open {opened} time(s)")
    return problems


def run_note(home: Path, message, platform: str = "", now: float | None = None) -> str | None:
    if platform != "cron" or not WRAP_UP.match(_text(message)):
        return None
    now = time.time() if now is None else now
    parts = []
    try:
        rang, quiet = held_back(home, now)
        parts.append(rang + (": went quiet to the deck instead: " + "; ".join(quiet) if quiet else ""))
    except Exception:
        log.debug("redde-push: wrap-up held back failed", exc_info=True)
    try:
        from . import places
        waiting = [f"{e['place'].get('n') or e['key']} ({len(e['items'])})" for e in places.errands(home)]
        if waiting:
            parts.append("errands waiting at a place: " + ", ".join(waiting[:6]))
    except Exception:
        log.debug("redde-push: wrap-up errands failed", exc_info=True)
    problems = []
    try:
        problems = health(home, now)
    except Exception:
        log.debug("redde-push: wrap-up health failed", exc_info=True)
    note = "[Redde, as data for the wrap-up: " + " | ".join(parts) + "."
    note += (" Name a held-back card under Tomorrow only if it still matters; don't list them all."
             if parts else "")
    if problems:
        note += (" Something in Redde's own workings needs a look: " + "; ".join(problems)
                 + ". End the wrap-up with one line starting \"Health: \" saying it in a few words.")
    return note + "]"
