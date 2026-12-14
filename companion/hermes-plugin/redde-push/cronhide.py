"""Scheduled runs' prompts out of sight (fork, 2026-12-14, Zoltán: "I don't want to see these
messages, just the reply to them").

Hermes keeps each cron run as a session of its own, and stores the job's prompt, wrapped in its own
"[IMPORTANT: You are running as a scheduled cron job…]" preamble, as an ordinary user message, with
the session titled by that prompt on releases before Hermes titled cron sessions. Redde lists those
runs (Scheduled runs) and draws the prompt as the person's own bubble, like any user row. Conduit
did the same: each client that opens a run shows it, which is why it kept coming back.

Hermes has the mark for this: a user row with `display_kind` "hidden" is model-facing text no client
shows (the Desktop app's own hidden sends), and Redde leaves such rows out of a transcript on both
connections (`ConversationHistory`). So the plugin marks a run's prompt hidden in that profile's
`state.db`, and names an untitled run (or one titled by its prompt) after its job. The model still
reads the row when the conversation is carried on. Done as the run's reply comes (`post_llm_call`)
and, as a backstop, over the last two days' runs on each pass of the schedules' loop.

Only rows Hermes wrote for a cron run are touched: role "user", in a session whose source is
"cron", with no display_kind yet: the run's first user row and any in Hermes's preamble. A Hermes without the column is left alone.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger("redde_push")

HIDDEN = "hidden"
#: How Hermes's cron preamble starts (cron/scheduler_prompt.py `_CRON_HINT`).
PREAMBLE = "[IMPORTANT: You are running as a scheduled cron job"
SWEEP_DAYS = 2


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _job_names(home: Path) -> dict[str, str]:
    try:
        data = json.loads((Path(home) / "cron" / "jobs.json").read_text())
    except (OSError, ValueError):
        return {}
    jobs = data.get("jobs") if isinstance(data, dict) else data
    return {str(j.get("id")): str(j.get("name") or "") for j in jobs or [] if isinstance(j, dict) and j.get("id")}


def _title_for(session_id: str, started: float, names: dict[str, str]) -> str:
    """"Morning ideas · Dec 14, 07:30" from the job's name (the `[redde…]` tag taken off)."""
    job = session_id[len("cron_"):].rsplit("_", 2)[0] if session_id.startswith("cron_") else ""
    name = names.get(job) or "Scheduled run"
    if name.startswith("[") and "]" in name:
        name = name.split("]", 1)[1].strip() or name
    return f"{name[:1].upper()}{name[1:]} · {datetime.fromtimestamp(started).strftime('%b %d, %H:%M')}"


def tidy(home: Path, session_id: str | None = None, now: float | None = None) -> int:
    """Marks the prompts of this profile's cron runs hidden (one run, or the last `SWEEP_DAYS`), and
    titles runs titled by their prompt. How many rows it changed."""
    db = Path(home) / "state.db"
    if not db.is_file():
        return 0
    now = time.time() if now is None else now
    try:
        conn = sqlite3.connect(str(db), timeout=2)
    except sqlite3.Error:
        return 0
    changed = 0
    try:
        if "display_kind" not in _columns(conn, "messages"):
            return 0
        where, args = ("s.id = ?", (session_id,)) if session_id else ("s.started_at >= ?", (now - SWEEP_DAYS * 86400,))
        sessions = conn.execute(f"SELECT s.id, s.started_at FROM sessions s WHERE s.source = 'cron' AND {where}",
                                args).fetchall()
        if not sessions:
            return 0
        titled = "title" in _columns(conn, "sessions")
        names = _job_names(home)
        with conn:
            for sid, started in sessions:
                # The run's own prompt: its first user row, and any row in Hermes's preamble. What the
                # person writes on carrying the run on stays theirs, and shown.
                changed += conn.execute(
                    "UPDATE messages SET display_kind = ? WHERE session_id = ? AND role = 'user' "
                    "AND display_kind IS NULL AND (content LIKE ? OR id = (SELECT MIN(id) FROM messages "
                    "WHERE session_id = ? AND role = 'user'))", (HIDDEN, sid, PREAMBLE + "%", sid)).rowcount
                if not titled:
                    continue
                title = conn.execute("SELECT title FROM sessions WHERE id = ?", (sid,)).fetchone()[0]
                if title and not str(title).startswith(PREAMBLE[:12]):
                    continue
                wanted = _title_for(sid, float(started or now), names)
                for attempt in (wanted, f"{wanted} ({sid[-6:]})"):
                    try:
                        conn.execute("UPDATE sessions SET title = ? WHERE id = ?", (attempt, sid))
                        break
                    except sqlite3.IntegrityError:   # (titles are unique on some releases)
                        continue
    except sqlite3.Error:
        log.debug("redde-push: hiding cron prompts failed in %s", home, exc_info=True)
    finally:
        conn.close()
    return changed


def sweep(root: Path, now: float | None = None) -> int:
    """Every profile's recent runs (the schedules' loop)."""
    from .routines import Stores
    return sum(tidy(home, now=now) for _, home in Stores(root).homes())
