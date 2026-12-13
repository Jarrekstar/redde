"""The gate (fork, from Mr. Frog's funnel): one judgement over every card Redde or an agent brings
up unasked, and one daily push budget from the Agents Bring Up dial (`proactive.py`).

What it never touches (Zoltán, 2026-12-13: no foot guns): anything asked for or dated. A card
marked "now", and Follow-Through's dated kinds (`proactive.SOON`), pass as Redde sends them and
don't count. Replies, reminders, briefings, Heads-Ups, watches, mail rules, approvals, questions
and calls never come here at all.

What it does to the rest (idea sets: agents' `suggest_to_user`, Morning Ideas, Routine
Suggestions, Follow-Through's undated kinds, usual buys, Days Out, appointments, Jellyfin): a card
rings or shows a banner only while today's budget lasts and it isn't a repeat of one that went
out loud lately. Otherwise it goes quiet (`z` "drawer"): still in Redde's deck, never lost.

Fails open: an error or a slow store and the card goes out as Redde would send it
(`screen_safely`). `/redde-push gate off` turns it off without a restart. Every decision is a
receipt (`trace.py`).

Settings in the main home's `redde-push/gate.json`: {"enabled": bool, "budget": {"less": 2, ...},
"repeat_hours": 72}.
"""
from __future__ import annotations

import copy
import json
import logging
import re
import threading
import time
from pathlib import Path

from . import proactive, trace

log = logging.getLogger("redde_push")

FILE = "gate.json"
#: Loud unasked cards a day, by the dial (Zoltán, 2026-12-13). "off" is Redde's own: none.
BUDGET = {"off": 0, "less": 2, "normal": 5, "more": 8}
#: A card whose heading went out loud this lately goes quiet.
REPEAT_HOURS = 72
#: How long the gate may take before the card goes out ungated.
TIMEOUT = 0.2


def settings(home: Path) -> dict:
    try:
        kept = json.loads((Path(home) / "redde-push" / FILE).read_text())
        return kept if isinstance(kept, dict) else {}
    except Exception:
        return {}


def _keep(home: Path, kept: dict) -> None:
    path = Path(home) / "redde-push" / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(kept))
    tmp.replace(path)


def enabled(home: Path) -> bool:
    return settings(home).get("enabled", True) is not False


def set_enabled(home: Path, on: bool) -> None:
    _keep(home, {**settings(home), "enabled": bool(on)})


def budget(home: Path, dial: str | None = None) -> int:
    """Loud unasked cards a day at this dial (the main home's own when not given)."""
    dial = dial or proactive.level(home)
    said = (settings(home).get("budget") or {}).get(dial)
    if isinstance(said, int) and not isinstance(said, bool) and said >= 0:
        return said
    return BUDGET.get(dial, BUDGET["normal"])


def _day_start(now: float) -> float:
    local = time.localtime(now)
    return time.mktime((local.tm_year, local.tm_mon, local.tm_mday, 0, 0, 0, 0, 0, -1))


def used(home: Path, now: float) -> int:
    """Loud gated cards today (local day of this host)."""
    return sum(1 for r in trace.read(home, _day_start(now)) if r.get("route") == "loud" and r.get("gated"))


def _key(title: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", str(title or "").lower()))


def repeated(home: Path, titles: list[str], now: float) -> bool:
    """Whether any of these headings went out loud within `repeat_hours`."""
    hours = settings(home).get("repeat_hours", REPEAT_HOURS)
    hours = hours if isinstance(hours, (int, float)) and not isinstance(hours, bool) else REPEAT_HOURS
    keys = {_key(t) for t in titles if _key(t)}
    if not keys:
        return False
    for receipt in trace.read(home, now - hours * 3600):
        if receipt.get("route") == "loud" and keys & {_key(t) for t in receipt.get("titles") or []}:
            return True
    return False


def titles_of(made: dict) -> list[str]:
    return [str(card.get("t") or "") for card in made.get("y") or [] if isinstance(card, dict)]


def screen(home: Path, made: dict, kinds: list[str] | None = None, source: str = "", now: float | None = None) -> dict:
    """Decides how loud an unasked card set goes; marks `made` quiet (`z` "drawer") when it
    shouldn't ring. The receipt."""
    now = time.time() if now is None else now
    kinds = [k for k in kinds or [] if k]
    base = {"titles": titles_of(made), "profile": made.get("p", ""), "source": source}
    if kinds:
        base["kinds"] = kinds
    if not enabled(home):
        return trace.write(home, {**base, "route": "pass", "code": "gate_off", "gated": False})
    if made.get("l") == "now":
        return trace.write(home, {**base, "route": "pass", "code": "now", "gated": False})
    if any(k in proactive.SOON for k in kinds):
        return trace.write(home, {**base, "route": "pass", "code": "asked", "gated": False})
    allowed, spent = budget(home), used(home, now)
    counts = {"budget": allowed, "used": spent, "gated": True}
    if made.get("z") == "drawer":   # (Redde's own: this agent's last sets left alone)
        return trace.write(home, {**base, **counts, "route": "quiet", "code": "ignored"})
    if repeated(home, base["titles"], now):
        made["z"] = "drawer"
        return trace.write(home, {**base, **counts, "route": "quiet", "code": "duplicate"})
    if spent >= allowed:
        made["z"] = "drawer"
        return trace.write(home, {**base, **counts, "route": "quiet", "code": "over_budget"})
    return trace.write(home, {**base, **counts, "used": spent + 1, "route": "loud", "code": "loud"})


def screen_safely(home: Path, made: dict, kinds: list[str] | None = None, source: str = "", now: float | None = None) -> None:
    """`screen`, failing open: on an error, or past `TIMEOUT`, `made` is left as Redde made it.
    Only the quiet mark (`z`) is ever taken from the gate's copy."""
    done: dict = {}
    trial = copy.deepcopy(made)

    def run() -> None:
        try:
            done["receipt"] = screen(home, trial, kinds, source, now)
        except Exception as error:   # fail open
            done["error"] = error

    worker = threading.Thread(target=run, name="redde-push-gate", daemon=True)
    worker.start()
    worker.join(TIMEOUT)
    if "receipt" in done:
        if trial.get("z") and not made.get("z"):
            made["z"] = trial["z"]
        return
    log.warning("redde-push: gate %s; card sent ungated", "failed: %s" % done.get("error") if "error" in done else "too slow")
    try:
        trace.write(home, {"titles": titles_of(made), "profile": made.get("p", ""), "source": source,
                           "route": "pass", "code": "fail_open", "gated": False})
    except Exception:
        pass


def slash(home: Path, words: list[str]) -> str:
    """`gate`: on or off, today's budget and use; `gate on|off`."""
    if words[:1] in (["on"], ["off"]):
        set_enabled(home, words[0] == "on")
    state = "on" if enabled(home) else "off"
    return f"redde-push gate {state} budget {used(home, time.time())}/{budget(home)} ({proactive.level(home)})"
