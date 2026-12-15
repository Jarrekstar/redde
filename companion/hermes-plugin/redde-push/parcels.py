"""Parcel pickups from courier mail (fork, 2026-12-15: parcel pickups should reach the person by
themselves, at the right place).

Recognises Hungarian and English courier mails — including forwarded mails — from FOXPOST (A-BOX
and Z-BOX), GLS, Alza/AlzaBox, Packeta, DPD, and MPL:

- **Ready at locker**: extracts courier, item/sender, locker name, address, coordinates (if in the
  mail, else geocoded via `places.pin`), opening code, FOXPOST Z-BOX COD authentication code (kept
  separate and clearly labelled, never shown as the opening code), COD amount, and pickup deadline.
  Creates or updates one place-pinned errand per locker cluster (within `places.RADIUS_M`, so
  lockers in the same retail park share one errand and one arrival notification).
- **Pre-notice / planned delivery** (no opening code): tracked as `waiting`; never creates a
  reminder with a blank code and never invents a code.
- **Collected / delivered** mail (or manual tick-off): marks the parcel collected and ticks off its
  errand item.
- **Expired**: `sweep()` ticks off parcels past their pickup deadline so stale ones never linger.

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
from datetime import date, datetime
from pathlib import Path

from . import places

log = logging.getLogger("redde_push")

FILE = "parcels.json"
LIST_TITLE = "Parcel pickups"
SEEN_KEEP = 500
PARCEL_KEEP = 200

# ---- courier detection --------------------------------------------------------------------------

COURIERS: tuple[tuple[str, re.Pattern], ...] = (
    ("AlzaBox", re.compile(r"\balza\s*box|@alza\.(?:hu|cz|sk|de|at)\b|\balza\.hu\b", re.I)),
    ("FOXPOST", re.compile(r"\bfoxpost|@foxpost\.hu\b|\ba-box", re.I)),
    ("GLS", re.compile(r"\bgls\b|@gls-(?:group|hungary)\.", re.I)),
    ("Packeta", re.compile(r"\bpacketa|\bcsomagk[üu]ld[őo]|@packeta\.|\bz-point", re.I)),
    ("DPD", re.compile(r"\bdpd\b|@dpd\.", re.I)),
    ("MPL", re.compile(r"\bmpl\b|\bmagyar posta|\bpostapont|@posta\.hu\b", re.I)),
)

_PARCELISH = re.compile(
    r"\b(?:csomag|automata|csomagautomata|csomagpont|foxpost|alzabox|alza\s*box|gls\b|packeta|"
    r"z-?box|a-?box|dpd\b|mpl\b|postapont|nyit[óo]\s*k[óo]d|[áa]tv[ée]teli\s*k[óo]d|hiteles[íi]t[őo]\s*k[óo]d|"
    r"ut[áa]nv[ée]t|parcel|locker|pickup\s*code|opening\s*code)",
    re.I,
)

# ---- status classification ----------------------------------------------------------------------

_COLLECTED = re.compile(
    r"\b(?:sikeresen\s+[áa]tvett(?:ed|e|\w*)|csomag(?:od|j[áa]t)?\s+[áa]tvett(?:ed|e)|"
    r"[áa]tv[ée]tel\s+megt[öo]rt[ée]nt|k[öo]sz[öo]nj[üu]k,\s*hogy\s+[áa]tvetted|"
    r"sikeres\s+k[ée]zbes[íi]t[ée]s|sikeresen\s+k[ée]zbes[íi]tett[üu]k|"
    r"[áa]tv[ée]ve\b|k[ée]zbes[íi]tve\b|"
    r"has\s+been\s+(?:delivered|collected|picked\s+up)|parcel\s+(?:collected|picked\s+up|delivered)|"
    r"successfully\s+(?:collected|picked\s+up|delivered))\b",
    re.I,
)
_NOT_COLLECTED = re.compile(
    r"\b(?:[áa]tvehet[őo]|[áa]tv[ée]telre\s+v[áa]r|k[ée]zbes[íi]t[ée]s\s+v[áa]rhat[óo]|"
    r"tervezett\s+k[ée]zbes[íi]t[ée]s|delivery\s+planned|ready\s+for\s+(?:pickup|collection))\b",
    re.I,
)
_WAITING = re.compile(
    r"\b(?:el[őo][ée]rtes[íi]t[őo]|el[őo][ée]rtes[íi]t[ée]s|m[ée]g\s+nem\s+adta\s+[áa]t|"
    r"adatai?\s+meg[ée]rkeztek|felad[áa]s\s+alatt|sz[áa]ll[íi]t[áa]s\s+alatt|"
    r"k[ée]zbes[íi]t[ée]s\s+v[áa]rhat[óo]|tervezett\s+k[ée]zbes[íi]t[ée]s|"
    r"delivery\s+planned|pre-?notice|not\s+yet\s+handed\s+over|handed\s+over\s+to|"
    r"on\s+its\s+way|[úu]ton\s+van|hamarosan\s+[ée]rkezik)\b",
    re.I,
)
_READY = re.compile(
    r"\b(?:meg[ée]rkezett|[áa]tvehet[őo]|[áa]tv[ée]telre\s+v[áa]r|behelyezt[üu]k|elhelyezt[üu]k|"
    r"v[áa]r\s+r[áa]d|ready\s+for\s+(?:pickup|collection)|arrived\s+at|"
    r"nyit[óo]\s*k[óo]d|[áa]tv[ée]teli\s*k[óo]d|hiteles[íi]t[őo]\s*k[óo]d|"
    r"opening\s*code|pickup\s*code)\b",
    re.I,
)

# ---- field extraction ---------------------------------------------------------------------------

_AUTH_CODE = re.compile(
    r"(?:hiteles[íi]t[őo]\s*k[óo]d(?:od|ja)?|fizet[ée]si\s*(?:hiteles[íi]t[őo]\s*)?k[óo]d|"
    r"authentication\s*code|auth\s*code)\s*[:=\-–]?\s*\*{0,2}\s*([A-Z0-9]{4,12})\b",
    re.I,
)
_OPEN_CODE = re.compile(
    r"(?:nyit[óo]\s*k[óo]d(?:od|ja)?|[áa]tv[ée]teli\s*k[óo]d(?:od|ja)?|rekesznyit[óo]\s*k[óo]d|"
    r"opening\s*code|pickup\s*code|collection\s*code|pin\s*(?:k[óo]d|code))\s*[:=\-–]?\s*\*{0,2}\s*([A-Z0-9]{4,12})\b",
    re.I,
)
_COD = re.compile(
    r"(?:ut[áa]nv[ée]t(?:eli\s*[öo]sszeg)?|fizetend[őo](?:\s*[öo]sszeg)?|cash\s*on\s*delivery|\bcod\b)"
    r"\s*[:=\-–]?\s*(\d{1,3}(?:[\s.,]\d{3})+|\d{2,6})(?:\s*(?:[.,]\d{2}))?\s*(Ft|HUF|EUR|€)",
    re.I,
)
_COD_REV = re.compile(
    r"(\d{1,3}(?:[\s.,]\d{3})+|\d{2,6})\s*(Ft|HUF|EUR|€)\s*(?:ut[áa]nv[ée]t|fizetend[őo])",
    re.I,
)
_TRACKING = re.compile(
    r"(?:csomagsz[áa]m|k[üu]ldem[ée]ny(?:sz[áa]m|\s*azonos[íi]t[óo])|rendel[ée]s(?:sz[áa]m|\s*azonos[íi]t[óo])|"
    r"tracking(?:\s*(?:number|no\.?|id|#))?|parcel\s*(?:number|no\.?|id|#)|order\s*(?:number|no\.?|#))"
    r"\s*[:=#\-]?\s*([A-Z0-9][A-Z0-9_-]{5,24})\b",
    re.I,
)
_LOCKER_LABEL = re.compile(
    r"(?:csomagautomata|automata|[áa]tv[ée]teli\s*pont|helysz[íi]n|box\s*neve|locker|pickup\s*point)"
    r"\s*[:\-–]\s*([^\n]{3,90})",
    re.I,
)
_LOCKER_INLINE = re.compile(
    r"\b((?:AlzaBox|FOXPOST\s+[AZ]-BOX|GLS\s+(?:Csomag)?Automata|GLS\s+CsomagPont|"
    r"Packeta\s+Z-?BOX|DPD\s+Pickup|MPL\s+Csomagautomata)[^\n,;]{0,60})",
    re.I,
)
_ADDRESS_LABEL = re.compile(
    r"(?:c[íi]m(?:e)?|address|automata\s*c[íi]me)\s*[:\-–]\s*([^\n]{5,120})",
    re.I,
)
_HU_ADDRESS = re.compile(
    r"\b(\d{4}\s+[A-ZÁÉÍÓÖŐÚÜŰ][a-záéíóöőúüű.-]+(?:\s+[A-ZÁÉÍÓÖŐÚÜŰ][a-záéíóöőúüű.-]+)?,?\s+"
    r"[A-ZÁÉÍÓÖŐÚÜŰa-záéíóöőúüű0-9.\- ]{3,60}?(?:[úu]t(?:ca|ja)?|t[ée]r|k[öo]r[úu]t|s[ée]t[áa]ny|fasor|d[űu]l[őo])"
    r"\s*\d+[A-Za-z0-9/\-–.]*)",
)
_SENDER_LABEL = re.compile(
    r"(?:felad[óo]|webshop|bolt|keresked[őo]|elad[óo]|sender|shop|from\s+shop)\s*[:\-–]\s*([^\n<]{2,60})",
    re.I,
)
_COORDS = (
    re.compile(r"[?&](?:q|ll|destination|query)=(-?\d{1,2}\.\d{3,8})[,%2C\s]+(-?\d{1,3}\.\d{3,8})", re.I),
    re.compile(r"@(-?\d{1,2}\.\d{3,8}),(-?\d{1,3}\.\d{3,8})\b"),
    re.compile(r"\blat(?:itude)?\s*[:=]\s*(-?\d{1,2}\.\d{3,8})[^\n]{0,20}\blon(?:gitude|g)?\s*[:=]\s*(-?\d{1,3}\.\d{3,8})", re.I),
)
_DEADLINE_CUE = re.compile(
    r"(?:hat[áa]rid[őo]|eddig\s*(?:vehet[őo]\s*[áa]t|[áa]tvehet[őo])|[áa]tvehet[őo]\s*(?:eddig|legk[ée]s[őo]bb)?|"
    r"t[áa]rol[áa]si\s*id[őo]|meg[őo]rz[ée]si\s*id[őo]|legk[ée]s[őo]bb|"
    r"pickup\s*(?:by|until|deadline)|collect\s*(?:by|until)|stored\s*until|deadline|until)",
    re.I,
)
_MONTHS = {
    "jan": 1, "januar": 1, "january": 1,
    "feb": 2, "februar": 2, "february": 2,
    "mar": 3, "marcius": 3, "march": 3,
    "apr": 4, "aprilis": 4, "april": 4,
    "maj": 5, "majus": 5, "may": 5,
    "jun": 6, "junius": 6, "june": 6,
    "jul": 7, "julius": 7, "july": 7,
    "aug": 8, "augusztus": 8, "august": 8,
    "szept": 9, "sep": 9, "szeptember": 9, "september": 9,
    "okt": 10, "oct": 10, "oktober": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}
_DATE_YMD = re.compile(r"(20\d{2})\s*[.\-/]\s*(\d{1,2})\s*[.\-/]\s*(\d{1,2})\.?(?:\s+(\d{1,2}):(\d{2}))?")
_DATE_MD = re.compile(r"\b(\d{1,2})\.\s*(\d{1,2})\.(?:\s+(\d{1,2}):(\d{2}))?")
_DATE_MONTH = re.compile(
    r"\b(?:(20\d{2})\.?\s+)?([A-Za-zÁÉÍÓÖŐÚÜŰáéíóöőúüű]{3,12})\.?\s+(\d{1,2})\.?(?:\s+(\d{1,2}):(\d{2}))?"
    r"|\b(\d{1,2})\.?\s+([A-Za-zÁÉÍÓÖŐÚÜŰáéíóöőúüű]{3,12})\.?(?:\s+(20\d{2}))?(?:\s+(\d{1,2}):(\d{2}))?"
)
_FWD_PREFIX = re.compile(r"^(?:(?:re|fwd?|fw|tov[áa]bb[íi]t[áa]s)\s*:\s*)+", re.I)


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
            kept.setdefault("parcels", {})
            kept.setdefault("seen_mails", [])
            return kept
    except Exception:
        pass
    return {"parcels": {}, "seen_mails": []}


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
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


# ---- parsing ------------------------------------------------------------------------------------

def detect_courier(message: dict, text: str) -> str | None:
    """Returns canonical courier name (AlzaBox, FOXPOST, GLS, Packeta, DPD, MPL) or None."""
    subject = str(message.get("subject") or "")
    sender = f"{message.get('from') or ''} {message.get('address') or ''}"
    combined = f"{sender}\n{subject}\n{(text or '')[:3000]}"
    if not _PARCELISH.search(combined):
        return None
    for name, pattern in COURIERS:
        if pattern.search(sender) or pattern.search(subject):
            return name
    for name, pattern in COURIERS:
        if pattern.search((text or "")[:3000]):
            return name
    return None


def _clean_code(value: str | None) -> str | None:
    if not value:
        return None
    code = value.strip().strip("*_`.,;:")
    # Must contain at least one digit and not be a plain year or generic word.
    if not any(ch.isdigit() for ch in code) or len(code) < 4 or len(code) > 12:
        return None
    if re.fullmatch(r"20\d{2}", code):
        return None
    return code


def _extract_cod(text: str) -> str | None:
    m = _COD.search(text) or _COD_REV.search(text)
    if not m:
        return None
    amount = " ".join(m.group(1).split())
    currency = m.group(2)
    currency = "Ft" if currency.lower() == "ft" else currency.upper()
    return f"{amount} {currency}"


def _extract_coords(text: str) -> tuple[float, float] | None:
    for pattern in _COORDS:
        m = pattern.search(text or "")
        if m:
            try:
                lat, lon = float(m.group(1)), float(m.group(2))
            except ValueError:
                continue
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                return lat, lon
    return None


def _parse_deadline(text: str, ref_ts: float) -> tuple[str | None, float | None, str | None]:
    """Parses a pickup deadline near a deadline keyword: (iso, timestamp, short label)."""
    ref = datetime.fromtimestamp(ref_ts)
    for cue in _DEADLINE_CUE.finditer(text or ""):
        window = (text or "")[cue.start(): cue.end() + 100]
        dt = None
        m = _DATE_YMD.search(window)
        if m:
            try:
                y, mo, dy = int(m.group(1)), int(m.group(2)), int(m.group(3))
                hr = int(m.group(4)) if m.group(4) else 23
                mn = int(m.group(5)) if m.group(5) else 59
                dt = datetime(y, mo, dy, hr, mn)
            except ValueError:
                dt = None
        if dt is None:
            m = _DATE_MONTH.search(window)
            if m:
                if m.group(2):
                    y = int(m.group(1)) if m.group(1) else ref.year
                    mo = _MONTHS.get(places.fold(m.group(2)))
                    dy = int(m.group(3))
                    hr = int(m.group(4)) if m.group(4) else 23
                    mn = int(m.group(5)) if m.group(5) else 59
                else:
                    dy = int(m.group(6))
                    mo = _MONTHS.get(places.fold(m.group(7)))
                    y = int(m.group(8)) if m.group(8) else ref.year
                    hr = int(m.group(9)) if m.group(9) else 23
                    mn = int(m.group(10)) if m.group(10) else 59
                if mo:
                    try:
                        dt = datetime(y, mo, dy, hr, mn)
                        if dt.date() < date(ref.year, ref.month, ref.day) and not (m.group(1) or m.group(8)):
                            # Year wrap (e.g. Dec -> Jan)
                            if ref.month == 12 and mo == 1:
                                dt = dt.replace(year=ref.year + 1)
                    except ValueError:
                        dt = None
        if dt is None:
            m = _DATE_MD.search(window)
            if m:
                try:
                    mo, dy = int(m.group(1)), int(m.group(2))
                    hr = int(m.group(3)) if m.group(3) else 23
                    mn = int(m.group(4)) if m.group(4) else 59
                    if 1 <= mo <= 12 and 1 <= dy <= 31:
                        y = ref.year + 1 if ref.month == 12 and mo == 1 else ref.year
                        dt = datetime(y, mo, dy, hr, mn)
                except ValueError:
                    dt = None
        if dt is not None:
            label = dt.strftime("%b %d") + (f" {dt.strftime('%H:%M')}" if (dt.hour, dt.minute) != (23, 59) else "")
            return dt.isoformat(timespec="minutes"), dt.timestamp(), label
    return None, None, None


def _extract_locker(text: str, subject: str) -> str | None:
    for source in (text, subject):
        m = _LOCKER_LABEL.search(source or "")
        if m:
            found = " ".join(m.group(1).split()).strip(" .,-–")
            if found:
                return found[:90]
    for source in (subject, text):
        m = _LOCKER_INLINE.search(source or "")
        if m:
            found = " ".join(m.group(1).split()).strip(" .,-–")
            if found:
                return found[:90]
    return None


def _extract_address(text: str) -> str | None:
    m = _ADDRESS_LABEL.search(text or "")
    if m:
        found = " ".join(m.group(1).split()).strip(" .,;")
        if found:
            return found[:120]
    m = _HU_ADDRESS.search(text or "")
    if m:
        return " ".join(m.group(1).split()).strip(" .,;")[:120]
    return None


def _extract_sender(message: dict, text: str, courier: str) -> str | None:
    # Look for explicit shop/sender label in body (avoiding forwarded person headers).
    for m in _SENDER_LABEL.finditer(text or ""):
        cand = " ".join(m.group(1).split()).strip(" .,-–\"'")
        if not cand or "@" in cand:
            continue
        low = places.fold(cand)
        if any(w in low for w in ("foxpost", "gls", "packeta", "dpd", "mpl", "magyar posta", "kriszti")):
            continue
        return cand[:60]
    if courier == "AlzaBox":
        return "Alza"
    # Check subject for shop name like "Muziker"
    subj = _FWD_PREFIX.sub("", str(message.get("subject") or "")).strip()
    m = re.search(r"\b(?:from|felad[óo]:?)\s+([A-ZÁÉÍÓÖŐÚÜŰ][\wáéíóöőúüű.&'-]{2,30})", subj, re.I)
    if m:
        return m.group(1).strip()
    return None


def parse(message: dict, text: str, now: float | None = None) -> dict | None:
    """Parses one email into a structured parcel event, or None if not a courier parcel mail.
    Never invents an opening code; keeps Z-BOX auth_code separate from opening code."""
    now = time.time() if now is None else now
    courier = detect_courier(message, text)
    if not courier:
        return None
    subject = str(message.get("subject") or "")
    body = str(text or "")
    full = f"{subject}\n{body}"
    when = float(message.get("date") or now)

    auth_match = _AUTH_CODE.search(full)
    auth_code = _clean_code(auth_match.group(1)) if auth_match else None
    open_code = None
    for m in _OPEN_CODE.finditer(full):
        cand = _clean_code(m.group(1))
        if cand and cand != auth_code:
            open_code = cand
            break
    # Note: if the email explicitly labels a code as BOTH opening code and nothing else, open_code wins;
    # auth_code is NEVER copied into open_code.

    cod = _extract_cod(full)
    tracking_m = _TRACKING.search(full)
    tracking = tracking_m.group(1).strip() if tracking_m else None
    locker = _extract_locker(body, subject)
    address = _extract_address(body)
    coords = _extract_coords(body)
    deadline_iso, deadline_ts, deadline_label = _parse_deadline(full, when)
    sender = _extract_sender(message, body, courier)
    is_zbox = bool(re.search(r"\bz-?box\b", full, re.I))

    # Classify status
    if _COLLECTED.search(full) and not _NOT_COLLECTED.search(full) and not open_code and not auth_code:
        status = "collected"
    elif open_code or (auth_code and (is_zbox or courier in ("FOXPOST", "Packeta"))):
        status = "ready"
    elif _WAITING.search(full) or _READY.search(full):
        # No opening code found -> track as waiting, NEVER create a reminder with a blank code.
        status = "waiting"
    else:
        return None

    return {
        "courier": courier,
        "zbox": is_zbox,
        "status": status,
        "sender": sender,
        "locker": locker,
        "address": address,
        "lat": coords[0] if coords else None,
        "lon": coords[1] if coords else None,
        "code": open_code,
        "auth_code": auth_code,
        "cod": cod,
        "deadline": deadline_iso,
        "deadline_ts": deadline_ts,
        "deadline_label": deadline_label,
        "tracking": tracking,
        "mail_id": str(message.get("id") or ""),
        "subject": _FWD_PREFIX.sub("", subject).strip()[:120],
        "date": when,
    }


# ---- place consolidation & list sync ------------------------------------------------------------

def _place_name(parsed: dict) -> str:
    """Clean human-readable place name for the locker / retail park."""
    locker = str(parsed.get("locker") or "").strip()
    address = str(parsed.get("address") or "").strip()
    if address:
        # If the locker name mentions a landmark (e.g. Tesco) not in the address, prefix it.
        landmark = re.search(r"\b(Tesco|Auchan|Aldi|Lidl|Spar|Interspar|Penny|OBI|IKEA|Decathlon|MOL|OMV|Shell|Rossmann|DM)\b",
                             locker, re.I)
        if landmark and landmark.group(1).lower() not in address.lower():
            return f"{landmark.group(1)}, {address}"[:80]
        return address[:80]
    return locker[:80]


def _address_tokens(text: str) -> set[str]:
    """Significant words of a street address / place for matching nearby lockers."""
    stop = {"ut", "utca", "ter", "korut", "setany", "hu", "hungary", "magyarorszag", "box", "abox",
            "zbox", "automata", "csomagautomata", "csomagpont", "alzabox", "foxpost", "gls",
            "packeta", "dpd", "mpl", "pickup", "locker"}
    return {w for w in places.fold(text).split() if len(w) >= 2 and w not in stop}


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

    # Candidate existing places from open errands and active parcels.
    candidates: list[dict] = [e["place"] for e in places.errands(home) if isinstance(e.get("place"), dict)]
    for p in existing_parcels.values():
        if p.get("status") == "ready" and isinstance(p.get("place"), dict) and p["place"].get("n"):
            candidates.append(p["place"])

    my_tokens = _address_tokens(f"{pinned.get('n', '')} {pinned.get('a', '')} {parsed.get('locker', '')} {parsed.get('address', '')}")
    for cand in candidates:
        if pinned.get("lat") is not None and cand.get("lat") is not None:
            if places.distance_m(float(pinned["lat"]), float(pinned["lon"]), float(cand["lat"]), float(cand["lon"])) <= places.RADIUS_M:
                return dict(cand)
        cand_tokens = _address_tokens(f"{cand.get('n', '')} {cand.get('a', '')}")
        # Same street + town (at least 3 shared meaningful tokens, or same postal code + street word)
        shared = my_tokens & cand_tokens
        if len(shared) >= 3:
            return dict(cand)
    return pinned


def _format_item(parcel: dict) -> str:
    """Self-contained, human-readable item text without internal IDs."""
    courier = parcel.get("courier") or "Parcel"
    if parcel.get("zbox") and "z-box" not in courier.lower():
        courier = f"{courier} Z-BOX"
    parts = [courier]
    if parcel.get("sender") and parcel["sender"].lower() not in courier.lower():
        parts[0] = f"{courier} ({parcel['sender']})"
    if parcel.get("code"):
        code_part = f"code {parcel['code']}"
        if parcel.get("auth_code"):
            code_part += f" (auth {parcel['auth_code']})"
        parts.append(code_part)
    elif parcel.get("auth_code"):
        parts.append(f"auth code {parcel['auth_code']} (pay first, opening code follows)")
    if parcel.get("cod"):
        parts.append(f"COD {parcel['cod']}")
    if parcel.get("deadline_label"):
        parts.append(f"by {parcel['deadline_label']}")
    return " · ".join(parts)[:200]


def _parcel_key(parsed: dict) -> str:
    if parsed.get("tracking"):
        return f"{parsed['courier'].lower()}:{places.fold(parsed['tracking'])}"
    if parsed.get("code"):
        return f"{parsed['courier'].lower()}:code:{parsed['code']}"
    if parsed.get("auth_code"):
        return f"{parsed['courier'].lower()}:auth:{parsed['auth_code']}"
    basis = f"{parsed['courier']}|{parsed.get('sender') or ''}|{parsed.get('locker') or ''}|{parsed.get('address') or ''}"
    return f"{parsed['courier'].lower()}:{hashlib.sha1(places.fold(basis).encode()).hexdigest()[:10]}"


def _find_match(parcels_map: dict, parsed: dict) -> tuple[str | None, dict | None]:
    """Finds an existing parcel record for updates (waiting -> ready, Z-BOX auth -> opening code, or collected)."""
    direct = _parcel_key(parsed)
    if direct in parcels_map:
        return direct, parcels_map[direct]
    courier = parsed["courier"]
    tracking = places.fold(parsed.get("tracking") or "")
    for key, rec in parcels_map.items():
        if rec.get("courier") != courier:
            continue
        if tracking and places.fold(rec.get("tracking") or "") == tracking:
            return key, rec
    # Match by same opening code or auth code for the same courier
    for key, rec in parcels_map.items():
        if rec.get("courier") != courier:
            continue
        if parsed.get("code") and rec.get("code") == parsed["code"]:
            return key, rec
        if parsed.get("auth_code") and rec.get("auth_code") == parsed["auth_code"]:
            return key, rec
    # For collected mail or Z-BOX opening-code follow-up without tracking: match the only open parcel for that courier (+ sender/locker)
    open_same = [(k, r) for k, r in parcels_map.items()
                 if r.get("courier") == courier and r.get("status") in ("ready", "waiting")]
    if len(open_same) == 1:
        only_k, only_r = open_same[0]
        if parsed["status"] == "collected":
            return only_k, only_r
        if parsed["status"] == "ready" and only_r.get("status") == "waiting":
            return only_k, only_r
        if parsed["status"] == "ready" and only_r.get("auth_code") and not only_r.get("code") and parsed.get("code"):
            return only_k, only_r
    return None, None


def _upsert_list_item(home: Path, parcel: dict, now: float) -> tuple[str, str]:
    """Creates or updates the parcel's errand item on Redde's Parcel pickups list. Returns (list_id, item_id)."""
    from . import lists
    text = _format_item(parcel)
    place = parcel["place"]
    meta = {k: parcel.get(k) for k in ("courier", "sender", "locker", "code", "auth_code", "cod", "deadline_label", "deadline_ts")
            if parcel.get(k) is not None}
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


# ---- public API ---------------------------------------------------------------------------------

def ingest(home: Path, message: dict, text: str, now: float | None = None, get=None) -> dict | None:
    """Processes one email. Idempotent on replay: never duplicates items, never invents codes.
    Returns the updated parcel record, or None if the email isn't a courier parcel mail."""
    now = time.time() if now is None else now
    parsed = parse(message, text, now=now)
    if parsed is None:
        return None
    mail_id = parsed.get("mail_id") or ""
    with _locked(home):
        state = load(home)
        parcels_map = state["parcels"]
        key, existing = _find_match(parcels_map, parsed)
        if key is None:
            key = _parcel_key(parsed)
        if parsed["status"] == "collected":
            if existing is not None:
                existing["status"] = "collected"
                existing["collected_at"] = now
                existing["updated_at"] = now
                _check_off_item(home, existing.get("list_id"), existing.get("item_id"), now)
                if mail_id and mail_id not in state["seen_mails"]:
                    state["seen_mails"].append(mail_id)
                _save(home, state)
                return dict(existing)
            return None
        record = dict(existing or {})
        record["key"] = key
        record["courier"] = parsed["courier"]
        if parsed.get("zbox"):
            record["zbox"] = True
        for field in ("sender", "locker", "address", "cod", "deadline", "deadline_ts", "deadline_label", "tracking"):
            if parsed.get(field):
                record[field] = parsed[field]
        # Keep auth_code and opening code strictly separate; never overwrite opening code with auth_code.
        if parsed.get("auth_code"):
            record["auth_code"] = parsed["auth_code"]
        if parsed.get("code"):
            record["code"] = parsed["code"]
        record["updated_at"] = now
        if parsed["status"] == "ready":
            # Skip already-expired parcels from old mail replays
            if record.get("deadline_ts") and float(record["deadline_ts"]) < now:
                record["status"] = "expired"
                if existing and existing.get("item_id"):
                    _check_off_item(home, existing.get("list_id"), existing.get("item_id"), now)
            else:
                record["status"] = "ready"
                if not record.get("place") or (parsed.get("lat") is not None and record["place"].get("lat") is None):
                    record["place"] = _consolidate_place(home, parsed, parcels_map, get=get)
                list_id, item_id = _upsert_list_item(home, record, now)
                record["list_id"], record["item_id"] = list_id, item_id
        else:
            # Waiting: only set waiting if not already ready/collected
            if record.get("status") not in ("ready", "collected"):
                record["status"] = "waiting"
        parcels_map[key] = record
        if mail_id and mail_id not in state["seen_mails"]:
            state["seen_mails"].append(mail_id)
        _save(home, state)
        return dict(record)


def sweep(home: Path, now: float | None = None) -> int:
    """Checks off any ready parcel whose pickup deadline has passed so expired ones never linger."""
    now = time.time() if now is None else now
    expired = 0
    with _locked(home):
        state = load(home)
        changed = False
        for rec in state["parcels"].values():
            if rec.get("status") == "ready" and rec.get("deadline_ts") and float(rec["deadline_ts"]) < now:
                rec["status"] = "expired"
                rec["updated_at"] = now
                _check_off_item(home, rec.get("list_id"), rec.get("item_id"), now)
                expired += 1
                changed = True
        if changed:
            _save(home, state)
    return expired


def mark_collected(home: Path, query: str, now: float | None = None) -> int:
    """Marks matching open parcels as collected (e.g. when the user says they picked them up)."""
    now = time.time() if now is None else now
    wanted = set(places.fold(query).split())
    if not wanted:
        return 0
    done = 0
    with _locked(home):
        state = load(home)
        for rec in state["parcels"].values():
            if rec.get("status") not in ("ready", "waiting"):
                continue
            hay = set(places.fold(
                f"{rec.get('courier', '')} {rec.get('sender', '')} {rec.get('locker', '')} "
                f"{(rec.get('place') or {}).get('n', '')} {rec.get('address', '')}"
            ).split())
            if wanted <= hay:
                rec["status"] = "collected"
                rec["collected_at"] = now
                rec["updated_at"] = now
                _check_off_item(home, rec.get("list_id"), rec.get("item_id"), now)
                done += 1
        if done:
            _save(home, state)
    return done


def after_sync(inbox, account, new: list[dict], texts: dict, now: float | None = None) -> int:
    """Hook called from `mail.Inbox.sync` for every newly synced message."""
    now = time.time() if now is None else now
    home = inbox.root
    handled = 0
    for message in new:
        mid = str(message.get("id") or "")
        text = texts.get(mid) or message.get("_text") or message.get("snippet") or ""
        if detect_courier(message, text) is None:
            continue
        # For Gmail API messages where only snippet was fetched, fetch raw text read-only.
        if not texts.get(mid) and account.via == "gmail_api":
            try:
                from . import followthrough
                full = followthrough._gmail_text(inbox, account, message)
                if full:
                    text = full
            except Exception:
                pass
        try:
            if ingest(home, message, text, now=now) is not None:
                handled += 1
        except Exception:
            log.debug("redde-push: parcel ingest failed for %s", mid, exc_info=True)
    return handled


def status(home: Path, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    parcels_list = list(load(home).get("parcels", {}).values())
    ready = [p for p in parcels_list if p.get("status") == "ready"]
    waiting = [p for p in parcels_list if p.get("status") == "waiting"]
    return {
        "ready": [{"courier": p.get("courier"), "sender": p.get("sender"),
                   "place": (p.get("place") or {}).get("n"), "has_code": bool(p.get("code")),
                   "has_auth_code": bool(p.get("auth_code")), "cod": p.get("cod"),
                   "deadline": p.get("deadline_label")} for p in ready],
        "waiting": [{"courier": p.get("courier"), "sender": p.get("sender"),
                     "locker": p.get("locker")} for p in waiting],
        "total_tracked": len(parcels_list),
    }


def slash(home: Path, words: list[str]) -> str:
    return "redde-push parcels " + json.dumps(status(home), ensure_ascii=False)
