"""Home routines (fork, from Mr. Frog's household module): what the household does by hand, learned
from Home Assistant's history, offered as one idea card when it's due ("The Living Room AC usually
gets switched on around 18:30… Turn it on now, cooling at 23 °C?"). Tapped, the plugin runs the
plan that was offered, exactly (its hash re-checked), after checking again that it still makes
sense. Nothing runs without that tap; a late tap does nothing.

- Only manual starts count (the logbook says who: a person, a wall switch; not an automation, not
  a script, not what this did itself). Enough days, most days of that kind, a tight time spread.
- Settings are never invented: an AC only with the mode and setpoint its last starts agreed on.
- Asked only when due, devices off and reachable, someone home, dark for lamps, not 23:00-08:00,
  not started or asked today, one question at a time; ignored ones rest it 3, 7, 14, 30 days.
- The card goes through `ideas.offer` and so the gate (`gate.py`); kept quiet there, it is not
  held against the routine.

Home Assistant as `places.ha` finds it (HASS_URL / HASS_TOKEN). HOUSEHOLD_HASS_USER_ID: the HA
user the plugin acts as, so its own starts are never learned as habits (a 3-minute guard
around what it ran covers it without one).
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.parse
from collections.abc import Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
import hashlib

log = logging.getLogger("redde_push")

WINDOW_DAYS = 14
DAYPARTS: dict[str, tuple[int, int]] = {"morning": (5 * 60, 11 * 60), "midday": (11 * 60, 16 * 60),
                                        "evening": (16 * 60, 23 * 60)}
MIN_DAYS = {"weekday": 5, "weekend": 3}
MIN_COVERAGE = 0.7          # of the days of that kind in the window, how many had a manual start
SPREAD_MINUTES = 45         # a start counts as "at the usual time" within this of the median
MIN_TIGHT_SHARE = 0.75      # of the days, how many must be at the usual time
SETTINGS_LOOKBACK = 3       # the last N starts must agree on mode and setpoint
SETTLE_SECONDS = 120        # the setpoint is read this long after the unit went on (people adjust it)
ORIGIN_TOLERANCE_S = 10
EXECUTED_GUARD_S = 180      # a start this close to something we did ourselves is ours, not theirs

INACTIVE = frozenset({"off", "unavailable", "unknown"})
PERSON, DEVICE, AUTOMATION, OURS, UNKNOWN = "person", "device", "automation", "ours", "unknown"
MANUAL = frozenset({PERSON, DEVICE})


@dataclass(frozen=True)
class Start:
    entity_id: str
    at: datetime                 # aware, UTC
    mode: str | None             # climate: the hvac mode it went into; light: None
    setpoint: float | None


@dataclass(frozen=True)
class Routine:
    entity_id: str
    domain: str
    daypart: str
    day_class: str               # weekday | weekend
    days: int                    # distinct days with a manual start in this daypart
    eligible_days: int           # days of this kind in the window
    p25: int                     # minutes after local midnight
    median: int
    p90: int
    through: datetime            # the latest manual start behind it
    settings: dict[str, Any] | None   # climate: {"hvac_mode", "temperature"}; light: {}; None = not actionable

    @property
    def key(self) -> str:
        return f"{self.entity_id}|{self.daypart}|{self.day_class}"


def parse_ts(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def day_class(day: date) -> str:
    return "weekday" if day.weekday() < 5 else "weekend"


def minutes_of_day(moment: datetime, tz=None) -> int:
    local = moment.astimezone(tz)
    return local.hour * 60 + local.minute


def daypart_of(minute: int) -> str | None:
    return next((name for name, (low, high) in DAYPARTS.items() if low <= minute < high), None)


def _active(domain: str, state: str) -> bool:
    return state == "on" if domain == "light" else state not in INACTIVE


# --- history -> starts ----------------------------------------------------------------------------------
def starts_from_history(entity_id: str, rows: Sequence[dict[str, Any]]) -> list[Start]:
    """Every off -> on transition. A return from `unavailable` is a reconnect, not a start."""
    domain = entity_id.split(".", 1)[0]
    parsed = [(parse_ts(r.get("last_changed")), r) for r in rows]
    series = sorted(((at, r) for at, r in parsed if at is not None), key=lambda item: item[0])
    out: list[Start] = []
    for index in range(1, len(series)):
        before, (at, row) = series[index - 1][1], series[index]
        if str(before.get("state")) != "off" or not _active(domain, str(row.get("state"))):
            continue
        mode = str(row["state"]) if domain == "climate" else None
        setpoint = None
        if domain == "climate":
            # The setpoint people ended up with, not the one the unit woke up with.
            settled = row
            for later_at, later in series[index:]:
                if (later_at - at).total_seconds() > SETTLE_SECONDS or not _active(domain, str(later.get("state"))):
                    break
                settled = later
            value = (settled.get("attributes") or {}).get("temperature")
            setpoint = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
        out.append(Start(entity_id, at, mode, setpoint))
    return out


def origins_from_logbook(
    rows: Iterable[dict[str, Any]], own_user_ids: Iterable[str] = (),
) -> list[tuple[datetime, str]]:
    """Who caused each logged change. Unknown context is never read as manual, and neither is anything done by
    one of `own_user_ids` (our own Home Assistant login): an offer that was said yes to is not a household habit."""
    ours = frozenset(own_user_ids)
    out: list[tuple[datetime, str]] = []
    for row in rows:
        at = parse_ts(row.get("when"))
        if at is None:
            continue
        kind = str(row.get("context_event_type") or "")
        if row.get("context_user_id") and row["context_user_id"] in ours:
            origin = OURS
        elif kind in ("automation_triggered", "script_started"):
            origin = AUTOMATION
        elif row.get("context_user_id"):
            origin = PERSON
        elif kind == "call_service":
            origin = AUTOMATION          # a service call nobody signed in for: a script or integration
        elif not kind and not row.get("context_domain") and not row.get("context_entity_id"):
            origin = DEVICE              # no context at all: the device itself (wall switch, remote)
        else:
            origin = UNKNOWN
        out.append((at, origin))
    return sorted(out, key=lambda item: item[0])


def origin_at(origins: Sequence[tuple[datetime, str]], at: datetime) -> str:
    best = min(origins, key=lambda item: abs((item[0] - at).total_seconds()), default=None)
    if best is None or abs((best[0] - at).total_seconds()) > ORIGIN_TOLERANCE_S:
        return UNKNOWN
    return best[1]


def manual_starts(starts: Iterable[Start], origins: Sequence[tuple[datetime, str]],
                  executed: Sequence[datetime] = ()) -> list[Start]:
    guard = timedelta(seconds=EXECUTED_GUARD_S)
    return [s for s in starts
            if origin_at(origins, s.at) in MANUAL and not any(abs(s.at - done) <= guard for done in executed)]


# --- starts -> routines -------------------------------------------------------------------------------------
def _percentile(ordered: Sequence[int], share: float) -> int:
    position = (len(ordered) - 1) * share
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return round(ordered[low] + (ordered[high] - ordered[low]) * (position - low))


def _eligible_days(now: datetime, tz, window_days: int) -> dict[str, int]:
    today = now.astimezone(tz).date()
    counts = {"weekday": 0, "weekend": 0}
    for back in range(1, window_days + 1):     # finished days only
        counts[day_class(today - timedelta(days=back))] += 1
    return counts


def _agreed_settings(domain: str, starts: Sequence[Start]) -> dict[str, Any] | None:
    if domain == "light":
        return {}
    recent = sorted(starts, key=lambda s: s.at)[-SETTINGS_LOOKBACK:]
    if len(recent) < SETTINGS_LOOKBACK:
        return None
    distinct = {(s.mode, s.setpoint) for s in recent}
    if len(distinct) != 1:
        return None
    mode, setpoint = distinct.pop()
    if not mode or mode in INACTIVE or setpoint is None:
        return None
    return {"hvac_mode": mode, "temperature": setpoint}


def routines_for(entity_id: str, manual: Sequence[Start], now: datetime, *,
                 tz=None, window_days: int = WINDOW_DAYS) -> list[Routine]:
    domain = entity_id.split(".", 1)[0]
    since = now - timedelta(days=window_days)
    today = now.astimezone(tz).date()
    recent = [s for s in manual if since <= s.at and s.at.astimezone(tz).date() < today]
    eligible = _eligible_days(now, tz, window_days)
    found: list[Routine] = []
    for part in DAYPARTS:
        in_part = [s for s in recent if daypart_of(minutes_of_day(s.at, tz)) == part]
        for kind in ("weekday", "weekend"):
            first_by_day: dict[date, Start] = {}
            for s in sorted((s for s in in_part if day_class(s.at.astimezone(tz).date()) == kind), key=lambda s: s.at):
                first_by_day.setdefault(s.at.astimezone(tz).date(), s)
            days = len(first_by_day)
            if days < MIN_DAYS[kind] or days < MIN_COVERAGE * eligible[kind]:
                continue
            minutes = sorted(minutes_of_day(s.at, tz) for s in first_by_day.values())
            median = _percentile(minutes, 0.5)
            if sum(abs(m - median) <= SPREAD_MINUTES for m in minutes) < MIN_TIGHT_SHARE * days:
                continue
            settings = _agreed_settings(domain, [s for s in in_part if s.entity_id == entity_id])
            found.append(Routine(entity_id, domain, part, kind, days, eligible[kind],
                                 _percentile(minutes, 0.25), median, _percentile(minutes, 0.9),
                                 max(s.at for s in first_by_day.values()), settings))
    return found


# ---- plan
# Units this path may start: a climate unit or a lamp, never a camera or the car.
AC_ENTITY = re.compile(r"^climate\.[a-z0-9_]+$")
LIGHT_ENTITY = re.compile(r"^light\.[a-z0-9_]+$")
HVAC_MODES = frozenset({"heat", "cool", "heat_cool", "auto", "dry", "fan_only"})
SETPOINT_RANGE = (16.0, 30.0)
FORBIDDEN_FRAGMENTS = ("camera", "tesla", "model_3", "model_y", "model_s", "model_x", "vehicle")   # (the car is not an AC)


class PlanError(ValueError):
    """The plan asks for something this path never does."""


@dataclass(frozen=True)
class Step:
    domain: str
    service: str
    entity_id: str
    data: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {"domain": self.domain, "service": self.service, "entity_id": self.entity_id, "data": dict(self.data)}


@dataclass(frozen=True)
class Plan:
    steps: tuple[Step, ...]

    @property
    def entities(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(step.entity_id for step in self.steps))

    def as_dict(self) -> dict[str, Any]:
        return {"steps": [step.as_dict() for step in self.steps]}

    def canonical(self) -> str:
        return json.dumps(self.as_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=True)

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.canonical().encode("utf-8")).hexdigest()

    @classmethod
    def from_json(cls, text: str) -> Plan:
        raw = json.loads(text)
        return cls(tuple(Step(s["domain"], s["service"], s["entity_id"], dict(s.get("data") or {}))
                         for s in raw["steps"]))


def check_step(step: Step) -> None:
    target = step.entity_id
    if any(part in target for part in FORBIDDEN_FRAGMENTS) or target.split(".", 1)[-1] in ("all", "*"):
        raise PlanError(f"{target} is outside what an offer may touch")
    if (step.domain, step.service) == ("light", "turn_on"):
        if not LIGHT_ENTITY.fullmatch(target) or step.data:
            raise PlanError("a lamp is only ever switched on, with no other setting")
    elif (step.domain, step.service) == ("climate", "set_hvac_mode"):
        if (not AC_ENTITY.fullmatch(target) or set(step.data) != {"hvac_mode"}
                or step.data["hvac_mode"] not in HVAC_MODES):
            raise PlanError("an AC mode must be one the household used, on a known AC")
    elif (step.domain, step.service) == ("climate", "set_temperature"):
        value = step.data.get("temperature")
        if (not AC_ENTITY.fullmatch(target) or set(step.data) != {"temperature"}
                or isinstance(value, bool) or not isinstance(value, (int, float))
                or not SETPOINT_RANGE[0] <= value <= SETPOINT_RANGE[1]):
            raise PlanError("an AC setpoint must be a number in the normal range, on a known AC")
    else:
        raise PlanError(f"{step.domain}.{step.service} is not something an offer may do")


def check_plan(plan: Plan) -> Plan:
    if not plan.steps or len(plan.entities) > 4:
        raise PlanError("an offer covers between one and four devices")
    for step in plan.steps:
        check_step(step)
    return plan


def plan_for(entity_id: str, settings: dict[str, Any]) -> list[Step]:
    """The steps that realise a routine's learned settings. No settings, no plan: nothing is guessed."""
    domain = entity_id.split(".", 1)[0]
    if domain == "light":
        return [Step("light", "turn_on", entity_id, {})]
    if domain == "climate" and settings.get("hvac_mode") and settings.get("temperature") is not None:
        return [Step("climate", "set_hvac_mode", entity_id, {"hvac_mode": settings["hvac_mode"]}),
                Step("climate", "set_temperature", entity_id, {"temperature": settings["temperature"]})]
    raise PlanError(f"no learned settings for {entity_id}")


# ---- offers
DECLINED, EXPIRED, PENDING, UNDELIVERED = "declined", "expired", "pending", "undelivered"

LEAD_MINUTES = 15            # ask this long before the earliest usual start
GRACE_MINUTES = 20           # and stop asking this long after the latest usual one
TTL_MINUTES = 20             # an unanswered question lapses; a late yes does nothing
MAX_DEVICES = 3
GROUP_SPREAD_MINUTES = 40    # devices started together are asked about together
HELD_RETRY_MINUTES = 30      # a question the shared budget held is retried no sooner than this
HISTORY_DAYS = 60            # how far back answers are read: the longest rest below is 30 days
# Every "no" or ignored question in a row makes the next rest longer. One dismissal only rests the routine for
# the rest of that day; a yes (or anything that actually ran) starts the count again.
REST_LADDER_DAYS = {2: 3, 3: 7, 4: 14}
REST_LADDER_MAX_DAYS = 30


@dataclass(frozen=True)
class Candidate:
    plan: Plan
    routines: tuple[Routine, ...]
    question: str
    yes_say: str
    no_say: str
    ttl_s: float


@dataclass
class Decision:
    candidate: Candidate | None = None
    skipped: list[tuple[str, str]] = field(default_factory=list)    # (routine, plain reason), for dry runs


# --- plain words ------------------------------------------------------------------------------------------
def label_of(state: Mapping[str, Any] | None, entity_id: str) -> str:
    """A room or lamp name the owner would say aloud. An AC drops the brand and its unit number; a lamp keeps
    its own number (bulb 3 is not bulb 5) and only loses a trailing "light"."""
    domain, _, slug = entity_id.partition(".")
    name = str(((state or {}).get("attributes") or {}).get("friendly_name") or "").strip() or slug
    name = " ".join(name.replace("_", " ").split())
    if domain == "climate":
        name = re.sub(r"\b(midea|ac|climate)\b", " ", name, flags=re.I)
        name = re.sub(r"\s+\d+\s*$", "", " ".join(name.split()))
    else:
        name = re.sub(r"\s+lights?\s*$", "", name, flags=re.I)
    return " ".join(name.split()).title() or slug.replace("_", " ")


def clock(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _join(items: Sequence[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _mode_words(settings: Mapping[str, Any]) -> str:
    mode = {"heat": "heating", "cool": "cooling", "auto": "auto mode", "heat_cool": "auto mode"}.get(
        str(settings["hvac_mode"]), str(settings["hvac_mode"]).replace("_", " "))
    value = settings["temperature"]
    return f"{mode} at {value:g} °C"


def build_question(routines: Sequence[Routine], states: Mapping[str, Mapping[str, Any]]) -> tuple[str, str, str]:
    """(question, yes_say, no_say). Names are room or lamp names; no identifiers reach the owner."""
    names = [label_of(states.get(r.entity_id), r.entity_id) for r in routines]
    lead = routines[0]
    many = len(routines) > 1
    kind = "weekdays" if lead.day_class == "weekday" else "weekend days"
    usual_minute = sorted(r.median for r in routines)[len(routines) // 2]
    usual = f"around {clock(usual_minute)}, on {lead.days} of the last {lead.eligible_days} {kind}"
    if lead.domain == "climate":
        settings = [r.settings or {} for r in routines]
        shared = all(setting == settings[0] for setting in settings)
        subject = _join([f"the {n} AC" for n in names])
        what = f"{subject} {'usually get' if many else 'usually gets'} switched on {usual}."
        how = _mode_words(settings[0]) if shared else _join(
            [f"{name} {_mode_words(setting)}" for name, setting in zip(names, settings, strict=True)])
        ask = f"Turn {'them' if many else 'it'} on now, {how}?"
    else:
        subject = _join([f"the {n} light" for n in names])
        what = f"{subject} {'usually go' if many else 'usually goes'} on {usual}."
        ask = f"Turn {'them' if many else 'it'} on now?"
    pronoun = "them" if many else "it"
    return (f"{what[0].upper()}{what[1:]} {'They are' if many else 'It is'} off right now. {ask}",
            f"Yes, turn {pronoun} on.", f"No, leave {pronoun} off.")


# --- gates ------------------------------------------------------------------------------------------------
def someone_home(states: Mapping[str, Mapping[str, Any]]) -> bool | None:
    """True/False from the person entities, None when there are none to read (fail closed upstream)."""
    people = [s for eid, s in states.items() if eid.startswith("person.")]
    if not people:
        return None
    return any(s.get("state") == "home" for s in people)


def live_refusal(plan: Plan, states: Mapping[str, Mapping[str, Any]], *, now: datetime,
                 for_offer: bool, tz=None) -> str | None:
    """Why this plan must not run (or be offered) right now, in plain words, or None when it may.

    Used twice with the same rules: when deciding to ask, and again immediately before executing a yes.
    Quiet hours only restrain *asking*; an owner who answers at 23:05 has decided.
    """
    for entity in plan.entities:
        state = states.get(entity)
        if state is None:
            return f"{label_of(None, entity)} is not known to Home Assistant"
        value = state.get("state")
        if value in ("unavailable", "unknown"):
            return f"{label_of(state, entity)} is not reachable"
        if value != "off":
            return f"{label_of(state, entity)} is already on"
    home = someone_home(states)
    if home is None:
        return "nobody's presence can be read"
    if not home:
        return "nobody is home"
    sunlight = (states.get("sun.sun") or {}).get("state")
    if any(e.startswith("light.") for e in plan.entities) and sunlight != "below_horizon":
        return "it is still daylight"
    if for_offer and not 8 <= now.astimezone(tz).hour < 23:
        return "it is quiet hours"
    return None


def _window(routine: Routine) -> tuple[int, int]:
    start = routine.p25 - LEAD_MINUTES
    end = min(routine.p90 + GRACE_MINUTES, DAYPARTS[routine.daypart][1] - 1)
    return start, end


def is_due(routine: Routine, now: datetime, tz=None) -> bool:
    local = now.astimezone(tz)
    minute = minutes_of_day(now, tz)
    start, end = _window(routine)
    return (routine.day_class == day_class(local.date()) and daypart_of(minute) == routine.daypart
            and start <= minute <= end)


def rest_days(dismissals_in_a_row: int) -> int:
    return 0 if dismissals_in_a_row < 2 else REST_LADDER_DAYS.get(dismissals_in_a_row, REST_LADDER_MAX_DAYS)


def cooldown_reason(history: Sequence[tuple[float, str]], now: datetime, tz=None) -> str | None:
    """Why this routine must not be asked about now. `history` is newest first: (created, status) as stored.

    A question the owner dismissed or let lapse counts against it, and the rest grows with each one in a row
    (3, 7, 14, then 30 days). A question that never reached him (held by the budget) does not count, but is not
    retried at once either.
    """
    today = now.astimezone(tz).date()
    for created, status in history:
        if status == UNDELIVERED and now.timestamp() - created < HELD_RETRY_MINUTES * 60:
            return "held a moment ago"
    counted = [(created, status) for created, status in history if status != UNDELIVERED]
    for created, _ in counted:
        if datetime.fromtimestamp(created, tz).date() == today:
            return "already asked today"
    # An unanswered question that has lapsed counts as dismissed, whatever the row still says.
    dismissed = 0
    for _, status in counted:
        if status not in (DECLINED, EXPIRED, PENDING):
            break
        dismissed += 1
    rest = rest_days(dismissed)
    if rest and now.timestamp() - counted[0][0] < rest * 86400:
        return f"resting {rest} days after {dismissed} dismissals in a row"
    return None


def drop_covered_members(routines: Iterable[Routine], states: Mapping[str, Mapping[str, Any]]) -> list[Routine]:
    """A lamp that belongs to a group we may also ask about is not asked separately."""
    routines = list(routines)
    groups = {r.entity_id: set((states.get(r.entity_id) or {}).get("attributes", {}).get("entity_id") or [])
              for r in routines}
    covered = {member for members in groups.values() for member in members}
    return [r for r in routines if r.entity_id not in covered or groups[r.entity_id]]


def decide(routines: Sequence[Routine], states: Mapping[str, Mapping[str, Any]], *, now: datetime,
           histories: Mapping[str, Sequence[tuple[float, str]]], started_today: set[str],
           another_open: bool, tz=None) -> Decision:
    decision = Decision()
    if another_open:
        decision.skipped.append(("-", "another question is still open"))
        return decision
    ready: list[tuple[Routine, list[Step]]] = []
    for routine in drop_covered_members(routines, states):
        if routine.settings is None:
            decision.skipped.append((routine.key, "no settings the household agreed on, so nothing to offer"))
            continue
        if not is_due(routine, now, tz):
            continue
        if routine.entity_id in started_today:
            decision.skipped.append((routine.key, "already started today"))
            continue
        rest = cooldown_reason(histories.get(routine.key, ()), now, tz)
        if rest:
            decision.skipped.append((routine.key, rest))
            continue
        try:
            steps = plan_for(routine.entity_id, routine.settings)
            refusal = live_refusal(check_plan(Plan(tuple(steps))), states, now=now, for_offer=True, tz=tz)
        except PlanError as error:
            decision.skipped.append((routine.key, str(error)))
            continue
        if refusal:
            decision.skipped.append((routine.key, refusal))
            continue
        ready.append((routine, steps))
    if not ready:
        return decision
    # Only one question is open at a time and the shared budget spaces them out, so the first one must be the one
    # that matters most: an AC before a lamp, then whichever routine is closest to its usual time (past or coming).
    minute = minutes_of_day(now, tz)
    ready.sort(key=lambda item: (item[0].domain != "climate", abs(item[0].median - minute), item[0].entity_id))
    first = ready[0][0]
    group = [item for item in ready if item[0].domain == first.domain
             and abs(item[0].median - first.median) <= GROUP_SPREAD_MINUTES][:MAX_DEVICES]
    plan = check_plan(Plan(tuple(step for _, steps in group for step in steps)))
    chosen = tuple(r for r, _ in group)
    question, yes_say, no_say = build_question(chosen, states)
    until = min(_window(r)[1] for r in chosen) - minutes_of_day(now, tz)
    ttl = max(5, min(TTL_MINUTES, until)) * 60.0
    decision.candidate = Candidate(plan, chosen, question, yes_say, no_say, ttl)
    return decision


# ---- Redde: state, the schedules' loop, the tap ------------------------------------------------

FILE = "household.json"
EVERY_S = 300.0
MINE_EVERY_S = 4 * 3600.0
MINE_PER_PASS = 6   # (devices whose history is read in one pass: a big house is learned over a few)
OFFERS_KEPT_DAYS = HISTORY_DAYS
TAG = "home routine offer"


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
    handle = open(os.open(path.parent / "household.lock", os.O_WRONLY | os.O_CREAT, 0o600), "w")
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


def _rows(value) -> list[dict]:
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _routine_from(raw: dict) -> Routine:
    return Routine(raw["entity_id"], raw["domain"], raw["daypart"], raw["day_class"], int(raw["days"]),
                   int(raw["eligible_days"]), int(raw["p25"]), int(raw["median"]), int(raw["p90"]),
                   parse_ts(raw["through"]) or datetime.now(UTC), raw.get("settings"))


def _routine_to(r: Routine) -> dict:
    return {"entity_id": r.entity_id, "domain": r.domain, "daypart": r.daypart, "day_class": r.day_class,
            "days": r.days, "eligible_days": r.eligible_days, "p25": r.p25, "median": r.median, "p90": r.p90,
            "through": r.through.isoformat(), "settings": r.settings}


def eligible(entity: str) -> bool:
    return bool((AC_ENTITY.fullmatch(entity) or LIGHT_ENTITY.fullmatch(entity))
                and not any(part in entity for part in FORBIDDEN_FRAGMENTS))


def mine(get, entity: str, now: datetime, own_user_ids: Iterable[str], executed: Sequence[datetime],
         tz=None) -> list[Routine]:
    """Two weeks of one device's history and logbook → its routines. `get(path) -> json`."""
    start = (now - timedelta(days=WINDOW_DAYS + 1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    end = urllib.parse.quote(now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    history = get(f"/api/history/period/{start}?end_time={end}&filter_entity_id={entity}")
    if not isinstance(history, list):
        raise ValueError("Home Assistant returned invalid history")
    starts = starts_from_history(entity, _rows(history[0]) if history else [])
    origins = origins_from_logbook(_rows(get(f"/api/logbook/{start}?end_time={end}&entity={entity}")), own_user_ids)
    return routines_for(entity, manual_starts(starts, origins, executed), now, tz=tz)


def _histories(offers: list[dict], now: float, home: Path) -> tuple[dict, bool]:
    """Per routine key, newest first: (created, status). And whether a question is still open."""
    from . import gate, trace
    receipts = trace.read(home, now - HISTORY_DAYS * 86400)
    histories: dict[str, list[tuple[float, str]]] = {}
    another_open = False
    for offer in sorted(offers, key=lambda o: -float(o["created"])):
        status = offer["status"]
        if status == PENDING and float(offer["due"]) <= now:
            routed = [r.get("route") for r in receipts if gate.request_id(offer["request"]) in (r.get("reqs") or [])]
            status = UNDELIVERED if routed and routed[-1] == "quiet" else EXPIRED
        if status == PENDING:
            another_open = True
        for key in offer["keys"]:
            histories.setdefault(key, []).append((float(offer["created"]), status))
    return histories, another_open


def step(home: Path, get, now: float | None = None, send=None, clear=None, tz=None,
         own_user_ids: Iterable[str] = ()) -> dict:
    """One pass: lapse old questions (taking their cards off), learn routines when due, ask at most
    one. `get(path)` reads HA; `send(card) -> note id`; `clear(note_id)`. What it did."""
    now = time.time() if now is None else now
    moment = datetime.fromtimestamp(now, UTC)
    states = {r["entity_id"]: r for r in _rows(get("/api/states")) if r.get("entity_id")}
    midnight = moment.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    with changing(home) as state:
        offers = [o for o in state.get("offers") or [] if now - float(o["created"]) < OFFERS_KEPT_DAYS * 86400]
        for offer in offers:
            if offer["status"] == PENDING and float(offer["due"]) <= now:
                if offer.get("note") and clear:
                    clear(offer["note"])
                histories, _ = _histories([offer], now, home)
                offer["status"] = histories[offer["keys"][0]][0][1] if offer["keys"] else EXPIRED
        day = midnight.date().isoformat()
        started = set(state.get("started") or []) if state.get("day") == day else set()
        executed = [datetime.fromtimestamp(t, UTC) for t in state.get("executed") or []]
        cache = state.setdefault("routines", {})
        found: list[Routine] = []
        mined = 0
        for entity, row in states.items():
            if not eligible(entity):
                continue
            changed = parse_ts(row.get("last_changed"))
            if row.get("state") not in INACTIVE or (changed is not None and changed >= midnight):
                started.add(entity)
                continue
            if row.get("state") != "off" or entity in started:
                continue
            kept = cache.get(entity) or {}
            if now - float(kept.get("at") or 0) >= MINE_EVERY_S and mined < MINE_PER_PASS:
                mined += 1
                try:
                    kept = {"at": now, "found": [_routine_to(r) for r in mine(get, entity, moment, own_user_ids,
                                                                              executed, tz)]}
                except Exception as error:
                    kept = {"at": now, "found": kept.get("found") or [], "error": str(error)[:200]}
                cache[entity] = kept
            found += [_routine_from(r) for r in kept.get("found") or []]
        histories, another_open = _histories(offers, now, home)
        decision = decide(found, states, now=moment, histories=histories, started_today=started,
                          another_open=another_open, tz=tz)
        asked = None
        if decision.candidate is not None:
            asked = card_of(decision.candidate, now)
            asked["note"] = (send(card(asked)) if send else "") or ""
            offers.append(asked)
        state.update(offers=offers, day=day, started=sorted(started), polled=now,
                     skipped=decision.skipped[-20:])
    return {"asked": asked, "skipped": decision.skipped, "routines": len(found)}


def card_of(candidate: Candidate, now: float) -> dict:
    """The offer as kept: its id, the exact plan and its hash, and the request its button sends."""
    ident = hashlib.sha256(f"{candidate.plan.digest}{now}".encode()).hexdigest()[:8]
    return {"id": ident, "created": now, "due": now + candidate.ttl_s, "status": PENDING,
            "keys": [r.key for r in candidate.routines], "plan": candidate.plan.as_dict(),
            "digest": candidate.plan.digest, "question": candidate.question,
            "request": f"{candidate.yes_say} ({TAG} {ident})"}


def card(offer: dict) -> dict:
    return {"title": offer["question"], "request": offer["request"],
            "why": "What you usually do by hand around now; nothing happens unless you tap it"}


def took(home: Path, message, get, call, now: float | None = None, tz=None) -> str:
    """`pre_llm_call`: the person tapped an offer's button. Runs its plan when it still stands;
    the note for the agent either way ("" when the message isn't one)."""
    text = message if isinstance(message, str) else " ".join(
        str(p.get("text") or "") for p in message if isinstance(p, dict)) if isinstance(message, list) else ""
    found = re.search(rf"\({TAG} ([0-9a-f]{{8}})\)", text or "")
    if not found:
        return ""
    now = time.time() if now is None else now
    with changing(home) as state:
        offer = next((o for o in state.get("offers") or [] if o.get("id") == found.group(1)), None)
        if offer is None:
            return "redde-push: that home routine offer isn't known here any more, so nothing was switched on."
        if offer["status"] != PENDING or float(offer["due"]) <= now:
            return ("redde-push: that home routine offer had lapsed, so nothing was switched on. Ask whether "
                    "they still want it before doing anything.")
        try:
            plan = check_plan(Plan.from_json(json.dumps(offer["plan"])))
            if plan.digest != offer.get("digest"):
                raise PlanError("the plan changed since it was offered")
            states = {r["entity_id"]: r for r in _rows(get("/api/states")) if r.get("entity_id")}
            refusal = live_refusal(plan, states, now=datetime.fromtimestamp(now, UTC), for_offer=False, tz=tz)
        except Exception as error:
            refusal = str(error) or type(error).__name__
        if refusal:
            offer["status"] = "refused"
            return f"redde-push: didn't switch it on after all: {refusal}. Tell them in a few words."
        done = []
        offer["status"] = "taken"
        for s in plan.steps:
            try:
                call(f"{s.domain}.{s.service}", [s.entity_id], dict(s.data))
            except Exception as error:
                offer["status"] = "failed"
                return (f"redde-push: Home Assistant refused {s.domain}.{s.service} on {s.entity_id} ({error})"
                        + (f" after {'; '.join(done)}" if done else "") + ". Tell them; they may want to do it by hand.")
            done.append(f"{s.domain}.{s.service} {s.entity_id}" + (f" {s.data}" if s.data else ""))
        state["executed"] = [t for t in state.get("executed") or [] if now - t < 2 * 86400] + [now]
        state.setdefault("started", [])
        state["started"] = sorted(set(state["started"]) | set(plan.entities))
    return ("redde-push already did it (" + "; ".join(done) + "). Confirm in a few words; don't call Home "
            "Assistant for it again.")


def _ha(home: Path):
    from . import places
    cfg = places.ha(home)
    if cfg is None:
        return None
    return lambda path: places._ha_request(cfg, "GET", path)


def own_users(home: Path) -> tuple[str, ...]:
    from . import envs
    found = envs.key(home, ("HOUSEHOLD_HASS_USER_ID",))
    return (found,) if found else ()


def look(home: Path, store, now: float | None = None) -> dict:
    """From the schedules' loop, every five minutes when HA is reachable."""
    from . import core, ideas, proactive
    now = time.time() if now is None else now
    if now - float(load(home).get("polled") or 0) < EVERY_S:
        return {}
    get = _ha(home)
    if get is None:
        return {}

    def send(made: dict) -> str:
        if not proactive.card_allowed(proactive.level(home), "household", ""):
            return ""
        return str(ideas.offer(store, home, "default", "Redde", [made], dialed=True,
                               kinds=["household"]).get("note") or "")

    def clear(note_id: str) -> None:
        for device in list(store.devices):
            try:
                core.push(device, core.clear_note([note_id]), ttl=21600)
            except Exception:
                log.debug("redde-push: clearing a card failed", exc_info=True)

    return step(home, get, now, send=send, clear=clear, own_user_ids=own_users(home))


def turn_note(home: Path, message) -> str:
    """`pre_llm_call`: a tapped offer runs here, before the agent answers."""
    if TAG not in str(message):
        return ""
    get = _ha(home)
    if get is None:
        return "redde-push: Home Assistant isn't reachable from here now, so nothing was switched on."
    from . import home as sensed
    return took(home, message, get, lambda service, targets, data: sensed.call_service(home, service, targets, data))


def slash(home: Path, words: list[str]) -> str:
    """`household`: the routines learned, the offers lately and why nothing was asked."""
    state = load(home)
    routines = {e: [f"{r['daypart']} {r['day_class']} ~{clock(r['median'])} ({r['days']}d)"
                    + ("" if r.get("settings") is not None else " no agreed settings")
                    for r in v.get("found") or []] for e, v in (state.get("routines") or {}).items()}
    return "redde-push household " + json.dumps(
        {"routines": {e: v for e, v in routines.items() if v},
         "offers": [{k: o.get(k) for k in ("question", "status", "created")} for o in (state.get("offers") or [])[-5:]],
         "skipped": state.get("skipped") or []}, ensure_ascii=False)
