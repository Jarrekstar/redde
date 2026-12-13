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
}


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
    if receipt.get("budget") is not None:
        line += f" (budget {receipt.get('used', 0)}/{receipt['budget']})"
    return line


def slash(home: Path, words: list[str]) -> str:
    """`why [words]`: the newest gate decisions, or those about these words."""
    found = why(home, " ".join(words))
    if not found:
        return "redde-push why: nothing kept" + (" about that" if words else "")
    return "redde-push why\n" + "\n".join(said(r) for r in found)
