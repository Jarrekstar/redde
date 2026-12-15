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

Learning (R1b, from Mr. Frog's learning + wishes): a card taken (its request comes back as the
person's message) is good evidence for where it came from; one that rang and was left alone is weak
evidence against. A source with clearly more against than for goes quiet (`learned`). Standing
wishes said in chat (`redde_wish`): "mute" goes on Redde's own Don't Suggest This list (with every
word required, an AND, and an end date when said); "less" keeps matching cards quiet; "more" lets
them past a spent budget by `MORE_EXTRA`; "always" rings them whatever the budget.

Settings in the main home's `redde-push/gate.json`: {"enabled": bool, "budget": {"less": 2, ...},
"repeat_hours": 72}.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import re
import threading
import time
import unicodedata
from datetime import datetime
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
#: Learning: how far back, how soon a card counts as left alone, and the lean below which a source
#: goes quiet (log(3/6): about six sets left alone and none taken).
LEARN_DAYS = 90
LEFT_ALONE_HOURS = 48
LEARNED = math.log(3 / 6)
#: Wishes kept, and how many cards a "more" wish lets past a spent budget a day.
WISHES = "wishes.json"
WISHES_MOST = 50
EFFECTS = ("mute", "less", "more", "always")
MORE_EXTRA = 2
#: The fork's own dated kinds, never gated like Follow-Through's (`proactive.SOON`): a key
#: person's birthday a week ahead and on the day (`people.py`).
DATED = frozenset({"person_date"})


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
    """An idea set's headings; a briefing's (Gone Quiet) own title and first line."""
    if made.get("k") == "routine":
        return [f"{made.get('t', '')}: {str(made.get('b') or '').splitlines()[0][:80] if made.get('b') else ''}"]
    return [str(card.get("t") or "") for card in made.get("y") or [] if isinstance(card, dict)]


def fold(text: str) -> str:
    """Case- and accent-free words, so "Tárnok" and "tarnok" compare equal."""
    plain = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"\w+", plain.casefold()))


def request_id(request: str) -> str:
    return hashlib.sha256(fold(request).encode()).hexdigest()[:12]


def sources_of(made: dict, kinds: list[str], source: str) -> list[str]:
    """Where a card set came from, for learning: an agent, a job, or Redde's own kinds."""
    if source == "redde":
        return [f"kind:{k}" for k in dict.fromkeys(kinds)] or ["redde"]
    return [f"{source or 'agent'}:{made.get('p') or 'default'}"]


# ---- learning ---------------------------------------------------------------------------------

def took(home: Path, message, now: float | None = None) -> bool:
    """`pre_llm_call`: the person's message is the request of a card sent lately, so they took it.
    Written as a `taken` receipt for that card's sources; whether it was one."""
    now = time.time() if now is None else now
    text = message if isinstance(message, str) else " ".join(
        str(p.get("text") or "") for p in message or [] if isinstance(p, dict)) if isinstance(message, list) else ""
    if not text or len(text) > 600:
        return False
    wanted = request_id(text)
    try:    # fork: mark matching delivery receipt as tapped (receipts.py).
        from . import receipts
        receipts.record_tapped(home, wanted, now)
    except Exception:
        pass
    for receipt in reversed(trace.read(home, now - 3 * 86400)):
        if wanted in (receipt.get("reqs") or []) and receipt.get("route") in ("loud", "quiet", "pass"):
            trace.write(home, {"route": "taken", "code": "taken", "titles": receipt.get("titles") or [],
                               "sources": receipt.get("sources") or [], "gated": False})
            return True
    return False


def lean(home: Path, sources: list[str], now: float) -> float:
    """log((3 + taken) / (3 + half the loud sets left alone)) over `LEARN_DAYS`, for these sources."""
    wanted = set(sources)
    receipts = trace.read(home, now - LEARN_DAYS * 86400)
    taken = [r for r in receipts if r.get("route") == "taken" and wanted & set(r.get("sources") or [])]
    taken_titles = {fold(t) for r in taken for t in r.get("titles") or []}
    left = 0
    for r in receipts:
        if r.get("route") != "loud" or not r.get("gated") or not wanted & set(r.get("sources") or []):
            continue
        if now - float(r.get("at") or 0) < LEFT_ALONE_HOURS * 3600:
            continue
        if not taken_titles & {fold(t) for t in r.get("titles") or []}:
            left += 1
    return math.log((3.0 + len(taken)) / (3.0 + 0.5 * left))


# ---- wishes -----------------------------------------------------------------------------------

def wishes(home: Path, now: float | None = None) -> list[dict]:
    """Standing wishes still in force: {"e": effect, "a": [words, all needed], "u": until, "q": quote}."""
    now = time.time() if now is None else now
    try:
        kept = json.loads((Path(home) / "redde-push" / WISHES).read_text())
    except Exception:
        return []
    return [w for w in kept if isinstance(w, dict) and w.get("e") in EFFECTS and w.get("a")
            and not (w.get("u") and float(w["u"]) <= now)]


def _until(text: str) -> float | None:
    text = str(text or "").strip()
    if not text:
        return None
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    if len(text) <= 10:   # a date: the whole of that day
        when = when.replace(hour=23, minute=59, second=59)
    return when.timestamp()


def wish(home: Path, effect: str, about: str, quote: str, until: str = "", now: float | None = None) -> dict:
    """Keeps a standing wish the person said; what the tool answers. Every word of `about` must be
    in their own words (`quote`), so a wish can't mute what they didn't name."""
    from . import ideas
    now = time.time() if now is None else now
    words = [w for w in fold(about).split() if len(w) > 1]
    said = set(fold(quote).split())
    if effect not in EFFECTS:
        return {"error": f"effect is one of {', '.join(EFFECTS)}"}
    if not words or not quote.strip():
        return {"error": "Give what it is about, in their words, and the quote of what they said."}
    missing = [w for w in words if w not in said]
    if missing:
        return {"error": f"Use only words they said: not in the quote: {', '.join(missing)}"}
    ends = _until(until)
    if until and ends is None:
        return {"error": "until is a date (YYYY-MM-DD) or a date and time"}
    if ends is not None and ends <= now:
        return {"error": "That date has passed."}
    if effect == "mute":
        # Redde's own Don't Suggest This list, so the phone shows it there; every word needed.
        ideas.block(home, " ".join(about.split()), every=words, until=ends)
        return {"kept": f"Won't suggest anything about {' + '.join(words)}" + (f" until {until}" if until else "")
                        + ". It's on their Don't Suggest This list in Redde."}
    kept = [w for w in wishes(home, now) if not (w["e"] == effect and w["a"] == words)]
    kept.insert(0, {"e": effect, "a": words, "q": core_clip(quote, 300), **({"u": ends} if ends else {}), "at": now})
    path = Path(home) / "redde-push" / WISHES
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(kept[:WISHES_MOST], ensure_ascii=False))
    tmp.replace(path)
    said_how = {"less": "kept quiet (in the deck, no sound)", "more": "let through more often",
                "always": "always rung, whatever the day's budget"}[effect]
    return {"kept": f"Cards about {' + '.join(words)} will be {said_how}" + (f" until {until}" if until else "") + "."}


def core_clip(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def wished(home: Path, made: dict, now: float) -> str:
    """The strongest wish that holds for this card set: "always", "more", "less" or ""."""
    text = set(fold(" ".join(f"{c.get('t', '')} {c.get('w', '')} {c.get('r', '')}"
                             for c in made.get("y") or [] if isinstance(c, dict)) + " " + str(made.get("b") or "")).split())
    found = {w["e"] for w in wishes(home, now) if set(w["a"]) <= text}
    for effect in ("less", "always", "more"):   # (a "less" wins: never louder than they asked)
        if effect in found:
            return effect
    return ""


def screen(home: Path, made: dict, kinds: list[str] | None = None, source: str = "", now: float | None = None,
           judging: threading.Event | None = None, gave_up: threading.Event | None = None) -> dict:
    """Decides how loud an unasked card set goes; marks `made` quiet (`z` "drawer") when it
    shouldn't ring. The receipt. `judging` is set while the judge (`judge.py`) is asked; past
    `gave_up` its verdict is dropped (the card already went)."""
    now = time.time() if now is None else now
    kinds = [k for k in kinds or [] if k]
    base = {"titles": titles_of(made), "profile": made.get("p", ""), "source": source,
            "sources": sources_of(made, kinds, source),
            "reqs": [request_id(c.get("r") or "") for c in made.get("y") or [] if isinstance(c, dict) and c.get("r")]}
    if kinds:
        base["kinds"] = kinds
    if not enabled(home):
        return trace.write(home, {**base, "route": "pass", "code": "gate_off", "gated": False})
    if made.get("l") == "now":
        return trace.write(home, {**base, "route": "pass", "code": "now", "gated": False})
    if any(k in proactive.SOON or k in DATED for k in kinds):
        return trace.write(home, {**base, "route": "pass", "code": "asked", "gated": False})
    if "quiet" in kinds:   # (a rule's "screen" or "digest" card: to the deck, never rung)
        made["z"] = "drawer"
        return trace.write(home, {**base, "route": "quiet", "code": "screen", "gated": False})
    allowed, spent = budget(home), used(home, now)
    counts = {"budget": allowed, "used": spent, "gated": True}
    if made.get("z") == "drawer":   # (Redde's own: this agent's last sets left alone)
        return trace.write(home, {**base, **counts, "route": "quiet", "code": "ignored"})
    wish_said = wished(home, made, now)

    def quiet(code: str) -> dict:
        made["z"] = "drawer"
        return trace.write(home, {**base, **counts, "route": "quiet", "code": code})

    if wish_said == "less":
        return quiet("wish_less")
    if repeated(home, base["titles"], now):
        return quiet("duplicate")
    if wish_said == "always":
        return trace.write(home, {**base, **counts, "used": spent + 1, "route": "loud", "code": "wish_always"})
    if lean(home, base["sources"], now) <= LEARNED:
        return quiet("learned")
    if spent >= allowed + (MORE_EXTRA if wish_said == "more" else 0):
        return quiet("over_budget")
    if wish_said != "more":
        from . import judge
        if judge.applies(home, source, kinds):
            if judging is not None:
                judging.set()
            verdict = judge.ask(home, made, allowed, now)
            if gave_up is not None and gave_up.is_set():
                return {}
            if verdict is not None:
                counts["judge"] = verdict["cards"]
                if not verdict["rings"]:
                    return quiet("judged")
    return trace.write(home, {**base, **counts, "used": spent + 1, "route": "loud",
                              "code": "wish_more" if spent >= allowed else "loud"})


def screen_safely(home: Path, made: dict, kinds: list[str] | None = None, source: str = "", now: float | None = None) -> None:
    """`screen`, failing open: on an error, or past `TIMEOUT`, `made` is left as Redde made it.
    Only the quiet mark (`z`) is ever taken from the gate's copy."""
    done: dict = {}
    trial = copy.deepcopy(made)
    judging, gave_up = threading.Event(), threading.Event()

    def run() -> None:
        try:
            done["receipt"] = screen(home, trial, kinds, source, now, judging, gave_up)
        except Exception as error:   # fail open
            done["error"] = error

    worker = threading.Thread(target=run, name="redde-push-gate", daemon=True)
    worker.start()
    worker.join(TIMEOUT)
    if worker.is_alive() and judging.is_set():   # (the judge has longer: a model answers in seconds)
        from . import judge
        worker.join(judge.WAIT_S)
    gave_up.set()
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
    from . import judge
    if words[:1] in (["on"], ["off"]):
        set_enabled(home, words[0] == "on")
    if words[:1] == ["judge"] and words[1:2] in (["on"], ["off"]):
        judge.set_enabled(home, words[1] == "on")
    state = "on" if enabled(home) else "off"
    return (f"redde-push gate {state} budget {used(home, time.time())}/{budget(home)} ({proactive.level(home)}) "
            f"judge {'on' if judge.enabled(home) else 'off'}")


# ---- tools ------------------------------------------------------------------------------------

TOOLSET = "redde_ideas"
WHY_TOOL = "redde_why"
WISH_TOOL = "redde_wish"
WHY_DESCRIPTION = (
    "Says why a notification did or didn't ring, and what was saved for the user: each card Redde or an agent "
    "brought up unasked (rang, went quiet to the deck, or passed as asked for), with the reason, today's push "
    "budget, and the lists, watches, reminders and facts saved by tools. Use it when they ask \"why did I get "
    "that?\", \"why didn't you tell me about X?\" or \"did you save X?\".")
WISH_DESCRIPTION = (
    "Keeps a standing wish the user states about what they're told unasked: \"stop suggesting Santa events in "
    "Biatorbágy\" (mute), \"fewer of those\" (less: quiet, in the deck), \"tell me more about X\" (more), \"always "
    "tell me when X\" (always: rings whatever the day's budget). `about` is the words a card must ALL contain, "
    "only words they said; keep it as narrow as they were. Only for what they said in this chat, never a guess.")


def register(ctx, home_of) -> None:
    """Offers `redde_why` and `redde_wish`. Kept in the main home, whichever bot asks."""
    from .calls import caller

    def why_handle(args, **kwargs) -> str:
        args = args if isinstance(args, dict) else {}
        root = caller(Path(home_of()))[1]
        about = str(args.get("about") or "")
        found = trace.why(root, about, most=15)
        deliveries = []
        try:    # fork: delivery receipts (receipts.py).
            from . import receipts
            deliveries = [receipts.format_line(r) for r in receipts.recent(root, about, most=10)]
        except Exception:
            pass
        return json.dumps({"budget": f"{used(root, time.time())}/{budget(root)} today",
                           "gate": "on" if enabled(root) else "off",
                           "receipts": [trace.said(r) for r in found] or ["nothing kept about that"],
                           "deliveries": deliveries or ["no recent push deliveries recorded"]}, ensure_ascii=False)

    def wish_handle(args, **kwargs) -> str:
        args = args if isinstance(args, dict) else {}
        root = caller(Path(home_of()))[1]
        return json.dumps(wish(root, str(args.get("effect") or ""), str(args.get("about") or ""),
                               str(args.get("quote") or ""), str(args.get("until") or "")), ensure_ascii=False)

    try:   # fork: the judge's own helper model (judge.py), in Redde's Helper models list
        ctx.register_auxiliary_task("redde_judge", display_name="Redde judge",
                                    description="Second look before an unasked idea rings the phone (cheap model)")
    except Exception:
        log.debug("redde-push: no helper model slot for the judge", exc_info=True)
    ctx.register_tool(name=WHY_TOOL, toolset=TOOLSET, emoji="🧾", handler=why_handle, schema={
        "name": WHY_TOOL, "description": WHY_DESCRIPTION,
        "parameters": {"type": "object", "properties": {
            "about": {"type": "string", "description": "A few words of what they ask about; empty for the latest"}}}})
    ctx.register_tool(name=WISH_TOOL, toolset=TOOLSET, emoji="🎚️", handler=wish_handle, schema={
        "name": WISH_TOOL, "description": WISH_DESCRIPTION,
        "parameters": {"type": "object", "properties": {
            "effect": {"type": "string", "enum": list(EFFECTS)},
            "about": {"type": "string", "description": "Words every matching card must contain, in their words"},
            "quote": {"type": "string", "description": "What they said, verbatim"},
            "until": {"type": "string", "description": "YYYY-MM-DD when they gave an end; else empty"}},
            "required": ["effect", "about", "quote"]}})
