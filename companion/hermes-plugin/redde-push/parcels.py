"""Parcel pickups from courier mail (fork, 2026-12-15: parcel pickups should reach the person by
themselves, at the right place).

Mails are read by `parcellayouts.py`, a generic engine driven by layout descriptors (data:
`parcel_layouts.json`, plus the owner's override in `redde-push/parcel_layouts.json`). This
module keeps what was read and acts on it:

- **ready** (opening code, locker, deadline all read) and **ready_unpaid** (FOXPOST Z-BOX cash on
  delivery: a payment authentication code, the opening code follows after payment): one item on
  Redde's "Parcel pickups" list, pinned to the locker's place; lockers in the same retail park share
  one errand, so one visit gives one arrival notification with every parcel in it.
- **waiting** (pre-notice, planned delivery) and **home_delivery** (a courier coming to the door;
  its PIN is for the driver): tracked, never a reminder.
- **collected**, or past the pickup deadline (`sweep`): ticked off, so they drop away.
- **unreadable**: a known courier's parcel mail the descriptors can't read (no code, no deadline…).
  Never a reminder with a blank field, never a guessed code. One plain alert per new layout
  (fingerprint), sent by `tend` from the routines loop; then, unless switched off, self-repair
  (`parcelrepair.py`) asks the model for a corrected descriptor and only uses it if every test
  mail still reads correctly.

The same mail twice changes nothing; a follow-up (Z-BOX opening code after payment) updates its
parcel in place, matched on the courier's parcel id. Nothing the owner reads carries an internal id.

State in the main home's `redde-push/parcels.json`; errands on Redde's "Parcel pickups" list.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

from . import parcellayouts as engine
from . import places

log = logging.getLogger("redde_push")

FILE = "parcels.json"
LIST_TITLE = "Parcel pickups"
SEEN_KEEP = 500
PARCEL_KEEP = 200
DRIFT_KEEP = 50
LOG_KEEP = 30
#: Between two "couldn't read" alerts about the same courier (a second new layout within this
#: time is covered by the first alert; it is still listed in `/redde-push parcels status`).
ALERT_COOLDOWN_S = 6 * 3600
#: How much of an unreadable mail is kept for self-repair (and dropped once it is resolved).
KEEP_TEXT = 8000
OPEN = ("ready", "ready_unpaid")
REMINDED = ("ready", "ready_unpaid")


# ---- store --------------------------------------------------------------------------------------

def _path(home: Path) -> Path:
    return Path(home) / "redde-push" / FILE


@contextmanager
def _locked(home: Path):
    folder = Path(home) / "redde-push"
    folder.mkdir(parents=True, exist_ok=True)
    handle = open(os.open(folder / "parcels.lock", os.O_WRONLY | os.O_CREAT, 0o600), "w")
    try:
        try:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass
        yield
    finally:
        handle.close()


def load(home: Path) -> dict:
    try:
        kept = json.loads(_path(home).read_text())
        if isinstance(kept, dict):
            for key, empty in (("parcels", {}), ("seen_mails", []), ("drift", {}), ("outbox", []),
                               ("layout_log", []), ("settings", {}), ("repair_budget", {})):
                kept.setdefault(key, empty)
            return kept
    except Exception:
        pass
    return {"parcels": {}, "seen_mails": [], "drift": {}, "outbox": [], "layout_log": [], "settings": {},
            "repair_budget": {}}


def _save(home: Path, state: dict) -> None:
    path = _path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    parcels = state.get("parcels") or {}
    if len(parcels) > PARCEL_KEEP:
        keep = sorted(parcels.items(), key=lambda kv: float(kv[1].get("updated_at") or 0))[-PARCEL_KEEP:]
        state["parcels"] = dict(keep)
    seen = state.get("seen_mails") or []
    if len(seen) > SEEN_KEEP:
        state["seen_mails"] = seen[-SEEN_KEEP:]
    drift = state.get("drift") or {}
    if len(drift) > DRIFT_KEEP:
        state["drift"] = dict(sorted(drift.items(), key=lambda kv: float(kv[1].get("first_seen") or 0))[-DRIFT_KEEP:])
    state["layout_log"] = (state.get("layout_log") or [])[-LOG_KEEP:]
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def self_repair_on(state: dict) -> bool:
    return (state.get("settings") or {}).get("self_repair", True) is not False


# ---- reading ------------------------------------------------------------------------------------

def parse(message: dict, text: str, now: float | None = None, home: Path | None = None) -> dict | None:
    """One email read through the layouts in force for `home` (shipped ones when None). None when
    it isn't a known courier's parcel mail. Never invents a code; a Z-BOX payment authentication
    code is kept apart from the opening code."""
    layouts = engine.load(home)[0]
    try:
        return engine.read(layouts, message, text, now=now)
    except Exception:
        log.debug("redde-push: reading a parcel mail failed", exc_info=True)
        return None


def detect_courier(message: dict, text: str, home: Path | None = None) -> str | None:
    """The courier a mail comes from (or was forwarded from), by the descriptors' senders."""
    layouts = engine.load(home)[0]
    if not engine.is_candidate(layouts, message, text):
        return None
    msg, _ = engine.unwrap(message, engine.prepare(text))
    address = engine.sender_address(msg)
    for d in layouts.get("descriptors") or []:
        if not d.get("disabled") and engine._sender_ok(address, (d.get("match") or {}).get("senders") or []):
            return d["courier"]
    return None


# ---- what the owner reads -----------------------------------------------------------------------

_LANDMARKS = ("Tesco", "Auchan", "Aldi", "Lidl", "Spar", "Interspar", "Penny", "OBI", "IKEA", "Decathlon", "MOL",
              "OMV", "Shell", "Rossmann", "DM", "XXXLutz", "Praktiker", "Fressnapf")


def _place_name(parsed: dict) -> str:
    """Clean human-readable place name for the locker / retail park."""
    locker = str(parsed.get("locker") or "").strip()
    address = str(parsed.get("address") or "").strip()
    if address:
        for landmark in _LANDMARKS:
            if re.search(rf"\b{re.escape(landmark)}\b", locker, re.I) and not re.search(rf"\b{re.escape(landmark)}\b", address, re.I):
                return f"{landmark}, {address}"[:80]
        return address[:80]
    return locker[:80]


def _who(parcel: dict) -> str:
    item = str(parcel.get("item") or "")
    if item:
        return item if len(item) <= 40 else item[:39].rstrip(" ,") + "…"
    return str(parcel.get("sender") or "")


def _cod_words(parcel: dict) -> str:
    if parcel.get("cod"):
        return f"COD {parcel['cod']}" + (" (paid)" if parcel.get("cod_paid") else "")
    if parcel.get("cod_paid"):
        return "paid"
    return "nothing to pay"


def _display(parcel: dict) -> str:
    return str(parcel.get("display") or parcel.get("courier") or "Parcel")


def _fit(parts: list[str], limit: int, shorten: tuple[int, ...] = ()) -> str:
    """Parts joined with " · " within `limit`, shortening the parts named in `shorten` first."""
    parts = [p or "" for p in parts]      # keep positions: `shorten` names them
    for i in shorten:
        line = " · ".join(p for p in parts if p)
        if len(line) <= limit:
            break
        if i >= len(parts) or not parts[i]:
            continue
        over = len(line) - limit
        keep = max(12, len(parts[i]) - over - 1)
        if keep < len(parts[i]):
            parts[i] = parts[i][:keep].rstrip(" ,") + "…"
    return " · ".join(p for p in parts if p)[:limit]


def selftest(home: Path | None = None) -> dict:
    """Every test mail (shipped and the home's own) read through the layouts in force."""
    return engine.selftest(home)


def _texts(parcel: dict) -> dict:
    """The list item, and the arrival card's title and line, for one parcel: courier, item or
    sender, locker, code, cash on delivery, deadline. No internal ids."""
    display, who = _display(parcel), _who(parcel)
    locker = str(parcel.get("locker") or "")
    by = f"by {parcel['deadline_label']}" if parcel.get("deadline_label") else ""
    head = f"{display} ({who})" if who and who.lower() not in display.lower() else display
    if parcel.get("status") == "ready_unpaid" or (not parcel.get("code") and parcel.get("auth_code")):
        cod = parcel.get("cod") or "the amount due"
        pay = f"pay {cod} first; the opening code follows in a second mail"
        auth = f"auth code {parcel['auth_code']} for the payment (not the opening code)" if parcel.get("auth_code") else ""
        item = " · ".join(p for p in (head, locker, pay, auth, by) if p)
        if len(item) > 200:
            auth = auth.replace(" (not the opening code)", "")
            item = _fit([head, locker, pay, auth, by], 200, shorten=(0, 1))
        title = f"Pay {cod} first · {display}"
        why = _fit(["The opening code follows in a second mail", by, auth.replace(" (not the opening code)", ""), who],
                   120, shorten=(3, 2))
    else:
        code = f"code {parcel.get('code_display') or parcel.get('code')}"
        item = _fit([head, locker, code, _cod_words(parcel), by], 200, shorten=(0, 1))
        note = str(parcel.get("note") or "")
        if note and len(item) + len(note) + 3 <= 200:
            item += f" · {note}"
        title = f"{display} · {code}"
        why = _fit([who, locker, _cod_words(parcel), by], 120, shorten=(0, 1))
    return {"item": item, "title": title[:60], "why": why}


# ---- place consolidation & list sync ------------------------------------------------------------

def _address_tokens(text: str) -> set[str]:
    """Significant words of a street address / place for matching nearby lockers."""
    stop = {"ut", "utca", "ter", "korut", "setany", "hu", "hungary", "magyarorszag", "box", "abox",
            "zbox", "automata", "csomagautomata", "csomagpont", "alzabox", "foxpost", "gls",
            "packeta", "dpd", "mpl", "pickup", "locker", "a-box", "z-box"}
    return {w for w in places.fold(text).replace("–", "-").split() if len(w) >= 2 and w not in stop}


def _consolidate_place(home: Path, parsed: dict, existing_parcels: dict, get=None) -> dict:
    """Pins the locker's place and merges with any existing errand/parcel place in the same
    retail park (within RADIUS_M or sharing street+town), so one visit yields one notification."""
    name = _place_name(parsed)
    lat, lon = parsed.get("lat"), parsed.get("lon")
    pinned = places.pin(home, name, lat=lat, lon=lon, get=get) if name else {"n": parsed["courier"]}
    if pinned.get("lat") is None and parsed.get("address") and parsed.get("address") != name:
        alt = places.pin(home, parsed["address"], get=get)
        if alt.get("lat") is not None:
            pinned = {**alt, "n": name}
    if pinned.get("a") is None and parsed.get("address"):
        pinned["a"] = parsed["address"]

    candidates: list[dict] = [e["place"] for e in places.errands(home) if isinstance(e.get("place"), dict)]
    for p in existing_parcels.values():
        if p.get("status") in OPEN and isinstance(p.get("place"), dict) and p["place"].get("n"):
            candidates.append(p["place"])

    my_tokens = _address_tokens(f"{pinned.get('n', '')} {pinned.get('a', '')} {parsed.get('locker', '')} {parsed.get('address', '')}")
    for cand in candidates:
        if pinned.get("lat") is not None and cand.get("lat") is not None:
            if places.distance_m(float(pinned["lat"]), float(pinned["lon"]), float(cand["lat"]), float(cand["lon"])) <= places.RADIUS_M:
                return dict(cand)
        if len(my_tokens & _address_tokens(f"{cand.get('n', '')} {cand.get('a', '')}")) >= 3:
            return dict(cand)
    return pinned


def _format_item(parcel: dict) -> str:
    return _texts(parcel)["item"]


def _parcel_key(parsed: dict) -> str:
    courier = parsed["courier"].lower()
    if parsed.get("parcel_id"):
        return f"{courier}:{places.fold(parsed['parcel_id'])}"
    if parsed.get("code"):
        return f"{courier}:code:{parsed['code']}"
    if parsed.get("auth_code"):
        return f"{courier}:auth:{parsed['auth_code']}"
    basis = f"{parsed['courier']}|{parsed.get('sender') or ''}|{parsed.get('locker') or ''}|{parsed.get('address') or ''}"
    return f"{courier}:{hashlib.sha1(places.fold(basis).encode()).hexdigest()[:10]}"


def _find_match(parcels_map: dict, parsed: dict) -> tuple[str | None, dict | None]:
    """The parcel a mail is about: by the courier's parcel id first (Z-BOX follow-up, waiting ->
    ready, collected), then by code, then the only open parcel of that courier for a collected mail
    or an opening code that follows a pay-first mail."""
    direct = _parcel_key(parsed)
    if direct in parcels_map:
        return direct, parcels_map[direct]
    courier = parsed["courier"]
    ids = {places.fold(i) for i in [parsed.get("parcel_id"), *(parsed.get("ids") or [])] if i}
    for key, rec in parcels_map.items():
        if rec.get("courier") != courier:
            continue
        theirs = {places.fold(i) for i in [rec.get("parcel_id") or rec.get("tracking"), *(rec.get("ids") or [])] if i}
        if ids and ids & theirs:
            return key, rec
    for key, rec in parcels_map.items():
        if rec.get("courier") != courier:
            continue
        if parsed.get("code") and rec.get("code") == parsed["code"]:
            return key, rec
        if parsed.get("auth_code") and rec.get("auth_code") == parsed["auth_code"]:
            return key, rec
    if parsed.get("parcel_id"):
        return None, None
    open_same = [(k, r) for k, r in parcels_map.items()
                 if r.get("courier") == courier and r.get("status") in ("ready", "ready_unpaid", "waiting")]
    if len(open_same) == 1:
        only_k, only_r = open_same[0]
        if parsed["status"] == "collected":
            return only_k, only_r
        if parsed.get("kind") == "ready" and only_r.get("status") == "waiting":
            return only_k, only_r
        if parsed.get("kind") == "ready" and only_r.get("auth_code") and not only_r.get("code") and parsed.get("code"):
            return only_k, only_r
    return None, None


def _upsert_list_item(home: Path, parcel: dict, now: float) -> tuple[str, str]:
    """Creates or updates the parcel's errand item on Redde's Parcel pickups list. Returns (list_id, item_id)."""
    from . import lists
    texts = _texts(parcel)
    text = texts["item"]
    place = parcel["place"]
    meta = {k: parcel.get(k) for k in ("courier", "display", "sender", "item", "locker", "code", "code_display", "cod",
                                       "cod_paid", "deadline_label", "deadline_ts", "status")
            if parcel.get(k) not in (None, "", False)}
    if parcel.get("auth_code") and not parcel.get("code"):
        meta["auth_code"] = parcel["auth_code"]
    meta["title"], meta["why"] = texts["title"], texts["why"]
    with lists._locked(home):
        all_lists = lists.load(home)
        kept = next((k for k in all_lists if str(k.get("title") or "").casefold() == LIST_TITLE.casefold()), None)
        if kept is None:
            kept = {"id": hashlib.sha1(LIST_TITLE.encode()).hexdigest()[:10], "title": LIST_TITLE, "kind": "todo",
                    "emoji": "📦", "color": "orange", "made": int(now), "by": "redde", "changed": int(now), "items": []}
            all_lists.append(kept)
        items = kept.setdefault("items", [])
        target = None
        if parcel.get("item_id"):
            target = next((i for i in items if i.get("id") == parcel["item_id"]), None)
        if target is None:
            target = next((i for i in items if not i.get("done") and i.get("text") == text), None)
        if target is None:
            target = lists._new_items([text], "redde", int(now))[0]
            items.append(target)
        else:
            target["text"] = text
            target["done"] = False
            target.pop("done_at", None)
        target["place"] = place
        target["parcel"] = meta
        kept["changed"] = int(now)
        lists.save(home, all_lists)
        return kept["id"], target["id"]


def _check_off_item(home: Path, list_id: str | None, item_id: str | None, now: float) -> bool:
    if not list_id or not item_id:
        return False
    from . import lists
    with lists._locked(home):
        all_lists = lists.load(home)
        kept = next((k for k in all_lists if k.get("id") == list_id), None)
        if kept is None:
            return False
        for item in kept.get("items") or []:
            if item.get("id") == item_id and not item.get("done"):
                item["done"] = True
                item["done_at"] = int(now)
                kept["changed"] = int(now)
                lists.save(home, all_lists)
                return True
    return False


# ---- drift: a known courier's parcel mail that can't be read -----------------------------------

def _when_words(ts: float) -> str:
    return engine.local_dt(ts).strftime("%a %b %d %H:%M").replace(" 0", " ")


def drift_alert(courier: str, subject: str, received: float) -> tuple[str, str]:
    """The owner's alert, in plain words, model-independent."""
    subject = " ".join(str(subject or "(no subject)").split())[:100]
    return (f"{courier} mail I couldn't read"[:60],
            f"A {courier} mail arrived that I couldn't read: {subject}, received {_when_words(received)}. Open it in Mail.")


def _note_drift(state: dict, parsed: dict, message: dict, text: str, now: float) -> None:
    drifts = state.setdefault("drift", {})
    fp = parsed["fingerprint"]
    entry = drifts.get(fp)
    if entry is None:
        entry = drifts[fp] = {"courier": parsed["courier"], "descriptor": parsed.get("descriptor"),
                              "kind": parsed.get("kind"), "missing": parsed.get("missing") or [],
                              "subject": parsed.get("subject") or "", "received": parsed.get("date") or now,
                              "first_seen": now, "mails": 0, "status": "open"}
        msg = {k: message.get(k) for k in ("id", "from", "address", "subject", "date") if message.get(k) is not None}
        entry["mail"] = {"message": msg, "text": engine.prepare(text)[:KEEP_TEXT]}
        title, body = drift_alert(parsed["courier"], parsed.get("subject") or "", parsed.get("date") or now)
        state.setdefault("outbox", []).append({"kind": "drift", "fp": fp, "courier": parsed["courier"],
                                               "title": title, "body": body, "at": now})
    entry["mails"] = int(entry.get("mails") or 0) + 1
    entry["last_seen"] = now


# ---- public API ---------------------------------------------------------------------------------

def ingest(home: Path, message: dict, text: str, now: float | None = None, get=None, layouts: dict | None = None) -> dict | None:
    """Processes one email. Idempotent on replay: never duplicates items, never invents codes.
    Returns the updated parcel record, or None if the email isn't a courier parcel mail."""
    now = time.time() if now is None else now
    if layouts is None:
        layouts = engine.load(home)[0]
    try:
        parsed = engine.read(layouts, message, text, now=now)
    except Exception:
        log.debug("redde-push: reading a parcel mail failed", exc_info=True)
        return None
    if parsed is None:
        return None
    mail_id = parsed.get("mail_id") or ""
    with _locked(home):
        state = load(home)
        parcels_map = state["parcels"]
        key, existing = _find_match(parcels_map, parsed) if parsed.get("courier") else (None, None)
        status = parsed["status"]
        if status == "unreadable" and existing is not None and parsed.get("kind") in REMINDED:
            # A follow-up that lacks what its parcel already has (a Z-BOX opening code mail without the deadline).
            merged = {**existing, **{k: v for k, v in parsed.items() if v not in (None, "", [], False)}}
            if all(engine._has(merged, f) for f in parsed.get("missing") or []):
                parsed = {**parsed, "status": parsed["kind"]}
                status = parsed["status"]
        if mail_id and mail_id not in state["seen_mails"]:
            state["seen_mails"].append(mail_id)

        if status == "unreadable":
            _note_drift(state, parsed, message, text, now)
            ukey = "unreadable:" + hashlib.sha1(f"{mail_id}|{parsed['fingerprint']}|{parsed.get('subject')}".encode()).hexdigest()[:12]
            record = dict(parcels_map.get(ukey) or {})
            record.update({"key": ukey, "courier": parsed["courier"], "status": "unreadable", "subject": parsed.get("subject"),
                           "received": parsed.get("date"), "fingerprint": parsed["fingerprint"], "mail_id": mail_id,
                           "missing": parsed.get("missing") or [], "updated_at": now})
            parcels_map[ukey] = record
            _save(home, state)
            return dict(record)

        if status == "collected":
            if existing is not None:
                existing["status"] = "collected"
                existing["collected_at"] = now
                existing["updated_at"] = now
                _check_off_item(home, existing.get("list_id"), existing.get("item_id"), now)
                _save(home, state)
                return dict(existing)
            _save(home, state)
            return None

        if key is None:
            key = _parcel_key(parsed)
        record = dict(existing or {})
        was = record.get("status")
        record["key"] = key
        record["courier"] = parsed["courier"]
        for field in ("display", "sender", "item", "locker", "address", "note", "deadline", "deadline_ts", "deadline_label",
                      "planned", "parcel_id", "tracking", "descriptor"):
            if parsed.get(field):
                record[field] = parsed[field]
        if parsed.get("zbox"):
            record["zbox"] = True
        record["ids"] = sorted(set(record.get("ids") or []) | set(parsed.get("ids") or []))
        if parsed.get("cod"):
            record["cod"] = parsed["cod"]
        if parsed.get("cod_paid"):
            record["cod_paid"] = True
        if parsed.get("cod_zero") and not record.get("cod"):
            record["cod_zero"] = True
        if parsed.get("lat") is not None:
            record["lat"], record["lon"] = parsed["lat"], parsed["lon"]
        # The payment authentication code and the opening code are never mixed up.
        if parsed.get("auth_code"):
            record["auth_code"] = parsed["auth_code"]
        if parsed.get("code"):
            record["code"] = parsed["code"]
            record["code_display"] = parsed.get("code_display") or parsed["code"]
            if was == "ready_unpaid" and record.get("cod"):
                record["cod_paid"] = True      # the opening code comes only after payment
        record["updated_at"] = now

        if status in REMINDED:
            if was in ("collected", "expired"):
                pass
            elif record.get("deadline_ts") and float(record["deadline_ts"]) < now:
                record["status"] = "expired"
                if record.get("item_id"):
                    _check_off_item(home, record.get("list_id"), record.get("item_id"), now)
            else:
                record["status"] = "ready" if record.get("code") else "ready_unpaid"
                if not record.get("place") or (parsed.get("lat") is not None and record["place"].get("lat") is None):
                    record["place"] = _consolidate_place(home, {**parsed, **record}, parcels_map, get=get)
                list_id, item_id = _upsert_list_item(home, record, now)
                record["list_id"], record["item_id"] = list_id, item_id
        elif status == "home_delivery":
            if was not in ("collected",):
                record["status"] = "home_delivery"
        else:   # waiting
            if was not in ("ready", "ready_unpaid", "collected", "expired"):
                record["status"] = "waiting"
        parcels_map[key] = record
        _save(home, state)
        return dict(record)


def sweep(home: Path, now: float | None = None) -> int:
    """Checks off any open parcel whose pickup deadline has passed so expired ones never linger."""
    now = time.time() if now is None else now
    expired = 0
    with _locked(home):
        state = load(home)
        changed = False
        for rec in state["parcels"].values():
            if rec.get("status") in OPEN and rec.get("deadline_ts") and float(rec["deadline_ts"]) < now:
                rec["status"] = "expired"
                rec["updated_at"] = now
                _check_off_item(home, rec.get("list_id"), rec.get("item_id"), now)
                expired += 1
                changed = True
        if changed:
            _save(home, state)
    return expired


#: Words of a "which one" that name no parcel ("I collected the Alza one").
_NOT_NAMES = {"i", "ive", "the", "a", "an", "one", "my", "it", "from", "at", "parcel", "parcels", "package", "packet",
              "csomag", "collected", "picked", "pick", "up", "got", "have", "box", "locker", "and", "of", "on"}


def _names(text: str) -> list[str]:
    return [w for w in places.fold(text).split() if w not in _NOT_NAMES]


def _named(wanted: list[str], rec: dict) -> bool:
    """The words name this parcel: its code, whole ("795591", "795 591"), when they give digits,
    and every other word the start of a word of its courier, item, sender, locker or place ("alza"
    names an AlzaBox parcel)."""
    hay = places.fold(" ".join(str(rec.get(k) or "") for k in ("courier", "display", "sender", "item", "locker", "address"))
                      + f" {(rec.get('place') or {}).get('n', '')}").split()
    codes = {re.sub(r"\D", "", str(rec.get(k) or "")) for k in ("code", "code_display", "auth_code")} - {""}
    digits = "".join(w for w in wanted if w.isdigit())
    words = [w for w in wanted if not w.isdigit()]
    if digits and digits not in codes:
        return False
    return all(any(h.startswith(w) for h in hay) for w in words) and bool(words or digits)


def mark_collected(home: Path, query: str, now: float | None = None) -> int:
    """Marks the open parcels the person names as collected ("I collected the Alza one": `query`
    "Alza"), checks their list items off, and so drops them from every later arrival notice; the
    others stay. Words are matched at the start of the parcel's courier, item, sender, locker or
    place words, or a code whole. How many were marked; none when the words name nothing."""
    now = time.time() if now is None else now
    wanted = _names(query)
    if not wanted:
        return 0
    done = 0
    with _locked(home):
        state = load(home)
        for rec in state["parcels"].values():
            if rec.get("status") not in ("ready", "ready_unpaid", "waiting"):
                continue
            if _named(wanted, rec):
                rec["status"] = "collected"
                rec["collected_at"] = now
                rec["updated_at"] = now
                _check_off_item(home, rec.get("list_id"), rec.get("item_id"), now)
                done += 1
        if done:
            _save(home, state)
    return done


def collected_from_list(home: Path, now: float | None = None) -> int:
    """A parcel whose Parcel pickups item was checked off (`redde_list` 'check', the app, a Do It on
    its card) is collected: a reminder mail for it no longer puts it back (`ingest` leaves a
    collected parcel alone). How many."""
    now = time.time() if now is None else now
    from . import lists
    ticked = {(k.get("id"), i.get("id")) for k in lists.load(home) for i in k.get("items") or [] if i.get("done")}
    if not ticked:
        return 0
    done = 0
    with _locked(home):
        state = load(home)
        for rec in state["parcels"].values():
            if rec.get("status") in ("ready", "ready_unpaid") and (rec.get("list_id"), rec.get("item_id")) in ticked:
                rec["status"] = "collected"
                rec["collected_at"] = rec["updated_at"] = now
                done += 1
        if done:
            _save(home, state)
    return done


def _whole_text(inbox, account, message: dict) -> str:
    """The whole mail, read-only: the sync hands over only its first lines."""
    from . import mail
    mid = str(message.get("id") or "")
    if account.via == "gmail_api":
        import base64
        import email
        import email.policy
        gid = mid.split(":", 2)[-1]
        raw = inbox._gmail(account).fetch("GET", f"messages/{gid}?format=raw")
        msg = email.message_from_bytes(base64.urlsafe_b64decode(raw.get("raw", "") + "=="), policy=email.policy.default)
    else:
        _account_id, folder, ref = inbox.split(mid)
        with inbox._imap(account) as box:
            box.select(folder, readonly=True)
            msg = box.message(int(ref))
    return mail.plain(mail.body_of(msg)[0])


def after_sync(inbox, account, new: list[dict], texts: dict, now: float | None = None) -> int:
    """Hook called from `mail.Inbox.sync` for every newly synced message."""
    now = time.time() if now is None else now
    home = inbox.root
    layouts = engine.load(home)[0]
    handled = 0
    for message in new:
        mid = str(message.get("id") or "")
        preview = texts.get(mid) or message.get("_text") or message.get("snippet") or ""
        try:
            if not engine.is_candidate(layouts, message, preview):
                continue
        except Exception:
            continue
        text = preview
        try:
            whole = _whole_text(inbox, account, message)
            if whole.strip():
                text = whole
        except Exception:
            log.debug("redde-push: reading a courier mail whole failed for %s", mid, exc_info=True)
        try:
            if ingest(home, message, text, now=now, layouts=layouts) is not None:
                handled += 1
        except Exception:
            log.debug("redde-push: parcel ingest failed for %s", mid, exc_info=True)
    return handled


def tend(home: Path, send, call=None, now: float | None = None, repair: bool | None = None) -> dict:
    """From the routines loop: sends queued alerts (`send(title, body) -> bool`), one per new
    layout, at most one per courier per `ALERT_COOLDOWN_S`; then, for drifts already alerted and
    self-repair on, one repair attempt each within the day's caps (`parcelrepair.py`)."""
    now = time.time() if now is None else now
    out = {"alerts": 0, "repairs": []}
    with _locked(home):
        state = load(home)
        pending = list(state.get("outbox") or [])
    sent_keys = []
    for alert in pending:
        drift = (state.get("drift") or {}).get(alert.get("fp") or "") or {}
        if alert.get("kind") == "drift":
            recent = [d for d in (state.get("drift") or {}).values()
                      if d.get("courier") == alert.get("courier") and d.get("alerted_at")
                      and now - float(d["alerted_at"]) < ALERT_COOLDOWN_S]
            if recent:
                sent_keys.append((alert, "covered"))
                continue
        ok = False
        try:
            ok = bool(send(alert["title"], alert["body"]))
        except Exception:
            log.debug("redde-push: a parcel alert didn't go", exc_info=True)
        if ok:
            out["alerts"] += 1
            sent_keys.append((alert, "sent"))
            if drift:
                drift["alerted_at"] = now
    if sent_keys:
        with _locked(home):
            state2 = load(home)
            gone = {(a.get("kind"), a.get("fp"), a.get("at"), a.get("body")) for a, _ in sent_keys}
            state2["outbox"] = [a for a in state2.get("outbox") or []
                                if (a.get("kind"), a.get("fp"), a.get("at"), a.get("body")) not in gone]
            for alert, how in sent_keys:
                entry = (state2.get("drift") or {}).get(alert.get("fp") or "")
                if entry is not None:
                    if how == "sent":
                        entry["alerted_at"] = now
                    entry["alert"] = how
            _save(home, state2)
    if repair is None:
        repair = self_repair_on(load(home))
    if repair:
        from . import parcelrepair
        out["repairs"] = parcelrepair.run(home, send, call=call, now=now)
    return out


# ---- status & commands --------------------------------------------------------------------------

def status(home: Path, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    state = load(home)
    parcels_list = list(state.get("parcels", {}).values())
    ready = [p for p in parcels_list if p.get("status") in OPEN]
    waiting = [p for p in parcels_list if p.get("status") == "waiting"]
    unreadable = [p for p in parcels_list if p.get("status") == "unreadable"]
    return {
        "ready": [{"courier": p.get("courier"), "sender": p.get("sender"), "status": p.get("status"),
                   "place": (p.get("place") or {}).get("n"), "has_code": bool(p.get("code")),
                   "has_auth_code": bool(p.get("auth_code")), "cod": p.get("cod"),
                   "deadline": p.get("deadline_label")} for p in ready],
        "waiting": [{"courier": p.get("courier"), "sender": p.get("sender"), "locker": p.get("locker")} for p in waiting],
        "unreadable": [{"courier": p.get("courier"), "subject": p.get("subject"),
                        "received": _when_words(float(p.get("received") or now))} for p in unreadable],
        "total_tracked": len(parcels_list),
        "self_repair": self_repair_on(state),
    }


def _status_text(home: Path, now: float) -> str:
    from . import parcelrepair
    state = load(home)
    said = status(home, now)
    lines = [f"Parcel pickups: {len(said['ready'])} to pick up, {len(said['waiting'])} on the way, "
             f"{len(said['unreadable'])} unreadable."]
    for p in [p for p in state["parcels"].values() if p.get("status") in OPEN]:
        lines.append(f"- {_texts(p)['item']}")
    for p in [p for p in state["parcels"].values() if p.get("status") == "waiting"]:
        lines.append(f"- on the way: {_display(p)}" + (f" ({p['sender']})" if p.get("sender") else "")
                     + (f" to {p['locker']}" if p.get("locker") else ""))
    for u in said["unreadable"]:
        lines.append(f"- unreadable: a {u['courier']} mail, {u['subject']}, received {u['received']}")
    layouts, problems = engine.load(home)
    override = engine.override_path(home)
    lines.append(f"Mail layouts: {len(layouts['descriptors'])} in use; your override: "
                 + ("none" if not override.exists() else ("in use" if not problems else "partly ignored")) + ".")
    for p in problems:
        lines.append(f"- {p}")
    for entry in (state.get("layout_log") or [])[-5:]:
        lines.append(f"- {_when_words(float(entry.get('at') or now))}: {entry.get('words')}")
    budget = state.get("repair_budget") or {}
    calls = budget.get("calls", 0) if budget.get("day") == parcelrepair.day_of(now) else 0
    lines.append(f"Self-repair: {'on' if self_repair_on(state) else 'off'} "
                 f"(model calls today {calls}/{parcelrepair.DAILY_CALLS}).")
    proposals = parcelrepair.proposals(home)
    if proposals:
        last = proposals[-1]
        lines.append(f"Drafts kept for review (not in use): {len(proposals)}; the last, for {last.get('courier')} mail, "
                     f"failed because {last.get('reason')}. They are in redde-push/parcel_layouts.proposals.json.")
    return "\n".join(lines)


def slash(home: Path, words: list[str]) -> str:
    """`/redde-push parcels [status]`, `parcels test`, `parcels repair on|off`, `parcels collected
    <which>` (fork: one parcel the person says they have, by courier, item, sender or code)."""
    now = time.time()
    verb = (words[:1] or ["status"])[0].lower()
    if verb == "collected":
        which = " ".join(words[1:])
        done = mark_collected(home, which, now)
        return (f"Marked {done} parcel{'s' if done != 1 else ''} collected; the others stay on the arrival notice."
                if done else f"No open parcel matches {which!r}.")
    if verb == "test":
        result = engine.selftest(home)
        return "\n".join(result["lines"])
    if verb == "repair" and words[1:2] and words[1].lower() in ("on", "off"):
        on = words[1].lower() == "on"
        with _locked(home):
            state = load(home)
            state.setdefault("settings", {})["self_repair"] = on
            _save(home, state)
        return f"Self-repair of mail layouts is {'on' if on else 'off'}."
    if verb == "json":
        return "redde-push parcels " + json.dumps(status(home, now), ensure_ascii=False)
    return _status_text(home, now)
