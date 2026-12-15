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
# Home Assistant, area history.
HA_EVERY_S = 60.0
AREA_EVERY_S = 3600.0
AREA_KEEP_DAYS = 400
AREA_WINDOW_DAYS = 60
AREA_MIN_HOURS = 3
HA_URLS = ("HASS_URL", "HA_URL", "HOME_ASSISTANT_URL", "HASS_SERVER")
HA_KEYS = ("HASS_TOKEN", "HA_TOKEN", "HOME_ASSISTANT_TOKEN", "HASS_ACCESS_TOKEN")
HA_PERSON = ("HASS_PERSON", "HA_PERSON", "REDDE_HA_PERSON")
NOMINATIM = "https://nominatim.openstreetmap.org"
#: Redde's own Places: what the app adds to the message it sends a bot on a crossing.
_CROSSED = re.compile(r"sent because the user just (arrived at|left) (.+?), as they set in Redde's Places", re.I)


# ---- the store ----------------------------------------------------------------------------------

def _path(home: Path) -> Path:
    return Path(home) / "redde-push" / FILE


@contextmanager
def _locked(home: Path):
    folder = Path(home) / "redde-push"
    folder.mkdir(parents=True, exist_ok=True)
    lock_path = str((folder / "places.lock").resolve())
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
    handle = open(os.open(folder / "places.lock", os.O_WRONLY | os.O_CREAT, 0o600), "w")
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


def offer(home: Path, provider: str, lat, lon, accuracy_m=None, at: float | None = None, speed=0.0) -> bool:
    """A fix from one provider ("ha:device_tracker.pixel", "tesla"); whether it was usable."""
    lat, lon = _num(lat), _num(lon)
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return False
    fix = {"lat": lat, "lon": lon, "acc": _num(accuracy_m) or 50.0, "at": float(at or time.time()),
           "speed": _num(speed) or 0.0}
    with changing(home) as state:
        fixes = state.setdefault("fixes", {})
        before = fixes.get(provider)
        if before and float(before.get("at") or 0) > fix["at"]:
            return False   # (an older one arriving late)
        fixes[provider] = fix
    return True


def _fresh(fix: dict, now: float) -> bool:
    age = now - float(fix.get("at") or 0)
    if age > (MAX_AGE_MOVING_S if float(fix.get("speed") or 0) > 1.0 else MAX_AGE_STILL_S):
        return False
    return float(fix.get("acc") or 9999) <= MAX_ACCURACY_M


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
        age = max(0.0, now - float(newest[1].get("at") or 0))
        return {"known": False, "stale": True, "age_s": round(age), "as_of": ago(age), "provider": newest[0],
                "note": f"The last location is from {ago(age)} ({newest[0]}), too old or rough to tell where they are."}
    provider, best = min(fresh, key=lambda pf: (float(pf[1].get("acc") or 9999), -float(pf[1].get("at") or 0)))
    age = max(0.0, now - float(best["at"]))
    return {"known": True, "lat": best["lat"], "lon": best["lon"], "accuracy_m": round(float(best["acc"])),
            "age_s": round(age), "as_of": ago(age), "provider": provider,
            "providers": sorted(p for p, _ in fresh)}


def presence(me: dict, lat, lon) -> tuple[str, str, int | None]:
    """(there | away | unknown, why, distance in m). "there": a fix at most 120 s old, accurate to
    50 m, its whole circle within 150 m; "away": as fresh and clearly outside; else unknown."""
    if lat is None or lon is None:
        return "unknown", "The place has no map pin, so I can't tell whether they're there.", None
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
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _owner(states: list[dict], wanted: str) -> dict | None:
    people = [s for s in states if str(s.get("entity_id") or "").startswith("person.")]
    if wanted:
        return next((p for p in people if p.get("entity_id") == wanted or fold(p.get("entity_id")) == fold(wanted)
                     or fold((p.get("attributes") or {}).get("friendly_name")) == fold(wanted)), None)
    tracked = [p for p in people if (p.get("attributes") or {}).get("device_trackers")]
    return tracked[0] if len(tracked) == 1 else (people[0] if len(people) == 1 else None)


def ha_read(home: Path, root: Path | None = None, now: float | None = None, fetch=None) -> int:
    """Reads the person's own entities from HA once: their person and each of its trackers, each a
    provider of its own. How many fixes were usable."""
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
        return 0
    by_id = {s.get("entity_id"): s for s in states}
    trackers = [by_id[t] for t in (person.get("attributes") or {}).get("device_trackers") or [] if t in by_id]
    usable, phones = 0, []
    for entity in [person] + trackers:
        attrs = entity.get("attributes") or {}
        entity_id = str(entity.get("entity_id") or "")
        at = _stamp(entity.get("last_updated")) or _stamp(entity.get("last_changed")) or now
        if offer(home, f"ha:{entity_id}", attrs.get("latitude"), attrs.get("longitude"), attrs.get("gps_accuracy"), at,
                 attrs.get("speed") or 0):
            usable += 1
        if entity_id.startswith("device_tracker.") and "life360" not in entity_id and attrs.get("source_type") == "gps":
            phones.append(entity_id.split(".", 1)[1])
    with changing(home) as state:
        state["ha"] = {"at": now, "person": person.get("entity_id"), "phones": phones}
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
        for item in kept.get("items") or []:
            place = item.get("place") or kept.get("place")
            if item.get("done") or not isinstance(place, dict) or not place.get("n"):
                continue
            entry = found.setdefault(_key(place), {"key": _key(place), "place": place, "items": []})
            row = {"list": kept.get("title"), "list_id": kept.get("id"), "id": item.get("id"),
                   "text": item.get("text")}
            if isinstance(item.get("parcel"), dict):
                row["parcel"] = item["parcel"]
            entry["items"].append(row)
    return list(found.values())


def _visit(state: dict, key: str) -> dict:
    return state.setdefault("visits", {}).setdefault(key, {})


def card_for(errand: dict) -> dict:
    """The card for being at an errand's place: taken, it checks the items off."""
    place = errand["place"]["n"]
    texts = [i["text"] for i in errand["items"]]
    lists_named = sorted({str(i["list"]) for i in errand["items"]})
    return {"title": f"At {place}: {', '.join(texts)}"[:60],
            "why": f"You're at {place}, and these are still on {', '.join(lists_named)}",
            "request": f"I got them at {place}: check off {', '.join(texts)} on {', '.join(lists_named)}"}


def cards_for(errand: dict) -> list[dict]:
    """One self-contained notification's cards for arriving at a place: one card for short errands,
    or one card per parcel/item (in a single push) so every locker code and deadline fits intact."""
    items = errand.get("items") or []
    place = errand["place"]["n"]
    if not items:
        return []
    has_parcels = any(isinstance(i.get("parcel"), dict) for i in items)
    if not has_parcels and (len(items) == 1 or len(f"At {place}: {', '.join(i['text'] for i in items)}") <= 60):
        return [card_for(errand)]
    cards = []
    for item in items[:5]:
        text = str(item.get("text") or "")
        list_name = str(item.get("list") or "Parcel pickups")
        parcel = item.get("parcel") if isinstance(item.get("parcel"), dict) else None
        if parcel and parcel.get("title"):
            # fork: parcels.py writes the card itself (courier, item or sender, locker, code, COD, deadline).
            why = str(parcel.get("why") or "")
            if len(why) + len(place) + 6 <= 120:
                why = f"{why} · at {place}" if why else f"At {place}"
            cards.append({"title": str(parcel["title"])[:60], "why": why[:120],
                          "request": f"Picked up at {place}: check off {text} on {list_name}"[:300]})
        elif parcel:
            courier = parcel.get("courier") or "Parcel"
            code = parcel.get("code")
            auth = parcel.get("auth_code")
            cod = parcel.get("cod")
            deadline = parcel.get("deadline_label") or parcel.get("deadline") or ""
            who = parcel.get("sender") or parcel.get("item") or ""
            title_parts = [courier]
            if code:
                title_parts.append(f"code {code}")
            elif auth:
                title_parts.append(f"auth {auth} (pay first)")
            if cod:
                title_parts.append(cod)
            title = " · ".join(title_parts)[:60]
            why_parts = [f"At {place}"]
            if who:
                why_parts.append(who)
            if deadline:
                why_parts.append(f"by {deadline}")
            if parcel.get("locker") and fold(parcel["locker"]) not in fold(place):
                why_parts.append(parcel["locker"])
            why = " · ".join(why_parts)[:120]
            request = f"Picked up at {place}: check off {text} on {list_name}"[:300]
            cards.append({"title": title, "why": why, "request": request})
        else:
            cards.append({"title": f"At {place}: {text}"[:60],
                          "why": f"You're at {place}, still on {list_name}"[:120],
                          "request": f"I got it at {place}: check off {text} on {list_name}"[:300]})
    return cards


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
            _visit(state, errand["key"])["here_until"] = now + HERE_QUIET_S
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


def visits(home: Path, now: float | None = None, asker=None, send=None, multi: bool = False) -> int:
    """Checks presence at each errand's place (Frog P2e). A card goes once a visit is verified and
    not already handled; `send(card) -> bool` (or `send(cards) -> bool` when `multi=True`). How many
    notifications went."""
    now = time.time() if now is None else now
    pending = errands(home)
    if not pending:
        return 0
    state = load(home)
    me = where(home, now, state)
    sent, asked = 0, False
    for errand in pending:
        place = errand["place"]
        visit = dict((state.get("visits") or {}).get(errand["key"]) or {})
        if float(visit.get("here_until") or 0) > now or now - float(visit.get("carded") or 0) < CARD_AGAIN_S:
            continue
        if place.get("lat") is None:
            continue
        seen, why, dist = presence(me, place["lat"], place["lon"])
        fix_at = now - float(me.get("age_s") or 0)
        near = seen == "unknown" and dist is not None and dist <= VISIT_NEAR_M
        if (near or (seen == "there" and visit.get("there_since") is not None)) and not asked:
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
        if float(visit.get("verified_until") or 0) > now and send is not None:
            payload = cards_for(errand) if multi else card_for(errand)
            if payload and send(payload):
                visit["carded"] = now
                visit.pop("verified_until", None)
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
    """From the schedules' loop: HA read when due, an area sample, errand visits. Cards sent."""
    from . import ideas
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

    def send(cards: list[dict]) -> bool:
        from . import trace
        cards = cards if isinstance(cards, list) else [cards]
        answer = ideas.offer(store, home, "default", "Redde", cards, level="now", dialed=True, kinds=["errand"])
        trace.write(home, {"route": "loud" if "sent" in answer else "failed", "code": "errand",
                           "titles": [c["title"] for c in cards], "note": answer.get("note") or "", "gated": False})
        return "sent" in answer

    return visits(home, now, send=send, multi=True)


def status(home: Path, now: float | None = None) -> dict:
    """What the status page and `/redde-push places` show: providers, their age and accuracy."""
    now = time.time() if now is None else now
    state = load(home)
    return {"where": where(home, now, state),
            "providers": {p: {"age": ago(now - float(f.get("at") or 0)), "accuracy_m": round(float(f.get("acc") or 0)),
                              "fresh": _fresh(f, now)} for p, f in (state.get("fixes") or {}).items()},
            "ha": state.get("ha") or {"problem": "not reached yet (HASS_URL / HASS_TOKEN in a profile's .env)"},
            "errands": [{"place": e["place"]["n"], "pinned": e["place"].get("lat") is not None,
                         "items": [i["text"] for i in e["items"]]} for e in errands(home)],
            "towns": towns(home, now)}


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
