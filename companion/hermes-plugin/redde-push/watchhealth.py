"""Watch and scheduled-job health (fork, 2026-12-15):
1. Model-independent failure-streak alerts: when a watch or briefing fails repeatedly (even when
   `deliver: "local"` would normally swallow errors silently, e.g. OpenRouter HTTP 402 credits
   exhausted), raises one plain-language `level="now"` alert after `STREAK_ALERT` failures in a row
   (with cooldown so it never spams, resetting on the first successful run).
2. Output token cap middleware (`llm_request`): caps `max_tokens` / `max_completion_tokens` /
   `max_output_tokens` on cron and watch runs so providers like OpenRouter don't reserve 131072
   output tokens per check.
3. Optional opt-in fallback model: ONLY if `REDDE_WATCH_FALLBACK_MODEL` (and optional
   `REDDE_WATCH_FALLBACK_PROVIDER`) is explicitly configured in `.env`, switches a 402-failing
   watch onto that model and says so in the alert. Never modifies credits or capacity.

State in the main home's `redde-push/watch-health.json`.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

from . import envs

log = logging.getLogger("redde_push")

FILE = "watch-health.json"
STREAK_ALERT = 3
ALERT_COOLDOWN_S = 12 * 3600
WATCH_MAX_TOKENS = 1024
CRON_MAX_TOKENS = 4096

FALLBACK_MODEL_KEYS = ("REDDE_WATCH_FALLBACK_MODEL",)
FALLBACK_PROVIDER_KEYS = ("REDDE_WATCH_FALLBACK_PROVIDER",)

_CREDIT_ERR = re.compile(
    r"\b402\b|insufficient\s+credits|more\s+credits|fewer\s+max_tokens|"
    r"can\s+only\s+afford|quota\s+exceeded|billing|payment\s+required",
    re.I,
)
_WATCH_MARKER = re.compile(r"\[redde-watch:[^\]]*\]", re.I)


def _path(root: Path) -> Path:
    return Path(root) / "redde-push" / FILE


@contextmanager
def _locked(root: Path):
    import fcntl
    path = _path(root).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def load(root: Path) -> dict:
    try:
        data = json.loads(_path(root).read_text())
        if isinstance(data, dict) and isinstance(data.get("jobs"), dict):
            return data
    except Exception:
        pass
    return {"jobs": {}}


def _save(root: Path, state: dict) -> None:
    path = _path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def is_credit_error(error: str) -> bool:
    return bool(_CREDIT_ERR.search(error or ""))


def _clean_job_name(job: dict) -> str:
    from . import routines, watches
    raw = str(job.get("name") or "").strip()
    if watches.watch_id(raw) is not None:
        return watches.title(raw) or "Watch"
    cleaned = routines.untagged(raw).removeprefix("[redde] ").strip()
    return cleaned or "Scheduled check"


def record(root: Path, home: Path, profile: str, job: dict, failed: bool, error: str = "",
           now: float | None = None, cron=None) -> dict | None:
    """Records the outcome of one completed scheduled job run.
    Returns an alert dict `{title, body, streak, credit_error, switched_to}` when a failure streak
    reaches `STREAK_ALERT` (and cooldown has elapsed), else None. Model-independent."""
    now = time.time() if now is None else now
    job_id = str(job.get("id") or "")
    if not job_id:
        return None
    key = f"{profile}|{job_id}"
    label = _clean_job_name(job)
    err = " ".join(str(error or "").split())[:260]

    with _locked(root):
        state = load(root)
        jobs = state.setdefault("jobs", {})
        entry = dict(jobs.get(key) or {})
        entry["name"] = label
        entry["profile"] = profile
        entry["updated_at"] = now

        if not failed:
            entry["streak"] = 0
            entry.pop("last_error", None)
            entry.pop("credit_error", None)
            entry.pop("alerted_at", None)
            entry["last_ok_at"] = now
            jobs[key] = entry
            _save(root, state)
            return None

        prev = int(entry.get("streak") or 0)
        reported = int(job.get("failure_streak") or 0)
        streak = max(prev + 1, reported)
        credit = is_credit_error(err)
        entry["streak"] = streak
        entry["last_error"] = err
        entry["credit_error"] = credit
        entry["last_fail_at"] = now

        alert = None
        last_alert = float(entry.get("alerted_at") or 0)
        if streak >= STREAK_ALERT and (not last_alert or (now - last_alert) >= ALERT_COOLDOWN_S):
            switched = ""
            if credit:
                fb_model = envs.key(root, FALLBACK_MODEL_KEYS)
                fb_provider = envs.key(root, FALLBACK_PROVIDER_KEYS) or ""
                if fb_model and entry.get("switched_to") != fb_model:
                    from . import routines
                    if routines.set_model(home, job, fb_model, fb_provider, cron=cron, rename=False) == "set":
                        switched = fb_model
                        entry["switched_to"] = fb_model

            if credit:
                title = f"{label} stopped (credits)"
                body = (f"\"{label}\" has failed {streak} times in a row because the model provider "
                        f"rejected the request for credits/token budget ({err or 'HTTP 402'}).")
                if switched:
                    body += f" Switched it to fallback model {switched}."
                else:
                    body += " Top up credits or assign a cheaper model to this watch."
            else:
                title = f"{label} failing"
                body = (f"\"{label}\" has failed {streak} times in a row"
                        + (f": {err}." if err else "."))
            entry["alerted_at"] = now
            alert = {"title": title, "body": body, "streak": streak,
                     "credit_error": credit, "switched_to": switched}

        jobs[key] = entry
        _save(root, state)
        return alert


def failing(root: Path, min_streak: int = STREAK_ALERT) -> list[dict]:
    """Jobs currently on a failure streak >= `min_streak` (for briefings.health & status.report)."""
    out = []
    for entry in (load(root).get("jobs") or {}).values():
        if int(entry.get("streak") or 0) >= min_streak:
            out.append({
                "name": entry.get("name") or "Scheduled check",
                "streak": int(entry.get("streak") or 0),
                "credit_error": bool(entry.get("credit_error")),
                "error": str(entry.get("last_error") or "")[:140],
            })
    return sorted(out, key=lambda r: -r["streak"])


# ---- llm_request middleware: cap output tokens on cron / watch runs -----------------------------

def _is_watch_request(request: dict, context: dict) -> bool:
    session_id = str(context.get("session_id") or "")
    if "watch" in session_id.lower():
        return True
    for key in ("messages", "input"):
        items = request.get(key)
        if isinstance(items, list):
            for msg in items[:4]:
                if isinstance(msg, dict) and _WATCH_MARKER.search(str(msg.get("content") or "")):
                    return True
    return False


def _is_cron_request(request: dict, context: dict) -> bool:
    platform = str(context.get("platform") or "").lower()
    session_id = str(context.get("session_id") or "").lower()
    return platform == "cron" or session_id.startswith("cron") or _is_watch_request(request, context)


def cap_tokens(request: dict | None = None, **context) -> dict | None:
    """Hermes `llm_request` middleware: bounds output token reservations on cron/watch runs so
    OpenRouter (and similar providers) never ask for 131072 output tokens on a routine check.
    Never increases an existing lower cap; leaves normal interactive chats untouched."""
    if not isinstance(request, dict):
        return None
    if not _is_cron_request(request, context):
        return None
    is_watch = _is_watch_request(request, context)
    cap = WATCH_MAX_TOKENS if is_watch else CRON_MAX_TOKENS
    api_mode = str(context.get("api_mode") or "").lower()

    updated = dict(request)
    changed = False
    found_key = None
    for key in ("max_tokens", "max_completion_tokens", "max_output_tokens"):
        if key in updated and updated[key] is not None:
            found_key = key
            try:
                current = int(updated[key])
            except (TypeError, ValueError):
                current = cap + 1
            if current > cap:
                updated[key] = cap
                changed = True
    if found_key is None:
        target = "max_output_tokens" if api_mode == "responses" else "max_tokens"
        updated[target] = cap
        changed = True
    if not changed:
        return None
    return {
        "request": updated,
        "source": "redde-push",
        "reason": f"capped {'watch' if is_watch else 'cron'} output tokens to {cap}",
    }


def slash(root: Path, words: list[str]) -> str:
    return "redde-push watch-health " + json.dumps({"failing": failing(root, min_streak=1)}, ensure_ascii=False)
