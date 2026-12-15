"""Places (fork, from Mr. Frog's location fusion, area history and place errands; incident
2026-12-13, "Spar": an errand tied to a shop must reach the person when they are really there).

Redde's own Places are circles the person draws in the app; crossing one sends "arrived at …" to a
bot. Nothing here replaces that. What this adds, all on the server, with no app change:

- **Where they are**, fused from every source the household already has: Home Assistant's person
  and each of its trackers (the HA companion app, Life360 through HA's Life360 integration), and
  the car (`car.py` offers fixes). The most precise fresh fix wins (Frog's fusion: fixes older than
  5 min moving / 30 min still, or rougher than 500 m, are dropped).
- **A fresh fix on demand**: HA's companion app is asked (`request_location_update`), at most once
  every 75 s and 12 times an hour.
- **Errands**: a list item with a place ("milk at Spar", `redde_errand`, which keeps it on the
  person's own Redde list) is an errand. Saved, it is checked against where they are right now (asking for a fresh fix when that
  can't tell). Verified there (two good fixes 60 s apart, accurate to 50 m, within 150 m; or
  Redde's own Places arrival at a place of that name), the open items come as one card, marked
  "now": they asked for it, so the gate never holds it.
- **"I'm at Spar"** (`redde_errand` 'here'): the open errands for it, and no arrival card this visit.
- **Area history**: the town they're in, sampled hourly (OpenStreetMap's reverse lookup), kept 400
  days; `towns` gives the ones they spend their days in, for recipes (`recipes.py`) to search.

Kept in the main home's `redde-push/places.json`. Nothing to set up beyond what the person's bots
already reach: HASS_URL / HASS_TOKEN (or HA_URL / HA_TOKEN) in any profile's .env; HASS_PERSON
names their person entity when HA has more than one.

**Life360** (2026-12-15): the owner's Life360 tracker is read even when HA doesn't attach it to their
person: HASS_LIFE360 (an entity id, any profile's .env), else the one `device_tracker.life360_*` whose
name is the owner's (accents, case and word order aside; a one-word name, "Zoltan", as one whole word
of the tracker's, "Zoltan Patyi", when only one tracker has it and no other person is called it).
Never one attached to another person, nor one that looks like another person's and not the owner's,
even when HASS_LIFE360 names it. More than one, or none clearly theirs: no guess, a problem in
`/redde-push places` naming HASS_LIFE360.
Its fix time is Life360's own `last_seen` (else `last_reported`, else `last_updated`), its `speed`
km/h on a metric HA (the integration converts Life360's mph; mph on an imperial one), and `driving`
counts as moving. Its `address` is never kept.

**A phone that stopped** reports little or nothing: it has nothing new to say. So:
- a NEW arrival is "there" from two good fixes 60 s apart (as before), or from a moving-then-stopped
  sequence of one provider: a fix at most 120 s old, accurate to 50 m, its circle within 150 m,
  speed at most 1 m/s, after a moving fix of the same provider in the 10 minutes before it. The card
  then comes on the next pass (the loop reads HA every 60 s);
- `presence()` never says "there" from a fix older than 120 s, and never "away" from an old one: a
  quiet phone is "unknown", not gone;
- `where()` says "not moving since …" (`settled`) when the newest fix was stationary and its provider
  is still answering (HA read it in the last 5 min, not unavailable), up to 12 h: a description, never
  "there" (`known` stays False).
How often each provider's fix actually changes, moving and still, is counted (`measured` in
`/redde-push places`) to check this against the real phones.

**Approach notice** (2026-12-15, the owner: "send it each time I get near; if I just pass, I dismiss
it"): an errand place's open items also come when a fresh fix of the owner's own tracker (at most
120 s old, accurate to 100 m: `APPROACH_FIX_AGE_S`, `APPROACH_ACCURACY_M`) is within `APPROACH_M`
(400 m) of the pin, counting its accuracy in his favour (distance minus accuracy). No stop, no
dwell, no direction: a drive-past counts. (The notice says no distance: see "How the notice looks".)
- One notice a pass: any notice (approach, stopped or there) disarms the place; it re-arms once a
  fix of his tracker observed after the notice is more than `REARM_M` (600 m) from the pin, and two
  notices for one place are at least `COOLDOWN_S` (15 min) apart. So an approach notice at 380 m and
  the stop at 40 m a minute later are ONE notice; staying there never repeats. (This replaces the
  4 h `CARD_AGAIN_S` while the approach notice is on.) "I'm at Spar" disarms it the same way.
- Only his own trackers (`ha:device_tracker.*` read by `ha_read`, so never another person's): not
  HA's person entity (it repeats a tracker under its own time), not the car (anyone may drive it).
- Within `LOCATE_NEAR_M` (1 km) and moving, while armed, the phone is asked for a fresh fix
  (`locate`, same rate limits); that widens nothing that is notified.
- Parcel items whose pickup deadline has passed are not offered (even before `parcels.sweep`).
- Off: REDDE_PLACE_APPROACH=off (the process environment or any profile's .env) brings back the
  old rule exactly: stopped or there only, again after 4 h.
`/redde-push places` shows, per errand place, armed or disarmed, the last notice and why.

**How the notice looks** (2026-12-15, the owner's first real run: a tap opened the chat list, and the
card read like a data log): `look` sends it as a briefing-style note (`arrive`: `k` "routine", `x`
"brief", `i` "place-arrival", `p` "default", no bot or run session), which Redde opens whole on a tap
(its `Notifier.route`, `task == "brief"`), and keeps under one job (Drawer Only / Don't Show work on
it). Short and warm (`notice_for`): "📦 2 parcels waiting at Tesco" with a line per parcel ("Alza
locker: 795 591"), "📦 Your FOXPOST parcel is waiting at Tesco" / "Code: 222581511", "🛒 At Spar" /
"milk, eggs" (Near on approach). Said only when there is something to pay (a pay-first parcel's
amount and its payment code, named as not the opening code; cash on delivery) or the pickup ends
within 24 h ("due today", "due tomorrow"); never the sender, the locker, the distance, "paid". The
check-off cards (`cards_for`, Do It ticks the item off) go beside it as an ideas note marked quiet
(`z` "drawer"): one buzz a visit.

**In Mr. Frog's chat** (2026-12-15, "push plus cards", default): the above only with
REDDE_ARRIVAL_BOTCHAT=off. Otherwise `arrive` hands the notice to botchat.py: ONE notification,
Mr. Frog's, sent at once, whose tap opens his Bot Chat; a hidden prompt then has him post one
Collected / Later card per parcel there, best effort, never holding the notification; the title
says the place's everyday name ("Tesco"). Visits, the cooldown and
the triggers above are unchanged: `arrive` still says only whether the notification went.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from statistics import median

from . import envs

log = logging.getLogger("redde_push")
_lock_state = threading.local()

FILE = "places.json"
UA = "redde-push-fork/1 (personal Hermes plugin)"

# Fusion (Frog's connectors/location.py).
MAX_ACCURACY_M = 500.0
MAX_AGE_MOVING_S = 300.0
MAX_AGE_STILL_S = 1800.0
# Presence (Frog v3.1 P2 / P2e numbers).
RADIUS_M = 150.0
THERE_FIX_AGE_S = 120.0
THERE_ACCURACY_M = 50.0
DWELL_S = 60.0
VISIT_NEAR_M = 400.0
VISIT_GAP_S = 300.0
VERIFIED_S = 600.0
LOCATE_EVERY_S = 75.0
LOCATES_PER_HOUR = 12
HERE_QUIET_S = 7200.0
#: The same errand's card again only after this long (a second visit, not a second card a minute on).
CARD_AGAIN_S = 4 * 3600.0
FAR_FROM_FIX_M = 50_000.0
# The approach notice (see the module's docstring).
APPROACH_M = 400.0
REARM_M = 600.0
COOLDOWN_S = 900.0
APPROACH_FIX_AGE_S = 120.0
APPROACH_ACCURACY_M = 100.0
LOCATE_NEAR_M = 1000.0
APPROACH_SWITCH = ("REDDE_PLACE_APPROACH",)
# Home Assistant, area history.
HA_EVERY_S = 60.0
AREA_EVERY_S = 3600.0
AREA_KEEP_DAYS = 400
AREA_WINDOW_DAYS = 60
AREA_MIN_HOURS = 3
HA_URLS = ("HASS_URL", "HA_URL", "HOME_ASSISTANT_URL", "HASS_SERVER")
HA_KEYS = ("HASS_TOKEN", "HA_TOKEN", "HOME_ASSISTANT_TOKEN", "HASS_ACCESS_TOKEN")
HA_PERSON = ("HASS_PERSON", "HA_PERSON", "REDDE_HA_PERSON")
HA_LIFE360 = ("HASS_LIFE360", "HA_LIFE360", "REDDE_HA_LIFE360")
LIFE360 = "device_tracker.life360_"
#: Tracker states that carry no position.
_NO_STATE = {"unavailable", "unknown", "none", ""}
# A phone that stopped (see the module's docstring).
STOPPED_MPS = 1.0
ARRIVE_WINDOW_S = 600.0
SETTLED_MAX_S = 12 * 3600.0
ANSWERING_S = 300.0
TRAIL_KEEP = 8
GAPS_KEEP = 24
NOMINATIM = "https://nominatim.openstreetmap.org"
#: Redde's own Places: what the app adds to the message it sends a bot on a crossing.
_CROSSED = re.compile(r"sent because the user just (arrived at|left) (.+?), as they set in Redde's Places", re.I)


# ---- the store ----------------------------------------------------------------------------------

def _path(home: Path) -> Path:
    return Path(home) / "redde-push" / FILE


@contextmanager
def _locked(home: Path):
    # The lock file is places-data.lock, not places.lock: older Redde processes still running the
    # pre-fix code (a dashboard process up for days, say) hold places.lock for ever after their old
    # self-deadlock, and every newer process would then block for ever waiting for it. A new name
    # sidesteps them.
    folder = Path(home) / "redde-push"
    folder.mkdir(parents=True, exist_ok=True)
    lock_path = str((folder / "places-data.lock").resolve())
    held = getattr(_lock_state, "held", None)
    if held is None:
        held = _lock_state.held = {}
    if held.get(lock_path, 0) > 0:
        held[lock_path] += 1
        try:
            yield
        finally:
            held[lock_path] -= 1
        return
    handle = open(os.open(folder / "places-data.lock", os.O_WRONLY | os.O_CREAT, 0o600), "w")
    try:
        try:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass
        held[lock_path] = 1
        try:
            yield
        finally:
            held[lock_path] = 0
    finally:
        handle.close()


def load(home: Path) -> dict:
    try:
        kept = json.loads(_path(home).read_text())
        return kept if isinstance(kept, dict) else {}
    except Exception:
        return {}


def _save(home: Path, state: dict) -> None:
    path = _path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(state, ensure_ascii=False))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


@contextmanager
def changing(home: Path):
    """The store, to change, saved after."""
    with _locked(home):
        state = load(home)
        yield state
        _save(home, state)


def fold(text: str) -> str:
    plain = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"\w+", plain.casefold()))


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def ago(seconds: float) -> str:
    minutes = max(0, round(seconds / 60))
    if minutes < 1:
        return "just now"
    if minutes < 90:
        return f"{minutes} min ago"
    return f"{round(minutes / 60)} h ago"


# ---- fixes and fusion ---------------------------------------------------------------------------

def _num(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def offer(home: Path, provider: str, lat, lon, accuracy_m=None, at: float | None = None, speed=0.0,
          driving: bool = False, label: str | None = None, zone: str | None = None) -> bool:
    """A fix from one provider ("ha:device_tracker.pixel", "tesla"); whether it was usable. `speed`
    in m/s (None: not known), `driving` the provider's own word that a drive is under way, `label`
    what the person reads for this provider, `zone` the HA zone it puts them in."""
    lat, lon = _num(lat), _num(lon)
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return False
    speed = _num(speed)
    fix = {"lat": lat, "lon": lon, "acc": _num(accuracy_m) or 50.0, "at": float(at or time.time()),
           "speed": speed if speed is not None and speed >= 0 else None, "driving": bool(driving)}
    if label:
        fix["label"] = str(label)[:60]
    if zone:
        fix["zone"] = str(zone)[:60]
    with changing(home) as state:
        fixes = state.setdefault("fixes", {})
        before = fixes.get(provider)
        if before and float(before.get("at") or 0) > fix["at"]:
            return False   # (an older one arriving late)
        for kept in ("seen", "avail"):
            if before and kept in before:
                fix[kept] = before[kept]
        _measure(state, provider, before, fix)
        fixes[provider] = fix
    return True


def _moving(fix: dict) -> bool:
    return float(fix.get("speed") or 0) > STOPPED_MPS or bool(fix.get("driving"))


def _measure(state: dict, provider: str, before: dict | None, fix: dict) -> None:
    """The debug trace: each provider's last few fixes (the trail the arrival rule reads), and how
    long its fix took to change, moving and still, and how many reads found it unchanged."""
    counted = state.setdefault("cadence", {}).setdefault(provider, {"moving": [], "still": [], "same": 0})
    if before and float(before.get("at") or 0) == fix["at"]:
        counted["same"] = int(counted.get("same") or 0) + 1
        return
    trail = state.setdefault("trail", {}).setdefault(provider, [])
    trail.append([fix["at"], fix["lat"], fix["lon"], fix["acc"], fix["speed"], fix["driving"]])
    del trail[:-TRAIL_KEEP]
    if before:
        mode = "moving" if _moving(before) or _moving(fix) else "still"
        gaps = counted.setdefault(mode, [])
        gaps.append(round(fix["at"] - float(before.get("at") or 0)))
        del gaps[:-GAPS_KEEP]
        log.debug("redde-push: %s fix changed after %s s (%s)", _label(provider, fix), gaps[-1], mode)


def _label(provider: str, fix: dict | None) -> str:
    """What the person reads for a provider (never its entity id)."""
    if fix and fix.get("label"):
        return str(fix["label"])
    return "the car" if provider == "tesla" else "Home Assistant"


def _fresh(fix: dict, now: float) -> bool:
    age = now - float(fix.get("at") or 0)
    if age > (MAX_AGE_MOVING_S if _moving(fix) else MAX_AGE_STILL_S):
        return False
    return float(fix.get("acc") or 9999) <= MAX_ACCURACY_M


def _answering(fix: dict, now: float) -> bool:
    """Its provider still answers: HA read it lately and it wasn't unavailable (fixes from outside HA,
    like the car's, carry no such word and never count)."""
    return fix.get("avail") is True and now - float(fix.get("seen") or 0) <= ANSWERING_S


def _settled(fixes: dict, now: float) -> tuple[str, dict] | None:
    """The newest tracker fix, when it was stationary (a speed, at most 1 m/s) and its provider still
    answers: "not moving since". (HA's person entity only repeats its trackers, with no speed.)"""
    trackers = [(p, f) for p, f in fixes.items() if not p.startswith("ha:person.")]
    newest = max(trackers, key=lambda pf: float(pf[1].get("at") or 0), default=None)
    if newest is None:
        return None
    provider, fix = newest
    age = now - float(fix.get("at") or 0)
    if (fix.get("speed") is None or _moving(fix) or not _answering(fix, now) or age > SETTLED_MAX_S
            or float(fix.get("acc") or 9999) > MAX_ACCURACY_M):
        return None
    return newest


def where(home: Path, now: float | None = None, state: dict | None = None) -> dict:
    """The freshest fused fix, said plainly: known, lat, lon, accuracy_m, age_s, as_of, provider, note."""
    now = time.time() if now is None else now
    loaded = state if state is not None else load(home)
    fixes = loaded.get("fixes") or {}
    fresh = [(p, f) for p, f in fixes.items() if _fresh(f, now)]
    if not fresh:
        newest = max(fixes.items(), key=lambda pf: float(pf[1].get("at") or 0), default=None)
        if newest is None:
            problem = (loaded.get("ha") or {}).get("problem")
            note = (f"No location yet (Home Assistant: {problem})." if problem
                    else "No location yet (Home Assistant's companion app, Life360 or the car).")
            return {"known": False, "note": note}
        settled = _settled(fixes, now)
        if settled is not None:
            provider, fix = settled
            age = max(0.0, now - float(fix["at"]))
            at_zone = f" at {fix['zone']}" if fix.get("zone") else ""
            return {"known": False, "settled": True, "lat": fix["lat"], "lon": fix["lon"],
                    "accuracy_m": round(float(fix["acc"])), "age_s": round(age), "as_of": ago(age),
                    "provider": provider, "label": _label(provider, fix), "zone": fix.get("zone") or "",
                    "note": (f"Not moving since the last fix{at_zone}, {ago(age)} ({_label(provider, fix)}, "
                             f"±{round(float(fix['acc']))} m): most likely still there, but too old to say for sure.")}
        age = max(0.0, now - float(newest[1].get("at") or 0))
        label = _label(*newest)
        return {"known": False, "stale": True, "age_s": round(age), "as_of": ago(age), "provider": newest[0],
                "label": label,
                "note": f"The last location is from {ago(age)} ({label}), too old or rough to tell where they are."}
    provider, best = min(fresh, key=lambda pf: (float(pf[1].get("acc") or 9999), -float(pf[1].get("at") or 0)))
    age = max(0.0, now - float(best["at"]))
    return {"known": True, "lat": best["lat"], "lon": best["lon"], "accuracy_m": round(float(best["acc"])),
            "age_s": round(age), "as_of": ago(age), "provider": provider, "label": _label(provider, best),
            "moving": _moving(best), "providers": sorted(p for p, _ in fresh)}


def presence(me: dict, lat, lon) -> tuple[str, str, int | None]:
    """(there | away | unknown, why, distance in m). "there": a fix at most 120 s old, accurate to
    50 m, its whole circle within 150 m; "away": as fresh and clearly outside; else unknown."""
    if lat is None or lon is None:
        return "unknown", "The place has no map pin, so I can't tell whether they're there.", None
    if me.get("settled"):
        dist = round(distance_m(float(me["lat"]), float(me["lon"]), float(lat), float(lon)))
        return "unknown", (f"Not moving since {me.get('as_of')}, about {dist} m from it: too old to say whether "
                           f"they're there."), dist
    if not me.get("known"):
        return "unknown", str(me.get("note") or "No usable location."), None
    dist = round(distance_m(float(me["lat"]), float(me["lon"]), float(lat), float(lon)))
    accuracy = float(me.get("accuracy_m") if me.get("accuracy_m") is not None else 9999.0)
    fresh = float(me.get("age_s") or 0) <= THERE_FIX_AGE_S
    if fresh and accuracy <= THERE_ACCURACY_M and dist + accuracy <= RADIUS_M:
        return "there", f"About {dist} m from it ({me.get('as_of')}).", dist
    if fresh and dist - accuracy > RADIUS_M:
        return "away", f"About {dist} m away ({me.get('as_of')}, ±{round(accuracy)} m).", dist
    if not fresh:
        return "unknown", f"The last location is from {me.get('as_of')}, too old to tell.", dist
    return "unknown", f"The location is too rough to tell (about {dist} m away, ±{round(accuracy)} m).", dist


# ---- Home Assistant -----------------------------------------------------------------------------

def ha(root: Path) -> dict | None:
    """{url, key, person} when a profile's .env reaches Home Assistant."""
    found = envs.find(root, HA_URLS, HA_KEYS, HA_PERSON)
    if found:
        # HASS_PERSON may live in another profile's .env than HASS_URL/HASS_TOKEN.
        found["person"] = found.pop("user", None) or envs.key(root, HA_PERSON) or ""
        found["life360"] = envs.key(root, HA_LIFE360) or ""
    return found


def _ha_request(cfg: dict, method: str, path: str, body: dict | None = None):
    request = urllib.request.Request(f"{cfg['url']}{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "User-Agent": UA})
    request.add_unredirected_header("Authorization", f"Bearer {cfg['key']}")
    with urllib.request.urlopen(request, timeout=10) as response:
        text = response.read().decode()
        return json.loads(text) if text else {}


def _stamp(value) -> float | None:
    """An ISO time with its offset ("2026-12-15T10:42:07.123+01:00", "…Z"); None without one (a
    naive time would be read in this host's zone: a guess)."""
    from datetime import datetime
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.timestamp() if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


def _observed(entity: dict, now: float) -> float:
    """When a tracker's position was really observed. Life360: its own `last_seen` (HA rewrites the
    entity on every poll of Life360's servers, and `last_updated` moves with any attribute, battery
    included), else `last_reported`, else `last_updated`. Others: `last_updated` as before. Never
    later than now (a phone's clock ahead)."""
    attrs = entity.get("attributes") or {}
    if str(entity.get("entity_id") or "").startswith(LIFE360):
        order = (attrs.get("last_seen"), entity.get("last_reported"), entity.get("last_updated"),
                 entity.get("last_changed"))
    else:
        order = (entity.get("last_updated"), entity.get("last_changed"))
    at = next((t for t in (_stamp(v) for v in order) if t is not None), now)
    return min(at, now)


def _motion(entity: dict) -> tuple[float | None, bool]:
    """(speed in m/s or None, driving). Life360's `speed` is km/h on a metric HA (the integration
    converts Life360's mph: life360/device_tracker.py, `SpeedConverter` when `units is METRIC_SYSTEM`),
    mph on an imperial one: read as km/h (this household's HA is metric; an imperial one would make
    3.6 km/h of threshold 3.6 mph, and `driving` still says moving). The companion app's is m/s
    (-1: not known)."""
    attrs = entity.get("attributes") or {}
    speed = _num(attrs.get("speed"))
    if str(entity.get("entity_id") or "").startswith(LIFE360):
        return (speed / 3.6 if speed is not None and speed >= 0 else None), attrs.get("driving") is True
    return (speed if speed is not None and speed >= 0 else None), False


def _tracker_label(entity: dict) -> str:
    entity_id = str(entity.get("entity_id") or "")
    name = str((entity.get("attributes") or {}).get("friendly_name") or "").strip()
    if entity_id.startswith(LIFE360):
        return name if "life360" in fold(name) else f"Life360 ({name})" if name else "Life360"
    if entity_id.startswith("person."):
        return f"Home Assistant ({name})" if name else "Home Assistant"
    return f"{name} (Home Assistant app)" if name else "a phone in Home Assistant"


def _words(text: str) -> set[str]:
    """Name words, accents and case aside, without numbers (HA's `_2` suffixes) and "life360"."""
    return {w for w in fold(str(text).replace("_", " ")).split() if not w.isdigit() and w != "life360"}


def _theirs(person: dict, tracker: dict) -> bool:
    """A Life360 tracker named for this person, by its entity id or its name: every word of it one of
    theirs, and either their entity's own name (person.zoltan: "zoltan") or two words of their full
    name ("Zoltán Patyi" <-> life360_patyi_zoltan). A surname alone is not enough."""
    slug = _words(str(person.get("entity_id") or "").split(".", 1)[-1])
    full = _words((person.get("attributes") or {}).get("friendly_name") or "")
    own = slug | full
    tracker_id = str(tracker.get("entity_id") or "")[len(LIFE360):]
    for words in (_words(tracker_id), _words((tracker.get("attributes") or {}).get("friendly_name") or "")):
        if words and words <= own and (slug and slug <= words or len(words & full) >= 2):
            return True
    return False


def _identity(entity: dict, prefix: str = "") -> set[str]:
    """An entity's name words: its entity id (less `prefix`) and its friendly name."""
    entity_id = str(entity.get("entity_id") or "").split(".", 1)[-1]
    entity_id = entity_id[len(prefix):] if prefix and entity_id.startswith(prefix) else entity_id
    return _words(entity_id) | _words((entity.get("attributes") or {}).get("friendly_name") or "")


def _single_name(person: dict) -> str:
    """A person called by one word ("Zoltan"): that word, else ""."""
    words = _words((person.get("attributes") or {}).get("friendly_name") or "")
    return next(iter(words)) if len(words) == 1 else ""


def _owners(person: dict, tracker: dict) -> bool:
    """The tracker is named for the owner: `_theirs`, or the owner's one-word name is a whole word of it."""
    token = _single_name(person)
    return _theirs(person, tracker) or bool(token and token in _identity(tracker, "life360_"))


def _like(a: str, b: str) -> bool:
    """Two name words alike for the guard: equal, or one starts the other ("kriszti", "krisztina").
    Looser than a match on purpose: refusing costs a Life360 fix, accepting would locate the wrong person."""
    return a == b or min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a))


def _someone_elses(states: list[dict], person: dict, tracker: dict) -> str:
    """The other person entity a Life360 tracker looks like (by their entity id, name or a tracker
    attached to them; words the owner shares, a surname or "iphone", aside), when it isn't the owner's
    by name: their entity id, else ""."""
    if _owners(person, tracker):
        return ""
    by_id = {str(s.get("entity_id")): s for s in states}
    owner = str(person.get("entity_id") or "")

    def words(who: dict) -> set[str]:
        attached = (who.get("attributes") or {}).get("device_trackers") or []
        return _identity(who).union(*(_identity(by_id[str(t)]) for t in attached if str(t) in by_id))

    mine = words(person)
    seen = {w for w in _identity(tracker, "life360_") if len(w) >= 3}
    for other in sorted((s for s in states if str(s.get("entity_id") or "").startswith("person.")
                         and s.get("entity_id") != owner), key=lambda s: str(s.get("entity_id"))):
        theirs = {w for w in words(other) - mine if len(w) >= 3}
        if any(_like(a, b) for a in seen for b in theirs):
            return str(other.get("entity_id"))
    return ""


def _life360(states: list[dict], person: dict, wanted: str) -> tuple[dict | None, str, dict]:
    """The owner's Life360 tracker when HA doesn't attach it to their person: (entity, how, problem).
    Never one attached to another person, nor one that looks like another person's and not the
    owner's (`_someone_elses`), even when HASS_LIFE360 names it; more than one match, or none clearly
    theirs, is a problem naming HASS_LIFE360, not a guess (and names only trackers that matched the owner)."""
    found, how, problem = _life360_candidate(states, person, wanted)
    other = _someone_elses(states, person, found) if found is not None else ""
    if other:
        owner = str(person.get("entity_id") or "")
        said = "HASS_LIFE360 points at" if wanted else "the Life360 tracker matched by name is"
        return None, "", {"problem": f"{said} a tracker that looks like {other}'s, not {owner}'s; no Life360 fix "
                                     f"used: set HASS_LIFE360 to {owner}'s own Life360 tracker"}
    return found, how, problem


def _life360_candidate(states: list[dict], person: dict, wanted: str) -> tuple[dict | None, str, dict]:
    owner = str(person.get("entity_id") or "")
    attached = [str(t) for t in (person.get("attributes") or {}).get("device_trackers") or []]
    others = {str(t) for s in states if str(s.get("entity_id") or "").startswith("person.")
              and s.get("entity_id") != owner for t in (s.get("attributes") or {}).get("device_trackers") or []}
    by_id = {str(s.get("entity_id")): s for s in states}
    if wanted:
        wanted_id = wanted if wanted.startswith("device_tracker.") else f"device_tracker.{wanted}"
        if wanted_id in others:
            return None, "", {"problem": "HASS_LIFE360 names a tracker attached to another person in Home Assistant, "
                                         "so it isn't used: set HASS_LIFE360 to the owner's own Life360 tracker"}
        if wanted_id not in by_id:
            return None, "", {"problem": f"HASS_LIFE360={wanted!r} not found in Home Assistant"}
        return (None if wanted_id in attached else by_id[wanted_id]), "set by HASS_LIFE360", {}
    if any(t.startswith(LIFE360) for t in attached):
        return None, "attached to the person", {}
    trackers = [s for s in states if str(s.get("entity_id") or "").startswith(LIFE360)
                and s.get("entity_id") not in others]
    matched = sorted((s for s in trackers if _theirs(person, s)), key=lambda s: str(s.get("entity_id")))
    token = _single_name(person)
    claimed = any(token in _identity(s) for s in states if str(s.get("entity_id") or "").startswith("person.")
                  and s.get("entity_id") != owner)
    if not matched and token and not claimed:   # "Zoltan" <-> "Zoltan Patyi": a whole word, never a prefix
        matched = sorted((s for s in trackers if token in _identity(s, "life360_")),
                         key=lambda s: str(s.get("entity_id")))
    if len(matched) == 1:
        return matched[0], "matched by name", {}
    if len(matched) > 1:
        names = [str(s.get("entity_id")) for s in matched]
        return None, "", {"problem": f"more than one Life360 tracker matches {owner}: set HASS_LIFE360 ({', '.join(names)})",
                          "candidates": names}
    if trackers:   # (Life360 trackers all attached to others: the owner has none, nothing to fix)
        return None, "", {"problem": f"no Life360 tracker is clearly {owner}'s: set HASS_LIFE360 to the owner's "
                                     "Life360 tracker (Home Assistant, Settings, Entities, search life360)"}
    return None, "", {}


def _owner(states: list[dict], wanted: str) -> dict | None:
    people = [s for s in states if str(s.get("entity_id") or "").startswith("person.")]
    if wanted:
        return next((p for p in people if p.get("entity_id") == wanted or fold(p.get("entity_id")) == fold(wanted)
                     or fold((p.get("attributes") or {}).get("friendly_name")) == fold(wanted)), None)
    tracked = [p for p in people if (p.get("attributes") or {}).get("device_trackers")]
    return tracked[0] if len(tracked) == 1 else (people[0] if len(people) == 1 else None)


def _forget(state: dict, keep: set) -> None:
    """Drops every HA provider not in `keep`: a fix never outlives the owner it was read for."""
    for part in ("fixes", "trail", "cadence"):
        for provider in [p for p in state.get(part) or {} if p.startswith("ha:") and p not in keep]:
            state[part].pop(provider, None)


def ha_read(home: Path, root: Path | None = None, now: float | None = None, fetch=None) -> int:
    """Reads the person's own entities from HA once: their person, each of its trackers and their
    Life360 tracker (`_life360`), each a provider of its own; nobody else's. How many fixes were
    usable."""
    now = time.time() if now is None else now
    cfg = ha(root or home)
    if cfg is None:
        return 0
    states = (fetch or (lambda: _ha_request(cfg, "GET", "/api/states")))()
    if not isinstance(states, list):
        return 0
    wanted = cfg.get("person") or ""
    person = _owner(states, wanted)
    if person is None:
        candidates = sorted(str(s.get("entity_id")) for s in states
                            if str(s.get("entity_id") or "").startswith("person."))
        if wanted:
            problem = f"HASS_PERSON={wanted!r} not found (available: {', '.join(candidates) or 'none'})"
        else:
            problem = f"no single person entity: set HASS_PERSON ({', '.join(candidates) or 'none found'})"
        with changing(home) as state:
            state["ha"] = {"at": now, "problem": problem, "candidates": candidates}
            _forget(state, set())   # (whose they were can't be told now)
        return 0
    by_id = {s.get("entity_id"): s for s in states}
    trackers = [by_id[t] for t in (person.get("attributes") or {}).get("device_trackers") or [] if t in by_id]
    life360, how, life360_problem = _life360(states, person, cfg.get("life360") or "")
    if life360 is not None and life360 not in trackers:
        trackers.append(life360)
    usable, phones, answered = 0, [], {}
    with _locked(home):
        for entity in [person] + trackers:
            attrs = entity.get("attributes") or {}
            entity_id = str(entity.get("entity_id") or "")
            provider = f"ha:{entity_id}"
            if str(entity.get("state") or "").strip().lower() in _NO_STATE:
                answered[provider] = False
                continue
            speed, driving = _motion(entity)
            zone = str(entity.get("state") or "")
            zone = "" if zone.lower() in ("not_home", "driving") else zone
            if offer(home, provider, attrs.get("latitude"), attrs.get("longitude"), attrs.get("gps_accuracy"),
                     _observed(entity, now), speed, driving=driving, label=_tracker_label(entity), zone=zone):
                usable += 1
            answered[provider] = _num(attrs.get("latitude")) is not None and _num(attrs.get("longitude")) is not None
            if entity_id.startswith("device_tracker.") and "life360" not in entity_id and attrs.get("source_type") == "gps":
                phones.append(entity_id.split(".", 1)[1])
        with changing(home) as state:
            _forget(state, set(answered))
            for provider, ok in answered.items():
                fix = (state.get("fixes") or {}).get(provider)
                if fix is not None:
                    fix["avail"] = ok
                    if ok:
                        fix["seen"] = now
            state["ha"] = {"at": now, "person": person.get("entity_id"), "phones": phones,
                           "life360": how or None, **life360_problem}
    return usable


def locate(home: Path, root: Path | None = None, now: float | None = None, post=None) -> bool:
    """Asks the HA companion app on their phone for a fresh fix (it arrives with the next read),
    within the rate limits. Whether it was asked."""
    now = time.time() if now is None else now
    cfg = ha(root or home)
    phones = (load(home).get("ha") or {}).get("phones") or []
    if cfg is None or not phones:
        return False
    with changing(home) as state:
        recent = [t for t in state.get("locates") or [] if now - float(t) < 3600]
        if len(recent) >= LOCATES_PER_HOUR or (recent and now - max(recent) < LOCATE_EVERY_S):
            return False
        state["locates"] = recent + [now]
    asked = False
    for phone in phones[:2]:
        try:
            (post or (lambda path, body: _ha_request(cfg, "POST", path, body)))(
                f"/api/services/notify/mobile_app_{phone}", {"message": "request_location_update"})
            asked = True
        except Exception as error:
            log.debug("redde-push: asking %s for a fix failed: %s", phone, error)
    return asked


# ---- pinning a place ----------------------------------------------------------------------------

def _get_json(url: str):
    request = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode())


def geocode(query: str, near: dict | None = None, get=None) -> list[dict]:
    """OpenStreetMap's search, nearest to where they are first: [{name, address, lat, lon}]."""
    params = {"q": query, "format": "jsonv2", "limit": 8, "addressdetails": 0}
    if near and near.get("known"):
        lat, lon = float(near["lat"]), float(near["lon"])
        params["viewbox"] = f"{lon - 0.5},{lat + 0.35},{lon + 0.5},{lat - 0.35}"
    try:
        found = (get or _get_json)(f"{NOMINATIM}/search?{urllib.parse.urlencode(params)}")
    except Exception as error:
        log.debug("redde-push: place lookup failed: %s", error)
        return []
    out = []
    for hit in found if isinstance(found, list) else []:
        lat, lon = _num(hit.get("lat")), _num(hit.get("lon"))
        if lat is None or lon is None:
            continue
        name = str(hit.get("name") or str(hit.get("display_name") or "").split(",")[0])
        out.append({"name": name, "address": str(hit.get("display_name") or "")[:200], "lat": lat, "lon": lon})
    if near and near.get("known"):
        out.sort(key=lambda h: distance_m(float(near["lat"]), float(near["lon"]), h["lat"], h["lon"]))
    return out


def pin(home: Path, words: str, lat=None, lon=None, get=None) -> dict:
    """A place as kept on a list or an item: {"n": name, "lat", "lon", "a": address}, or {"n"} alone
    when it can't be put on the map."""
    words = " ".join(str(words or "").split())[:80]
    lat, lon = _num(lat), _num(lon)
    if lat is not None and lon is not None:
        return {"n": words, "lat": lat, "lon": lon}
    hits = geocode(words, where(home), get=get)
    if not hits:
        return {"n": words}
    first = hits[0]
    return {"n": words, "lat": first["lat"], "lon": first["lon"], "a": first["address"]}


# ---- errands: list items with a place ------------------------------------------------------------

def _key(place: dict) -> str:
    if place.get("lat") is not None:
        return f"{fold(place.get('n'))}@{round(float(place['lat']), 4)},{round(float(place['lon']), 4)}"
    return fold(place.get("n"))


def errands(home: Path) -> list[dict]:
    """Open items with a place, by place: {key, place, items: [{list, id, text}]}."""
    from . import lists
    found: dict[str, dict] = {}
    for kept in lists.load(home):
        try:   # (how the list looks in Redde: a notice's emoji)
            shown = lists.look(kept)
            look = {"kind": shown["kind"]}
        except Exception:
            look = {}
        for item in kept.get("items") or []:
            place = item.get("place") or kept.get("place")
            if item.get("done") or not isinstance(place, dict) or not place.get("n"):
                continue
            entry = found.setdefault(_key(place), {"key": _key(place), "place": place, "items": []})
            row = {"list": kept.get("title"), "list_id": kept.get("id"), "id": item.get("id"),
                   "text": item.get("text"), **look}
            if isinstance(item.get("parcel"), dict):
                row["parcel"] = item["parcel"]
            entry["items"].append(row)
    return list(found.values())


def _visit(state: dict, key: str) -> dict:
    return state.setdefault("visits", {}).setdefault(key, {})


# ---- what the person reads (fork, 2026-12-15: "too utilitarian") ---------------------------------
# One short, warm notice per visit: the place by its everyday name, one line per parcel with its
# opening code, and nothing else unless there is something to pay or the pickup ends within a day.
# No sender, no distance, no locker description, no "paid"/"nothing to pay", no ids, no markdown.
# The same words for the approach notice and for "there": only a shopping errand says At or Near.

#: How a courier's own name reads on a notice line ("Alza locker: 795 591") and in a sentence
#: ("Your Alza parcel"), by its folded display name; anything else as the courier calls itself.
_COURIER_LINE = {"alzabox": "Alza locker", "alza": "Alza locker"}
_COURIER_WORD = {"alzabox": "Alza", "alza": "Alza", "foxpost z box": "FOXPOST", "foxpost a box": "FOXPOST"}
DUE_SOON_S = 24 * 3600.0


def short_place(place: dict | str) -> str:
    """A place as said in a sentence: its first part ("Tesco" of "Tesco, 2040 Budaörs, Kinizsi út"),
    accents and all."""
    name = str(place.get("n") if isinstance(place, dict) else place or "").strip()
    return (name.split(",")[0].strip() or name)[:40]


def _courier(parcel: dict) -> tuple[str, str]:
    """(its notice line's label, its name in a sentence)."""
    display = str(parcel.get("display") or parcel.get("courier") or "Parcel").strip()
    folded = fold(display)
    return _COURIER_LINE.get(folded, display), _COURIER_WORD.get(folded, display)


def _pay_first(parcel: dict) -> bool:
    """A parcel that opens only once paid (a Z-BOX's): no opening code yet."""
    return str(parcel.get("status") or "") == "ready_unpaid" or (not parcel.get("code") and bool(parcel.get("auth_code")))


def _due(parcel: dict, now: float) -> str:
    """"due today" / "due tomorrow" when the pickup ends within 24 h, else "" (Budapest's day)."""
    deadline = _num(parcel.get("deadline_ts"))
    if deadline is None or not now <= deadline <= now + DUE_SOON_S:
        return ""
    from . import parcellayouts
    days = (parcellayouts.local_dt(deadline).date() - parcellayouts.local_dt(now).date()).days
    return "due today" if days <= 0 else "due tomorrow"


def _parcel_words(parcel: dict, now: float) -> dict:
    """One parcel as the notice says it: `line` ("FOXPOST: 222581511"), `alone` (the body when it is
    the only one), `card` (its check-off card's title and why)."""
    label, word = _courier(parcel)
    due = _due(parcel, now)
    if _pay_first(parcel):
        amount = str(parcel.get("cod") or "the amount due")
        auth = str(parcel.get("auth_code") or "")
        paying = f"pay {amount} first" + (f" (payment code {auth}, not the opening code)" if auth else "")
        after = "The opening code comes by mail once it's paid."
        line = f"{label}: {paying}" + (f", {due}" if due else "")
        alone = f"Pay {amount} first" + (f" with payment code {auth}" if auth else "") + (f", {due}" if due else "") \
            + f". {after}" + (" The payment code doesn't open the locker." if auth else "")
        return {"line": line, "alone": alone, "word": word,
                "card": (f"{label}: pay {amount} first", f"Payment code {auth}, not the opening code." if auth else after)}
    code = str(parcel.get("code_display") or parcel.get("code") or "").strip()
    extra = []
    if parcel.get("cod") and not parcel.get("cod_paid"):
        extra.append(f"{parcel['cod']} to pay")
    if due:
        extra.append(due)
    tail = f" ({', '.join(extra)})" if extra else ""
    return {"line": f"{label}: {code}{tail}" if code else f"{label}{tail}",
            "alone": f"Code: {code}{tail}" if code else (_first_up(", ".join(extra)) or "It's ready to collect."),
            "word": word, "card": (f"{label}: {code}" if code else label, _first_up(", ".join(extra)))}


def _first_up(text: str) -> str:
    return text[:1].upper() + text[1:]


def _errand_emoji(items: list[dict]) -> str:
    """🛒 for a shopping list's errand (or one whose list can't be told), else 📍."""
    kinds = {str(i.get("kind") or "") for i in items}
    return "🛒" if "shopping" in kinds or not kinds - {""} else "📍"


def notice_for(errand: dict, dist: float | None = None, now: float | None = None, name: str | None = None) -> dict:
    """The one notification for an errand's place: {title, body}. `dist` set: the approach notice
    (said the same, but a shopping errand says Near, not At). Parcels first, a line each; other
    items after, on one line. `name`: the place as the title says it (botchat.everyday_name)."""
    now = time.time() if now is None else now
    items = errand.get("items") or []
    place = name or short_place(errand["place"])
    boxes = [i for i in items if isinstance(i.get("parcel"), dict)][:5]
    others = [str(i.get("text") or "").strip() for i in items if not isinstance(i.get("parcel"), dict)]
    others = [t for t in others if t]
    said = [_parcel_words(i["parcel"], now) for i in boxes]
    if len(said) == 1:
        title = f"📦 Your {said[0]['word']} parcel is waiting at {place}"
        lines = [said[0]["alone"]]
    elif said:
        title = f"📦 {len(said)} parcels waiting at {place}"
        lines = [s["line"] for s in said]
    else:
        title = f"{_errand_emoji(items)} {'At' if dist is None else 'Near'} {place}"
        lines = []
    if others:
        listed = ", ".join(others)
        lines.append(f"🛒 Also: {listed}" if said else listed)
    return {"title": title[:80], "body": "\n".join(lines)}


def card_for(errand: dict, dist: float | None = None) -> dict:
    """The check-off card for an errand's place, kept in Redde's deck beside the notice: Do It
    checks the items off. Words only, no distance or list bookkeeping."""
    place = short_place(errand["place"])
    texts = [i["text"] for i in errand["items"]]
    lists_named = sorted({str(i["list"]) for i in errand["items"]})
    head = f"At {place}" if dist is None else f"Near {place}"
    it = "them" if len(texts) > 1 else "it"
    return {"title": f"{head}: {', '.join(texts)}"[:60],
            "why": f"Do It ticks {it} off once you have {it}.",
            "request": f"I got them at {errand['place']['n']}: check off {', '.join(texts)} on {', '.join(lists_named)}"}


def cards_for(errand: dict, dist: float | None = None, now: float | None = None) -> list[dict]:
    """The check-off cards for an errand's place: one for a short shopping errand, else one per
    parcel or item, each worded as the notice's line for it (the code, what to pay), so the card
    is as self-contained as the notice."""
    now = time.time() if now is None else now
    items = errand.get("items") or []
    place_name = errand["place"]["n"]
    place = short_place(errand["place"])
    if not items:
        return []
    head = f"At {place}" if dist is None else f"Near {place}"
    has_parcels = any(isinstance(i.get("parcel"), dict) for i in items)
    if not has_parcels and (len(items) == 1 or len(f"{head}: {', '.join(i['text'] for i in items)}") <= 60):
        return [card_for(errand, dist)]
    cards = []
    for item in items[:5]:
        text = str(item.get("text") or "")
        list_name = str(item.get("list") or "Parcel pickups")
        parcel = item.get("parcel") if isinstance(item.get("parcel"), dict) else None
        if parcel:
            title, why = _parcel_words(parcel, now)["card"]
            why = " ".join(p if p.endswith(".") else f"{p}." for p in (why, f"Waiting at {place}; Do It ticks it off once it's yours") if p)
            cards.append({"title": title[:60], "why": core_clip(why, 120),
                          "request": f"Picked up at {place_name}: check off {text} on {list_name}"[:300]})
        else:
            cards.append({"title": f"{head}: {text}"[:60], "why": "Do It ticks it off once you have it.",
                          "request": f"I got it at {place_name}: check off {text} on {list_name}"[:300]})
    return cards


def core_clip(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def attach(home: Path, args: dict, said: dict, now: float | None = None, get=None, asker=None, reader=None,
           wait: float = 15.0) -> dict:
    """After a list make/add with `where`: the place goes on the list (make) or on the items
    just added (add), then where they are is checked (Frog C2: a fresh fix asked for when it can't
    tell). What the tool answers, with a `say` from what was actually kept."""
    from . import lists
    now = time.time() if now is None else now
    words = " ".join(str(args.get("where") or "").split())
    if not words or "error" in said:
        return said
    place = pin(home, words, args.get("lat"), args.get("lon"), get=get)
    action = str(args.get("action") or "")
    texts = lists._texts(args.get("items"))
    kept_on = []
    with lists._locked(home):
        all_lists = lists.load(home)
        kept = lists._find(all_lists, said.get("made") or said.get("already_there") or said.get("id") or args.get("list"))
        if kept is None:
            return {**said, "place": "not kept: no such list"}
        if action == "make" and not texts:
            kept["place"] = place
            kept_on = [i.get("text") for i in kept.get("items") or [] if not i.get("done")]
        else:
            for item in reversed(kept.get("items") or []):
                if not item.get("done") and item.get("text") in texts and item.get("text") not in kept_on:
                    item["place"] = place
                    kept_on.append(item.get("text"))
        lists.save(home, all_lists)
    listed = f" The list: {', '.join(kept_on)}." if kept_on else ""
    if place.get("lat") is None:
        return {**said, "place": place, "say": (
            f"Saved on {kept.get('title')} with {words}, but I couldn't find {words} on the map, so there's no "
            f"arrival card: a street or town would pin it.{listed}")}
    me = where(home, now)
    seen, why, dist = presence(me, place["lat"], place["lon"])
    if seen == "unknown" and (asker or locate)(home):
        deadline = time.time() + wait
        while time.time() < deadline and seen == "unknown":
            time.sleep(min(3.0, max(0.0, deadline - time.time())))
            try:
                (reader or ha_read)(home)
            except Exception:
                log.debug("redde-push: reading HA after a locate failed", exc_info=True)
            me = where(home, time.time())
            seen, why, dist = presence(me, place["lat"], place["lon"])
    errand = next((e for e in errands(home) if e["key"] == _key(place)), None)
    answer = {**said, "place": {"name": words, "pinned_to": place.get("a", "")}, "where_they_are": why}
    if seen == "there" and errand:
        with changing(home) as state:
            _visit(state, errand["key"]).update(verified_until=now + VERIFIED_S, why=why)
        answer["say"] = f"Saved. You're at {words} now, so the list comes as a notification within a minute."
    elif seen == "away":
        answer["say"] = f"Saved. When you get to {words}, the list comes as a notification.{listed}"
    else:
        answer["say"] = (f"Saved. I can't tell whether you're at {words} right now ({why}), so no 'you're there' "
                         f"notification until I see you arrive.{listed}")
    if dist is not None and dist > FAR_FROM_FIX_M:
        answer["check_place"] = f"That {words} is {round(dist / 1000)} km away: make sure it's the right one."
    return answer


def here(home: Path, place_words: str, now: float | None = None) -> dict:
    """They say they're at a place: its open errands, and no arrival card this visit."""
    now = time.time() if now is None else now
    wanted = fold(place_words)
    if not wanted:
        return {"error": "Say which place they're at (`where`)."}
    hits = [e for e in errands(home) if wanted in fold(e["place"]["n"]) or fold(e["place"]["n"]) in wanted]
    if not hits:
        return {"errands": [], "said": f"Nothing on their lists for {place_words}."}
    with changing(home) as state:
        for errand in hits:
            visit = _visit(state, errand["key"])
            visit["here_until"] = now + HERE_QUIET_S
            _disarm(visit, now)   # (and no approach notice until they have been away)
    return {"errands": [{"place": e["place"]["n"], "items": [i["text"] for i in e["items"]],
                         "lists": sorted({str(i["list"]) for i in e["items"]})} for e in hits],
            "said": "Tell them these; check them off with 'check' when they say they've got them."}


def crossing(home: Path, message, now: float | None = None) -> str | None:
    """`pre_llm_call`: a message Redde's Places sent on arriving at a place: the open errands for a
    place of that name go with it, and the arrival card for this visit is skipped (the bot's answer
    is the notification)."""
    text = message if isinstance(message, str) else " ".join(
        str(p.get("text") or "") for p in message or [] if isinstance(p, dict)) if isinstance(message, list) else ""
    found = _CROSSED.search(text or "")
    if not found or not found.group(1).lower().startswith("arrived"):
        return None
    listed = here(home, found.group(2), now)
    if not listed.get("errands"):
        return None
    parts = [f"{e['place']}: {', '.join(e['items'])} (on {', '.join(e['lists'])})" for e in listed["errands"]]
    return "[Redde: they have open errands here: " + "; ".join(parts) + ". Remind them in your answer.]"


def stopped_at(state: dict, lat: float, lon: float, now: float) -> str | None:
    """A NEW arrival without a second fix: one provider's fix at most 120 s old, accurate to 50 m,
    its circle within 150 m, stopped (a speed, at most 1 m/s), after a moving fix of the same provider
    in the 10 minutes before it. A phone that stopped says nothing more, so waiting for its second
    fix would wait for ever; a drive-by is moving inside the circle. (One that stops there, at a red
    light beside the place, gets the card: Life360's speed, not its `driving`, which stays on for the
    whole drive, says stopped.) Why, or None."""
    for provider, fix in (state.get("fixes") or {}).items():
        at, acc, speed = float(fix.get("at") or 0), float(fix.get("acc") or 9999), fix.get("speed")
        if fix.get("avail") is False or not 0 <= now - at <= THERE_FIX_AGE_S or acc > THERE_ACCURACY_M:
            continue
        if speed is None or float(speed) > STOPPED_MPS:
            continue
        dist = distance_m(float(fix["lat"]), float(fix["lon"]), lat, lon)
        if dist + acc > RADIUS_M:
            continue
        trail = (state.get("trail") or {}).get(provider) or []
        if any(at - ARRIVE_WINDOW_S <= float(t[0]) < at and (float(t[4] or 0) > STOPPED_MPS or t[5]) for t in trail):
            return f"stopped about {round(dist)} m from it after moving ({_label(provider, fix)}, {ago(now - at)})"
    return None


def approach_on(home: Path) -> bool:
    """The approach notice, on unless REDDE_PLACE_APPROACH says off."""
    said = (envs.key(home, APPROACH_SWITCH) or "on").strip().lower()
    return said not in ("off", "0", "false", "no")


def _own_tracker(provider: str) -> bool:
    """His own trackers as `ha_read` keeps them (never another person's): not HA's person entity,
    which repeats a tracker under its own time, nor the car, which anyone may drive."""
    return provider.startswith("ha:device_tracker.")


def _nearest(state: dict, lat: float, lon: float, now: float) -> dict | None:
    """His tracker fix closest to the pin, accuracy in his favour, from fixes at most 120 s old and
    accurate to 100 m: {gap (distance minus accuracy), dist, at, moving, label}, else None."""
    best = None
    for provider, fix in (state.get("fixes") or {}).items():
        if not _own_tracker(provider) or fix.get("avail") is False:
            continue
        at, acc = float(fix.get("at") or 0), float(fix.get("acc") or 9999)
        if not 0 <= now - at <= APPROACH_FIX_AGE_S or acc > APPROACH_ACCURACY_M:
            continue
        dist = distance_m(float(fix["lat"]), float(fix["lon"]), lat, lon)
        row = {"gap": dist - acc, "dist": dist, "at": at, "moving": _moving(fix), "label": _label(provider, fix)}
        if best is None or row["gap"] < best["gap"]:
            best = row
    return best


def _armed(visit: dict, now: float) -> bool:
    """Armed for a notice. (A visit kept before the approach notice existed: disarmed while its last
    card is under 4 h old, so a deploy doesn't repeat one.)"""
    if "armed" in visit:
        return bool(visit["armed"])
    return now - float(visit.get("carded") or 0) >= CARD_AGAIN_S


def _disarm(visit: dict, now: float) -> None:
    visit["armed"] = False
    visit["disarmed_at"] = now


def _rearm(state: dict, visit: dict, lat: float, lon: float, now: float) -> None:
    """Re-arms a disarmed place once one of his trackers was seen, after it was disarmed, more than
    600 m from the pin, accurate to 100 m (from the trail, so a fix between two polls counts too)."""
    if _armed(visit, now):
        return
    since = float(visit.get("disarmed_at") or visit.get("carded") or 0)
    for provider, trail in (state.get("trail") or {}).items():
        if not _own_tracker(provider):
            continue
        for at, flat, flon, acc, *_ in trail:
            if (float(at) > since and float(acc if acc is not None else 9999) <= APPROACH_ACCURACY_M
                    and distance_m(float(flat), float(flon), lat, lon) > REARM_M):
                visit["armed"] = True
                visit["rearmed_at"] = float(at)
                visit.pop("here_until", None)   # (gone: "I'm at Spar" was about that visit)
                return


def _metres(dist: float) -> int:
    """A distance as said: to 10 m."""
    return max(10, int(round(float(dist) / 10.0)) * 10)


def _open(errand: dict, now: float) -> dict:
    """The errand less parcel items already collected or expired, or past their pickup deadline."""
    def gone(item: dict) -> bool:
        parcel = item.get("parcel")
        if not isinstance(parcel, dict):
            return False
        deadline = _num(parcel.get("deadline_ts"))
        return str(parcel.get("status") or "") in ("collected", "expired") or (deadline is not None and deadline < now)
    return {**errand, "items": [i for i in errand.get("items") or [] if not gone(i)]}


def visits(home: Path, now: float | None = None, asker=None, send=None, multi: bool = False, notify=None) -> int:
    """Checks presence at each errand's place (Frog P2e), and his approach to it. A card goes once a
    visit is verified or (approach notice on) he is within 400 m, while the place is armed and out of
    its cooldown (off: not carded in the last 4 h); `send(card) -> bool` (or `send(cards) -> bool`
    when `multi=True`), or `notify(errand, dist, now) -> bool` (`look`: the briefing-style notice,
    `dist` None for "there"). How many notifications went."""
    now = time.time() if now is None else now
    pending = [e for e in (_open(e, now) for e in errands(home)) if e["items"]]
    if not pending:
        return 0
    state = load(home)
    me = where(home, now, state)
    approach = approach_on(home)
    sent, asked = 0, False
    for errand in pending:
        place = errand["place"]
        if place.get("lat") is None:
            continue
        lat, lon = float(place["lat"]), float(place["lon"])
        visit = dict((state.get("visits") or {}).get(errand["key"]) or {})
        kept = dict(visit)
        if approach:
            _rearm(state, visit, lat, lon, now)
            blocked = not _armed(visit, now) or now - float(visit.get("noticed") or 0) < COOLDOWN_S
        else:
            blocked = now - float(visit.get("carded") or 0) < CARD_AGAIN_S
        if float(visit.get("here_until") or 0) > now or blocked:
            if visit != kept:   # (re-armed)
                with changing(home) as fresh:
                    fresh.setdefault("visits", {})[errand["key"]] = visit
            continue
        seen, why, dist = presence(me, place["lat"], place["lon"])
        fix_at = now - float(me.get("age_s") or 0)
        nearest = _nearest(state, lat, lon, now) if approach else None
        near = seen == "unknown" and dist is not None and dist <= VISIT_NEAR_M
        coming = (nearest is not None and nearest["moving"] and APPROACH_M < nearest["gap"]
                  and nearest["dist"] <= LOCATE_NEAR_M)
        if (near or coming or (seen == "there" and visit.get("there_since") is not None)) and not asked:
            asked = bool((asker or locate)(home))
        if seen == "there":
            since, last = visit.get("there_since"), visit.get("there_last")
            if since is None or last is None or fix_at - float(last) > VISIT_GAP_S:
                visit["there_since"] = visit["there_last"] = fix_at
            elif fix_at > float(last):
                visit["there_last"] = fix_at
                if fix_at - float(since) >= DWELL_S:
                    visit["verified_until"] = now + VERIFIED_S
                    visit["why"] = f"two fixes {round(fix_at - float(since))} s apart, about {dist} m away"
        elif seen == "away":
            visit.pop("there_since", None)
            visit.pop("there_last", None)
        if float(visit.get("verified_until") or 0) <= now:
            stopped = stopped_at(state, float(place["lat"]), float(place["lon"]), now)
            if stopped:
                visit["verified_until"] = now + VERIFIED_S
                visit["why"] = stopped
        about, said = None, ""
        if float(visit.get("verified_until") or 0) > now:
            said = str(visit.get("why") or "there")
        elif nearest is not None and nearest["gap"] <= APPROACH_M:
            about = nearest["dist"]
            said = f"approach, about {_metres(about)} m ({nearest['label']}, {ago(now - nearest['at'])})"
        if said and (send is not None or notify is not None):
            if notify is not None:
                ok = bool(notify(errand, about, now))
            elif send is not None:
                payload = cards_for(errand, about, now) if multi else card_for(errand, about)
                ok = bool(payload) and bool(send(payload))
            else:
                ok = False
            if ok:
                visit["carded"] = visit["noticed"] = now
                visit["notice_why"] = said
                visit.pop("verified_until", None)
                _disarm(visit, now)
                sent += 1
        with changing(home) as fresh:
            fresh.setdefault("visits", {})[errand["key"]] = visit
    return sent


# ---- area history -------------------------------------------------------------------------------

def town_of(lat: float, lon: float, get=None) -> str:
    try:
        found = (get or _get_json)(f"{NOMINATIM}/reverse?{urllib.parse.urlencode({'lat': lat, 'lon': lon, 'format': 'jsonv2', 'zoom': 12})}")
    except Exception:
        return ""
    address = (found or {}).get("address") or {}
    for key in ("city", "town", "village", "municipality", "suburb"):
        if address.get(key):
            return str(address[key])[:80]
    return ""


def sample_area(home: Path, now: float | None = None, get=None) -> str:
    """Once an hour: the town they're in, kept `AREA_KEEP_DAYS`."""
    now = time.time() if now is None else now
    state = load(home)
    if now - float(state.get("area_at") or 0) < AREA_EVERY_S:
        return ""
    me = where(home, now, state)
    town = town_of(me["lat"], me["lon"], get=get) if me.get("known") and float(me.get("accuracy_m") or 9999) <= 2000 else ""
    with changing(home) as fresh:
        fresh["area_at"] = now
        areas = [a for a in fresh.get("areas") or [] if now - float(a[0]) < AREA_KEEP_DAYS * 86400]
        if town:
            areas.append([now, town])
        fresh["areas"] = areas
    return town


def towns(home: Path, now: float | None = None, most: int = 3) -> list[dict]:
    """Their towns by hours there in the last 60 days, most first, each saying where it came from."""
    now = time.time() if now is None else now
    hours: dict[str, int] = {}
    for at, town in load(home).get("areas") or []:
        if now - float(at) < AREA_WINDOW_DAYS * 86400:
            hours[town] = hours.get(town, 0) + 1
    ranked = sorted(((n, t) for t, n in hours.items() if n >= AREA_MIN_HOURS), key=lambda nt: (-nt[0], nt[1]))
    return [{"value": t, "hours": n, "from": f"location history ({n} hours there in the last {AREA_WINDOW_DAYS} days)"}
            for n, t in ranked[:most]]


# ---- the loop -----------------------------------------------------------------------------------

def look(home: Path, store, now: float | None = None) -> int:
    """From the schedules' loop: HA read when due, an area sample, errand visits. Notices sent."""
    now = time.time() if now is None else now
    state = load(home)
    from . import home as sensed
    if now - float(sensed.load(home).get("read_at") or 0) < HA_EVERY_S:
        state["ha_read_at"] = now   # (home.py just read HA's states, these included)
    if now - float(state.get("ha_read_at") or 0) >= HA_EVERY_S:
        with changing(home) as fresh:
            fresh["ha_read_at"] = now
        try:
            ha_read(home, now=now)
        except Exception as error:
            with changing(home) as fresh:
                fresh["ha"] = {**(fresh.get("ha") or {}), "problem": str(error)[:200], "at": now}
    try:
        sample_area(home, now)
    except Exception:
        log.debug("redde-push: area sample failed", exc_info=True)

    def notify(errand: dict, dist: float | None, at: float) -> bool:
        return arrive(home, store, errand, dist, at)

    return visits(home, now, notify=notify)


#: The arrival notice's job id: it is kept on the phone as a briefing of this one job (`x` "brief",
#: `i`), so a tap opens it whole, its runs are one card in the deck, and Redde's own per-job choices
#: (Drawer Only, Don't Show) work on it.
ARRIVAL_JOB = "place-arrival"


def arrive(home: Path, store, errand: dict, dist: float | None = None, now: float | None = None) -> bool:
    """The one notification for an errand's place (fork, 2026-12-15): a briefing-style note (`k`
    "routine", `x` "brief", `i` ARRIVAL_JOB, `p` "default", no bot, no run session), so a tap opens
    it whole over the chat list (Redde's `Notifier.route`, `task == "brief"`), marked "now" (he asked
    for it). Then, only if it went, the check-off cards (`cards_for`) as an ideas note marked quiet
    (`z` "drawer": no sound, no banner), so Do It still checks the parcel off from Redde's deck. One
    buzz a visit. Whether the notice went.

    Fork, 2026-12-15 ("push plus cards"): by default the notice is Mr. Frog's instead (botchat.py:
    one notification, sent at once, whose tap opens his Bot Chat, where his cards follow); the
    above only with REDDE_ARRIVAL_BOTCHAT=off."""
    from . import botchat
    if botchat.on(home):
        return botchat.arrive(home, store, errand, dist, now)
    from . import core, gate, ideas, routines, trace
    now = time.time() if now is None else now
    said = notice_for(errand, dist, now)
    made = core.marked(core.routine_note("default", "", said["title"], said["body"], brief=ARRIVAL_JOB), "now")
    targets = store.unmuted(store.devices, routines.job_mute("default", ARRIVAL_JOB))   # (Don't Show on it)
    if not targets:
        trace.write(home, {"route": "failed", "code": "errand", "titles": [said["title"]],
                           "note": "no phone to notify", "gated": False})
        return False
    routines.quiet_if_drawer_only(store, "default", made)
    gate.screen_safely(home, made, ["errand"], "redde", now)   # ("now": passes, traced)
    sent = core.Pusher(store).send(targets, made)
    if sent:
        cards = cards_for(errand, dist, now)
        try:
            if cards:
                ideas.offer(store, home, "default", "Redde", cards, now=now, level="now", dialed=True,
                            kinds=["errand"], quiet=True)
        except Exception:
            log.debug("redde-push: the arrival's check-off cards didn't go", exc_info=True)
    trace.write(home, {"route": "loud" if sent else "failed", "code": "errand", "titles": [said["title"]],
                       "note": made.get("m") or "", "gated": False})
    return bool(sent)


def _gaps(gaps: list) -> dict:
    return ({"changes": len(gaps), "median_gap_s": round(median(gaps)), "max_gap_s": max(gaps)} if gaps
            else {"changes": 0})


def status(home: Path, now: float | None = None) -> dict:
    """What the status page and `/redde-push places` show: where they are, each provider with its age,
    accuracy, speed and whether it was used, how often each one's fix changes, by what they read
    (never an entity id; the `ha` part names the settings)."""
    now = time.time() if now is None else now
    state = load(home)
    me = where(home, now, state)
    fixes = state.get("fixes") or {}
    used = me.get("provider") if me.get("known") or me.get("settled") else None
    rows = []
    for provider, fix in sorted(fixes.items(), key=lambda pf: -float(pf[1].get("at") or 0)):
        speed = fix.get("speed")
        rows.append({"source": _label(provider, fix), "age": ago(now - float(fix.get("at") or 0)),
                     "accuracy_m": round(float(fix.get("acc") or 0)),
                     "speed_kmh": round(float(speed) * 3.6) if speed is not None else None,
                     "driving": bool(fix.get("driving")), "fresh": _fresh(fix, now),
                     "answering": fix.get("avail") is not False, "used": provider == used})
    measured = [{"source": _label(p, fixes.get(p)), "moving": _gaps(c.get("moving") or []),
                 "still": _gaps(c.get("still") or []), "unchanged_polls": int(c.get("same") or 0)}
                for p, c in (state.get("cadence") or {}).items()]
    shown = {k: v for k, v in me.items() if k not in ("provider", "providers")}
    return {"where": shown, "providers": rows, "measured": measured,
            "ha": state.get("ha") or {"problem": "not reached yet (HASS_URL / HASS_TOKEN in a profile's .env)"},
            "errands": [{"place": e["place"]["n"], "pinned": e["place"].get("lat") is not None,
                         "items": [i["text"] for i in e["items"]],
                         "notice": _notice(home, e, (state.get("visits") or {}).get(e["key"]) or {}, now)}
                        for e in errands(home)],
            "towns": towns(home, now)}


def _notice(home: Path, errand: dict, visit: dict, now: float) -> dict:
    """One errand place's notice, in plain words: armed or not, the last one and why."""
    noticed = float(visit.get("noticed") or visit.get("carded") or 0)
    shown = {"last": ago(now - noticed) if noticed else "none yet",
             "why": str(visit.get("notice_why") or visit.get("why") or "") if noticed else ""}
    if errand["place"].get("lat") is None:
        return {"armed": "no map pin, so no notice", **shown}
    if not approach_on(home):
        again = CARD_AGAIN_S - (now - float(visit.get("carded") or 0))
        return {"armed": "approach notice off (REDDE_PLACE_APPROACH=off): only once stopped or there"
                + (f", again in {round(again / 60)} min" if again > 0 else ""), **shown}
    if _armed(visit, now):
        armed = f"armed: notifies within {round(APPROACH_M)} m"
    elif visit.get("here_until"):
        armed = f"disarmed: they said they're there; re-arms once more than {round(REARM_M)} m from it"
    else:
        armed = f"disarmed: re-arms once more than {round(REARM_M)} m from it"
    wait = COOLDOWN_S - (now - float(visit.get("noticed") or 0))
    if wait > 0:
        armed += f"; no new notice for {max(1, round(wait / 60))} min"
    return {"armed": armed, **shown}


def slash(home: Path, words: list[str]) -> str:
    """`places`: where they are, by which source, and the errands waiting on a place."""
    return "redde-push places " + json.dumps(status(home), ensure_ascii=False)


# ---- the tool -----------------------------------------------------------------------------------

TOOLSET = "redde_ideas"
TOOL = "redde_errand"
DESCRIPTION = (
    "Errands tied to a place, kept on the user's own Redde lists (redde_list) with the place: 'get milk and eggs at "
    "Spar', 'remind me when I'm at the pharmacy'. When they are there, verified from their location (HA companion "
    "app, Life360, the car), the items come as one notification. 'add' (items, where: the place's name and town, or "
    "lat/lon from a maps lookup; list: which list, else their shopping list or a new one named for the place). "
    "'here' (where): they say they're at a place now: its open errands, and no arrival notification this visit. "
    "Never ask them to set a place up in the app, never Apple Reminders unless they ask. Start your reply with the "
    "answer's `say`; check items off with redde_list.")


def _shopping_list(home: Path, where_: str) -> str:
    from . import lists
    kept = lists.load(home)
    shopping = [k for k in kept if lists.look(k)["kind"] == "shopping"]
    if len(shopping) == 1:
        return shopping[0]["id"]
    named = next((k for k in kept if fold(k.get("title")) == fold(where_)), None)
    return named["id"] if named else ""


def errand(home: Path, args: dict, by: str = "default", **kw) -> dict:
    """`redde_errand`: what the tool answers."""
    from . import lists
    action = str(args.get("action") or "add")
    where_ = " ".join(str(args.get("where") or "").split())
    if action == "here":
        return here(home, where_)
    if action != "add":
        return {"error": "action is 'add' or 'here'"}
    items = lists._texts(args.get("items"))
    if not items or not where_:
        return {"error": "Give the items and `where` (the place's name and town)."}
    which = str(args.get("list") or "") or _shopping_list(home, where_)
    if which:
        said = lists.change(home, {"action": "add", "list": which, "items": items}, by=by)
        call = {"action": "add", "list": which}
    else:
        title = where_.split(",")[0][:40]
        said = lists.change(home, {"action": "make", "title": title, "kind": "shopping", "items": items}, by=by)
        call = {"action": "make"}
    return attach(home, {**call, "items": items, "where": where_, "lat": args.get("lat"), "lon": args.get("lon")},
                  said, **kw)


def register(ctx, home_of) -> None:
    """Offers `redde_errand`. The lists and places are the main home's, whichever bot asks."""
    from .calls import caller

    def handle(args, **kwargs) -> str:
        profile, root = caller(Path(home_of()))
        return json.dumps(errand(root, args if isinstance(args, dict) else {}, by=profile), ensure_ascii=False)

    schema = {"name": TOOL, "description": DESCRIPTION,
              "parameters": {"type": "object",
                             "properties": {"action": {"type": "string", "enum": ["add", "here"]},
                                            "items": {"type": "array", "items": {"type": "string"}},
                                            "where": {"type": "string"},
                                            "list": {"type": "string"},
                                            "lat": {"type": "number"}, "lon": {"type": "number"}},
                             "required": ["action", "where"]}}
    ctx.register_tool(name=TOOL, toolset=TOOLSET, schema=schema, handler=handle, emoji="📍")
