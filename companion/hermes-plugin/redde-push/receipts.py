"""Notification delivery receipts (fork, 2026-12-15):
Tracks per-notification delivery state without modifying the stock iOS/Mac app:
- `sent`: accepted by push relay / APNs (`apns: 200` when returned by relay).
- `failed`: relay/APNs rejected or device gone (`410`).
- `delivered_cleared`: confirmed reached and dismissed/seen on a paired device (via Redde's
  `/redde-push cleared <device_ids> <note_ids>`, matching either the note's `m` ID or an idea
  card's per-card `clearID = SHA256("idea:" + offer + "/" + index)[:12]`).
- `tapped`: user tapped/acted on an idea card (via `gate.took()` matching the card's request hash).

Readable by the agent through `redde_why` and by slash command `/redde-push receipts [words]`.
State in the main home's `redde-push/delivery.json` (last `KEEP` notifications).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

log = logging.getLogger("redde_push")

FILE = "delivery.json"
KEEP = 500


def _path(home: Path) -> Path:
    return Path(home) / "redde-push" / FILE


@contextmanager
def _locked(home: Path):
    import fcntl
    path = _path(home).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def load(home: Path) -> dict:
    try:
        data = json.loads(_path(home).read_text())
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return data
    except Exception:
        pass
    return {"items": []}


def _save(home: Path, state: dict) -> None:
    path = _path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    items = state.get("items") or []
    if len(items) > KEEP:
        state["items"] = items[-KEEP:]
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def _idea_clear_id(offer: str, index: int) -> str:
    """Matches stock app `Shared/AgentIdeas.swift` (`SHA256("idea:" + offer + "/" + index)[:12]`)."""
    return hashlib.sha256(f"idea:{offer}/{index}".encode()).hexdigest()[:12]


def _extract_meta(made: dict) -> tuple[list[str], list[str], list[str]]:
    """Returns (titles, clear_ids, req_hashes) for a notification dict."""
    kind = str(made.get("k") or "")
    titles: list[str] = []
    clear_ids: list[str] = []
    reqs: list[str] = []
    if kind == "ideas":
        offer = str(made.get("i") or "")
        from . import gate
        for idx, card in enumerate(made.get("y") or []):
            if not isinstance(card, dict):
                continue
            if card.get("t"):
                titles.append(str(card["t"])[:80])
            if offer:
                clear_ids.append(_idea_clear_id(offer, idx))
            if card.get("r"):
                reqs.append(gate.request_id(str(card["r"])))
    else:
        for key in ("t", "h", "b"):
            if made.get(key):
                titles.append(str(made[key])[:80])
                break
    return titles, clear_ids, reqs


def record_sent(home: Path, made: dict, device: dict, ok: bool, status=None, error: str = "",
                now: float | None = None) -> dict | None:
    """Records a push attempt for one device. Skips silent `clear` control notes."""
    if not isinstance(made, dict) or made.get("k") == "clear":
        return None
    note_id = str(made.get("m") or "")
    if not note_id:
        return None
    now = time.time() if now is None else now
    dev_name = str(device.get("name") or device.get("id") or "device")[:60]
    titles, clear_ids, reqs = _extract_meta(made)

    with _locked(home):
        state = load(home)
        items: list[dict] = state.setdefault("items", [])
        rec = next((r for r in reversed(items) if r.get("note_id") == note_id), None)
        if rec is None:
            rec = {
                "note_id": note_id,
                "kind": str(made.get("k") or ""),
                "level": str(made.get("l") or ""),
                "quiet": str(made.get("z") or ""),
                "titles": titles,
                "clear_ids": clear_ids,
                "reqs": reqs,
                "at": now,
                "state": "sent" if ok else "failed",
                "devices": {},
            }
            items.append(rec)
        dev_entry = {
            "status": "sent" if ok else "failed",
            "at": now,
        }
        if status is not None:
            dev_entry["apns"] = status
        if error:
            dev_entry["error"] = str(error)[:160]
        rec.setdefault("devices", {})[dev_name] = dev_entry

        # Recompute aggregate state without downgrading confirmed states.
        if rec.get("state") not in ("delivered_cleared", "tapped"):
            any_sent = any(d.get("status") == "sent" for d in rec["devices"].values())
            rec["state"] = "sent" if any_sent else "failed"
        _save(home, state)
        return dict(rec)


def record_cleared(home: Path, note_ids: list[str], devices: set[str] | list[str] | None = None,
                   now: float | None = None) -> int:
    """Marks matching receipts as confirmed reached & cleared/seen on the device."""
    wanted = {str(n).strip() for n in (note_ids or []) if str(n).strip()}
    if not wanted:
        return 0
    now = time.time() if now is None else now
    updated = 0
    with _locked(home):
        state = load(home)
        for rec in state.get("items") or []:
            ids = {rec.get("note_id")} | set(rec.get("clear_ids") or [])
            if wanted & ids:
                if rec.get("state") != "tapped":
                    rec["state"] = "delivered_cleared"
                rec["cleared_at"] = now
                if devices:
                    rec["cleared_by"] = sorted(str(d) for d in devices)
                updated += 1
        if updated:
            _save(home, state)
    return updated


def record_tapped(home: Path, req_id: str, now: float | None = None) -> int:
    """Marks matching idea-card receipt as tapped/taken by the user."""
    if not req_id:
        return 0
    now = time.time() if now is None else now
    updated = 0
    with _locked(home):
        state = load(home)
        for rec in reversed(state.get("items") or []):
            if req_id in (rec.get("reqs") or []):
                rec["state"] = "tapped"
                rec["tapped_at"] = now
                updated += 1
                break
        if updated:
            _save(home, state)
    return updated


def recent(home: Path, about: str = "", most: int = 15) -> list[dict]:
    """Recent delivery receipts, newest first, optionally filtered by words in `about`."""
    from . import gate
    words = [w for w in gate.fold(about).split() if len(w) >= 2] if about else []
    out = []
    for rec in reversed(load(home).get("items") or []):
        if words:
            hay = gate.fold(" ".join(rec.get("titles") or []) + " " + str(rec.get("kind") or ""))
            if not all(w in hay for w in words):
                continue
        out.append(rec)
        if len(out) >= most:
            break
    return out


_STATE_LABEL = {
    "sent": "sent to APNs (not yet confirmed cleared on phone)",
    "delivered_cleared": "confirmed on phone (seen/cleared)",
    "tapped": "confirmed on phone (tapped/taken)",
    "failed": "failed to send",
}


def format_line(rec: dict) -> str:
    when = datetime.fromtimestamp(float(rec.get("at") or 0)).strftime("%Y-%m-%d %H:%M") if rec.get("at") else ""
    titles = ", ".join(rec.get("titles") or []) or rec.get("kind") or "notification"
    state = _STATE_LABEL.get(rec.get("state") or "", rec.get("state") or "unknown")
    devs = ", ".join(
        f"{name}: {info.get('status')}" + (f" (apns {info['apns']})" if info.get("apns") else "")
        + (f" ({info['error']})" if info.get("error") else "")
        for name, info in (rec.get("devices") or {}).items()
    )
    parts = [p for p in (when, titles, state, devs) if p]
    return " · ".join(parts)


def slash(home: Path, words: list[str]) -> str:
    about = " ".join(words).strip()
    found = recent(home, about, most=15)
    return "redde-push receipts " + json.dumps([format_line(r) for r in found], ensure_ascii=False)
