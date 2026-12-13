"""The home, as sensed (fork, from Mr. Frog's HA connector and host health): Home Assistant's
states once a minute, read the way `places.py` reads the person's location (the same request), the
car's (`car.py`) and this machine's health, kept as facts for the rules (`rules.py`).

- Facts: `ha:<entity_id>` for people, doors, windows, locks, lights, covers, climate, alarm,
  weather and security sensors; `ha:house.occupied`; `ha:weather.today_min` and
  `ha:weather.precip_next_3h_mm` from the hourly forecast (every 30 min); `host:disk:/` and
  `host:memory` (percent free); `location:owner` (from `places.where`).
- A binary sensor that turned on within two minutes of HA's own start is marked `boot_artifact`:
  the rules treat it as unknown (Frog's garage-door lesson, 2026-12-08).
- HA's zones (`zone.*`) are the named places the rules' `near` / `left` use.
- Each source's health (`sources`): a source that stops answering is a quiet card, never a push.

Kept in the main home's `redde-push/sensed.json`.
"""
from __future__ import annotations

import fnmatch
import json
import logging
import os
import shutil
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

log = logging.getLogger("redde_push")

FILE = "sensed.json"
EVERY_S = 60.0
FORECAST_EVERY_S = 1800.0
STALE_S = 15 * 60.0
DOMAINS = {"person", "alarm_control_panel", "lock", "light", "cover", "climate", "weather"}
SENSOR_CLASSES = {"door", "window", "garage_door", "opening", "motion", "occupancy", "presence", "smoke", "moisture",
                  "gas", "safety", "lock", "tamper", "problem", "carbon_monoxide"}
KEEP_ATTRS = ("friendly_name", "device_class", "temperature", "current_temperature", "hvac_action",
              "unit_of_measurement", "latitude", "longitude", "gps_accuracy", "source")
#: Extra entities or globs the rules may read, from HASS_ENTITIES in a profile's .env (comma-separated).
EXTRA = ("HASS_ENTITIES", "HA_ENTITIES")


def _path(home: Path) -> Path:
    return Path(home) / "redde-push" / FILE


def load(home: Path) -> dict:
    try:
        kept = json.loads(_path(home).read_text())
        return kept if isinstance(kept, dict) else {}
    except Exception:
        return {}


@contextmanager
def changing(home: Path):
    path = _path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(os.open(path.parent / "sensed.lock", os.O_WRONLY | os.O_CREAT, 0o600), "w")
    try:
        try:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass
        state = load(home)
        yield state
        tmp = path.with_suffix(".new")
        tmp.write_text(json.dumps(state, ensure_ascii=False))
        tmp.replace(path)
    finally:
        handle.close()


def stamp(value) -> float | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def wanted(entity_id: str, attrs: dict, globs: list[str]) -> bool:
    if any(fnmatch.fnmatch(entity_id, g) for g in globs):
        return True
    domain = entity_id.split(".", 1)[0]
    if domain in DOMAINS or entity_id == "sensor.uptime":
        return True
    return domain == "binary_sensor" and attrs.get("device_class") in SENSOR_CLASSES


def note(facts: dict, subject: str, value, at: float, attrs: dict | None = None) -> None:
    """Keeps a fact; `changed_at` and `prev` move only when its value changes."""
    before = facts.get(subject)
    fact = {"subject": subject, "value": value, "at": at, "attrs": attrs or {}}
    if before is not None and before.get("value") == value:
        fact["changed_at"], fact["prev"] = before.get("changed_at", before.get("at")), before.get("prev")
    else:
        fact["changed_at"], fact["prev"] = at, (before or {}).get("value")
    facts[subject] = fact


def _globs(root: Path) -> list[str]:
    from . import envs
    found = envs.key(root, EXTRA) or ""
    return [g.strip() for g in found.split(",") if g.strip()]


def from_states(facts: dict, states: list[dict], now: float, globs: list[str]) -> dict:
    """HA's states into facts; the zones, by name."""
    boot = next((stamp(s.get("state")) for s in states if s.get("entity_id") == "sensor.uptime"), None)
    people, zones = {}, {}
    for state in states:
        entity_id = str(state.get("entity_id") or "")
        attrs_in = state.get("attributes") or {}
        if entity_id.startswith("zone.") and attrs_in.get("latitude") is not None:
            name = str(attrs_in.get("friendly_name") or entity_id.split(".", 1)[1])
            zones[name] = {"lat": attrs_in["latitude"], "lon": attrs_in["longitude"],
                           "radius_m": attrs_in.get("radius") or 100}
            continue
        if not entity_id or not wanted(entity_id, attrs_in, globs):
            continue
        value = state.get("state")
        changed = stamp(state.get("last_changed")) or stamp(state.get("last_updated")) or now
        attrs = {k: attrs_in[k] for k in KEEP_ATTRS if k in attrs_in}
        if entity_id.startswith("binary_sensor.") and value == "on" and boot is not None and abs(changed - boot) <= 120:
            attrs["boot_artifact"] = True
        before = facts.get(f"ha:{entity_id}")
        note(facts, f"ha:{entity_id}", value, now, attrs)
        if before is None or before.get("value") != value:
            facts[f"ha:{entity_id}"]["changed_at"] = changed
        if entity_id.startswith("person."):
            people[entity_id] = str(value)
    known = [v for v in people.values() if v not in ("unknown", "unavailable")]
    if known:
        note(facts, "ha:house.occupied", any(v == "home" for v in known), now, {"people": people})
    return zones


def forecast(facts: dict, response: dict, weather: str, now: float) -> None:
    hours = ((response or {}).get(weather) or {}).get("forecast") or []
    temps, rain = [], 0.0
    for hour in hours:
        at = stamp(hour.get("datetime"))
        if at is None:
            continue
        if at - now <= 12 * 3600 and hour.get("temperature") is not None:
            temps.append(float(hour["temperature"]))
        if 0 <= at - now < 3 * 3600 or (at <= now < at + 3600):
            rain += float(hour.get("precipitation") or 0)
    if temps:
        note(facts, "ha:weather.today_min", min(temps), now, {"from": weather})
    note(facts, "ha:weather.precip_next_3h_mm", round(rain, 1), now, {"from": weather})


def host(facts: dict, now: float) -> None:
    """This machine's disk and memory, percent free."""
    try:
        usage = shutil.disk_usage("/")
        note(facts, "host:disk:/", round(100 * usage.free / usage.total, 1), now)
    except OSError:
        pass
    try:
        info = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines() if ":" in line)
        total = float(info["MemTotal"].split()[0])
        free = float(info.get("MemAvailable", info["MemFree"]).split()[0])
        note(facts, "host:memory", round(100 * free / total, 1), now)
    except (OSError, KeyError, ValueError):
        pass


def source_ok(state: dict, source: str, now: float, error: str = "") -> None:
    sources = state.setdefault("sources", {})
    kept = sources.setdefault(source, {})
    if error:
        kept["error"] = error[:200]
    else:
        kept.update(ok_at=now, error="")


def stale(state: dict, now: float) -> list[dict]:
    """Sources that answered once and stopped: {id, stale_for_s}."""
    out = []
    for source, kept in (state.get("sources") or {}).items():
        ok = float(kept.get("ok_at") or 0)
        if ok and now - ok > STALE_S:
            out.append({"id": source, "stale_for_s": now - ok, "error": kept.get("error", "")})
    return out


def look(home: Path, now: float | None = None, fetch=None, call=None) -> dict:
    """One pass, when due: HA's states (shared with `places`), the forecast, the host, the owner's
    location. What it read."""
    from . import places
    now = time.time() if now is None else now
    if now - float(load(home).get("read_at") or 0) < EVERY_S and fetch is None:
        return {}
    cfg = places.ha(home)
    states = None
    error = ""
    if cfg is not None or fetch is not None:
        try:
            states = (fetch or (lambda: places._ha_request(cfg, "GET", "/api/states")))()
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
    if isinstance(states, list):
        try:
            places.ha_read(home, now=now, fetch=lambda: states)
        except Exception:
            log.debug("redde-push: places from HA failed", exc_info=True)
    response = None
    with changing(home) as state:
        state["read_at"] = now
        facts = state.setdefault("facts", {})
        if isinstance(states, list):
            state["zones"] = from_states(facts, states, now, _globs(home))
            source_ok(state, "ha", now)
            weather = next((s["entity_id"] for s in states if str(s.get("entity_id", "")).startswith("weather.")), "")
            due = now - float(state.get("forecast_at") or 0) >= FORECAST_EVERY_S
            if weather and due:
                state["forecast_at"] = now
                state["weather"] = weather
        elif error:
            source_ok(state, "ha", now, error)
        host(facts, now)
        me = places.where(home, now)
        if me.get("known"):
            note(facts, "location:owner", me.get("provider"), now, {"lat": me["lat"], "lon": me["lon"],
                                                                    "accuracy_m": me["accuracy_m"],
                                                                    "at": now - float(me.get("age_s") or 0)})
        weather, want_forecast = state.get("weather"), state.get("forecast_at") == now
    if want_forecast and weather and (cfg is not None or call is not None):
        try:
            response = (call or (lambda: places._ha_request(
                cfg, "POST", "/api/services/weather/get_forecasts?return_response",
                {"entity_id": weather, "type": "hourly"})))()
            response = (response or {}).get("service_response", response)
        except Exception:
            log.debug("redde-push: forecast failed", exc_info=True)
        if response:
            with changing(home) as state:
                forecast(state.setdefault("facts", {}), response, weather, now)
    return {"states": len(states) if isinstance(states, list) else 0, "error": error}


def offer_facts(home: Path, source: str, values: dict, now: float | None = None) -> None:
    """Facts from another source (`car.py`: `tesla:car1.battery_level` and the like)."""
    now = time.time() if now is None else now
    with changing(home) as state:
        facts = state.setdefault("facts", {})
        for subject, value in values.items():
            note(facts, subject, value, now)
        source_ok(state, source, now)


def call_service(home: Path, service: str, targets, data: dict | None = None) -> bool:
    """Runs one HA service (a household offer taken, a rule's button): `domain.service` on targets."""
    from . import places
    cfg = places.ha(home)
    domain, _, name = str(service).partition(".")
    if cfg is None or not domain or not name:
        return False
    targets = targets if isinstance(targets, list) else [targets]
    places._ha_request(cfg, "POST", f"/api/services/{domain}/{name}",
                       {**(data or {}), "entity_id": targets[0] if len(targets) == 1 else targets})
    return True
