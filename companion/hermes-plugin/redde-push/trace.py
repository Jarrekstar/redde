"""Receipts (fork, from Mr. Frog's receipts + trace): every decision the gate makes about a card
Redde or an agent brought up unasked is written down with a reason code, so "why did that ping?"
and "why didn't I hear about X?" have an answer (`/redde-push why`, the `redde_why` tool).

Kept in the main home as `redde-push/trace.jsonl`, newest last, the last `KEEP` receipts. A
receipt never holds more than the card's own headings: what was sent is on the phone already.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path

log = logging.getLogger("redde_push")

FILE = "trace.jsonl"
KEEP = 2000
_lock = threading.Lock()

#: Reason codes, what each means in words (for `why`).
CODES = {
    "asked": "asked for or dated: never gated",
    "now": "marked urgent (now): never gated",
    "loud": "within today's push budget: rang or showed a banner",
    "over_budget": "today's push budget was used up: went quiet to the deck",
    "duplicate": "the same card went out loud lately: went quiet to the deck",
    "ignored": "this agent's last cards were left alone: went quiet to the deck",
    "gate_off": "the gate is turned off: sent as Redde would",
    "fail_open": "the gate failed or was slow: sent as Redde would",
    "learned": "cards from here were left alone more than taken lately: went quiet to the deck",
    "wish_less": "they asked for fewer of these: went quiet to the deck",
    "wish_more": "they asked for more of these: rang past the day's budget",
    "wish_always": "they asked always to hear of these: rang whatever the budget",
    "taken": "they took this card",
    "screen": "a rule's card meant for the deck only: quiet",
    "saved": "saved by a tool",
    "judged": "a model's second look found it not worth ringing for now: went quiet to the deck",
}

#: The tools that save something for the person, whose saves get a receipt (`saved`).
SAVING = ("redde_list", "keep_an_eye_on", "heads_up_before", "follow_up_later", "redde_fact", "redde_goal",
          "redde_wish", "phone_reminders_add", "phone_alarms_set", "phone_calendar_add_event")
#: The arguments worth keeping of a save, in this order, cut short.
_SAID_ARGS = ("action", "list", "title", "text", "item", "items", "what", "about", "name", "when", "time",
              "start", "date", "until", "effect")


def _path(home: Path) -> Path:
    return Path(home) / "redde-push" / FILE


def write(home: Path, receipt: dict) -> dict:
    """Appends one receipt (stamped `at` if it has none); trims the file past `KEEP`."""
    receipt = {"at": round(time.time(), 3), **receipt}
    path = _path(home)
    line = json.dumps(receipt, ensure_ascii=False, separators=(",", ":"))
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        try:
            if path.stat().st_size > KEEP * 400:
                lines = path.read_text(encoding="utf-8").splitlines()
                if len(lines) > KEEP:
                    tmp = path.with_suffix(".new")
                    tmp.write_text("\n".join(lines[-KEEP:]) + "\n", encoding="utf-8")
                    tmp.replace(path)
        except Exception:
            log.debug("redde-push: trimming receipts failed", exc_info=True)
    return receipt


def saved(home: Path, tool: str, args, result) -> dict | None:
    """`post_tool_call`: a receipt for what one of the `SAVING` tools saved, or failed to."""
    if tool not in SAVING:
        return None
    args = args if isinstance(args, dict) else {}
    parts = []
    for key in _SAID_ARGS:
        value = args.get(key)
        if value in (None, "", []):
            continue
        if isinstance(value, list):
            value = ", ".join(str(v.get("text") or v.get("title") or v) if isinstance(v, dict) else str(v) for v in value[:6])
        parts.append(f"{key}={' '.join(str(value).split())[:80]}")
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
    failed = '"error"' in (text or "")[:400]
    return write(home, {"route": "saved", "code": "saved", "tool": tool, "ok": not failed,
                        "titles": [f"{tool}: {'; '.join(parts)}"[:240]]})


def read(home: Path, since: float = 0) -> list[dict]:
    """Every receipt kept, oldest first (from `since`)."""
    try:
        lines = _path(home).read_text(encoding="utf-8").splitlines()
    except Exception:
        return []
    found = []
    for line in lines:
        try:
            receipt = json.loads(line)
        except Exception:
            continue
        if isinstance(receipt, dict) and float(receipt.get("at") or 0) >= since:
            found.append(receipt)
    return found


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[^\W_]+", str(text or "").lower()) if len(w) > 2}


def why(home: Path, about: str = "", most: int = 10) -> list[dict]:
    """The newest receipts, or those whose headings share a word with `about`."""
    receipts = read(home)
    wanted = _words(about)
    if wanted:
        receipts = [r for r in receipts if wanted & _words(" ".join(r.get("titles") or []))]
    return receipts[-most:][::-1]


def said(receipt: dict) -> str:
    """One receipt as a line."""
    when = time.strftime("%a %H:%M", time.localtime(float(receipt.get("at") or 0)))
    titles = "; ".join(receipt.get("titles") or []) or "(no heading)"
    code = str(receipt.get("code") or "")
    line = f"{when} {receipt.get('route', '?')} [{code}] {titles}: {CODES.get(code, code)}"
    if receipt.get("route") == "saved" and receipt.get("ok") is False:
        line += " (the tool answered with an error: not saved)"
    if receipt.get("cards"):   # fork: an arrival's cards in Mr. Frog's chat (botchat.py)
        line += f" (cards: {receipt['cards']})"
    if receipt.get("budget") is not None:
        line += f" (budget {receipt.get('used', 0)}/{receipt['budget']})"
    return line


def slash(home: Path, words: list[str]) -> str:
    """`why [words]`: the newest gate decisions, or those about these words."""
    found = why(home, " ".join(words))
    if not found:
        return "redde-push why: nothing kept" + (" about that" if words else "")
    return "redde-push why\n" + "\n".join(said(r) for r in found)
