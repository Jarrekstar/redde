"""Rules (fork, Mr. Frog's rules engine): small rules over what the home senses (`home.py`), the
car and the clock, each making a card. A rule never rings by itself: its card goes through the gate
(`gate.py`) like every other unasked card, unless the rule says it's urgent (a window open at
0 °C, the gate open at night), which comes as "now".

- The shipped rules are `rules_default.json` (22, from Frog's rules.yaml: openings, lights, alarm,
  weather, car, machine health). The person's own `redde-push/rules.json` (or rules.yaml) in the
  main home replaces them whole; a bad file is refused and the rules before it stay.
- A rule fires on the rising edge of its `when` (per subject), unless an `unless` holds
  (`said_within` is a cooldown). `hint` "screen" or "digest": quietly, to the deck.
- `until_clear`: a card about a state (a window still open) is taken off the phone when the state
  ends, never left saying "still open" about a shut window (Frog incident, 2026-12-13).
- Buttons: a rule's action becomes the card's request ("In Home Assistant: Turn off …"), which the
  agent carries out with its own Home Assistant tools when the person takes the card.

Conditions: fact, any_fact, time, day, near / left (HA's zones), connector_stale; all / any / not.
State in the main home's `redde-push/rules-state.json`.
"""
from __future__ import annotations

import fnmatch
import json
import logging
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path

log = logging.getLogger("redde_push")

SHIPPED = Path(__file__).resolve().parent / "rules_default.json"
STATE = "rules-state.json"
FIX_MAX_AGE_S = 1800.0
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
COMPARE = {"is", "is_not", "in", "not_in", "above", "below", "changed_to", "changed_from"}
FACT_KEYS = COMPARE | {"fact", "attr", "attr_in", "for", "within", "max_hold", "max_age"}
THEN_KEYS = {"subject", "title", "detail", "hint", "level", "class", "kind", "actionable", "actions", "until_clear"}
CONTEXT_KEYS = {"date", "count", "matched", "names", "connector", "stale_for", "place", "distance_m", "time"}
_KEY = re.compile(r"\{([^{}]+)\}")


class RuleError(ValueError):
    pass


def duration(value, default: float) -> float:
    """'90s', '15m', '2h', '1d' or a number of seconds."""
    if value is None or value == "":
        return default
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().lower()
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if text[-1:] in units:
        return float(text[:-1]) * units[text[-1]]
    return float(text)


def holidays_hu(year: int) -> set[str]:
    """Hungarian public holidays (fixed + Easter-based): what "workday" leaves out."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    easter = date(year, month, day + 1)
    fixed = [(1, 1), (3, 15), (5, 1), (8, 20), (10, 23), (11, 1), (12, 25), (12, 26)]
    days = {date(year, mo, dy) for mo, dy in fixed}
    days |= {easter - timedelta(days=2), easter + timedelta(days=1), easter + timedelta(days=50)}
    return {x.isoformat() for x in days}


class World:
    """Everything a condition may read, once per pass."""

    def __init__(self, now: float, facts: dict, zones: dict | None = None, stale: list | None = None):
        self.now, self.facts, self.zones, self.stale = now, facts, zones or {}, stale or []
        self.local = datetime.fromtimestamp(now)
        self.holidays = holidays_hu(self.local.year) | holidays_hu(self.local.year + 1)

    def fact(self, subject: str) -> dict | None:
        return self.facts.get(subject)


# ---- conditions ---------------------------------------------------------------------------------

def _usable(fact) -> bool:
    return fact is not None and not (fact.get("attrs") or {}).get("boot_artifact") \
        and fact.get("value") not in ("unavailable", "unknown")


def _num(value):
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _same(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b or str(a).lower() == str(b).lower()
    na, nb = _num(a), _num(b)
    if na is not None and nb is not None:
        return na == nb
    return str(a) == str(b)


def _name(fact: dict) -> str:
    return str((fact.get("attrs") or {}).get("friendly_name") or fact["subject"].split(":", 1)[-1])


def compare(fact: dict, cond: dict, now: float) -> bool:
    value = (fact.get("attrs") or {}).get(cond["attr"]) if cond.get("attr") else fact.get("value")
    if value is None:
        return False
    for name, allowed in (cond.get("attr_in") or {}).items():
        if (fact.get("attrs") or {}).get(name) not in allowed:
            return False
    held = now - float(fact.get("changed_at") or fact.get("at") or 0)
    for key in COMPARE & cond.keys():
        want = cond[key]
        if key == "is" and not _same(value, want):
            return False
        if key == "is_not" and _same(value, want):
            return False
        if key == "in" and not any(_same(value, w) for w in want):
            return False
        if key == "not_in" and any(_same(value, w) for w in want):
            return False
        if key in ("above", "below"):
            n = _num(value)
            if n is None or (key == "above" and not n > float(want)) or (key == "below" and not n < float(want)):
                return False
        if key in ("changed_to", "changed_from"):
            if held > duration(cond.get("within"), 600.0):
                return False
            if key == "changed_to" and not _same(value, want):
                return False
            if key == "changed_from" and not _same(fact.get("prev"), want):
                return False
    if "for" in cond and held < duration(cond["for"], 0):
        return False
    if "max_hold" in cond and held > duration(cond["max_hold"], 0):
        return False   # held too long: a stuck sensor, not news
    return not ("max_age" in cond and now - float(fact.get("at") or 0) > duration(cond["max_age"], 0))


def c_fact(cond: dict, w: World) -> list[dict]:
    fact = w.fact(str(cond["fact"]))
    if not _usable(fact) or not compare(fact, cond, w.now):
        return []
    return [{"matched": [fact["subject"]], "count": 1, "names": _name(fact)}]


def c_any_fact(cond: dict, w: World) -> list[dict]:
    spec = dict(cond["any_fact"])
    glob = str(spec.pop("match"))
    hits = [f for s, f in sorted(w.facts.items()) if fnmatch.fnmatch(s, glob) and _usable(f) and compare(f, spec, w.now)]
    if not hits:
        return []
    return [{"matched": [f["subject"] for f in hits], "targets": [f["subject"] for f in hits], "count": len(hits),
             "names": ", ".join(_name(f) for f in hits[:6])}]


def _hhmm(text: str) -> int:
    h, _, m = str(text).partition(":")
    return int(h) * 60 + int(m or 0)


def c_time(cond: dict, w: World) -> list[dict]:
    spec = cond["time"]
    minute = w.local.hour * 60 + w.local.minute
    if "between" in spec:
        a, b = (_hhmm(x) for x in spec["between"])
        if not (a <= minute < b if a <= b else (minute >= a or minute < b)):
            return []
    if "after" in spec and minute < _hhmm(spec["after"]):
        return []
    if "before" in spec and minute >= _hhmm(spec["before"]):
        return []
    return [{}]


def workday(day: date, holidays: set[str]) -> bool:
    return day.weekday() < 5 and day.isoformat() not in holidays


def c_day(cond: dict, w: World) -> list[dict]:
    spec = cond["day"]
    today = w.local.date()
    if "weekday" in spec:
        want = spec["weekday"]
        if isinstance(want, bool):
            if workday(today, w.holidays) != want:
                return []
        elif WEEKDAYS[today.weekday()] not in [str(d)[:3].lower() for d in want]:
            return []
    if "next_is" in spec and (spec["next_is"] == "workday") != workday(today + timedelta(days=1), w.holidays):
        return []
    return [{}]


def _where(spec: dict, w: World):
    """(inside?, binding); None when the location can't say."""
    from .places import distance_m
    name = str(spec["place"])
    place = w.zones.get(name) or next((z for n, z in w.zones.items() if n.casefold() == name.casefold()), None)
    loc = w.fact("location:owner")
    binding = {"place": name}
    if loc is None or place is None:
        return None, binding
    attrs = loc.get("attrs") or {}
    if w.now - float(attrs.get("at") or loc.get("at") or 0) > float(spec.get("fix_max_age_s") or FIX_MAX_AGE_S):
        return None, binding
    acc = float(attrs.get("accuracy_m") or 9999)
    if acc > float(spec.get("accuracy_max_m") or 9999):
        return None, binding
    d = distance_m(float(attrs["lat"]), float(attrs["lon"]), float(place["lat"]), float(place["lon"]))
    binding["distance_m"] = round(d)
    radius = float(spec.get("within_m") or place.get("radius_m") or 100)
    if spec.get("strict"):
        if d + acc <= radius:
            return True, binding
        return (False if d - acc > radius else None), binding
    return d <= radius, binding


def c_near(cond: dict, w: World) -> list[dict]:
    inside, binding = _where(cond["near"], w)
    return [binding] if inside else []


def c_left(cond: dict, w: World) -> list[dict]:
    inside, binding = _where(cond["left"], w)
    return [binding] if inside is False else []


def c_connector_stale(cond: dict, w: World) -> list[dict]:
    spec = cond["connector_stale"]
    want = spec.get("id") if isinstance(spec, dict) else None
    out = []
    for row in w.stale:
        if want and row["id"] != want:
            continue
        mins = int((row.get("stale_for_s") or 0) // 60)
        out.append({"connector": row["id"], "stale_for": f"{mins // 60} h {mins % 60} min" if mins >= 60 else f"{mins} min"})
    return out


def _join(a: list[dict], b: list[dict]) -> list[dict]:
    out = []
    for x in a:
        for y in b:
            merged = {**x, **y}
            if "matched" in x and "matched" in y:
                merged["matched"] = list(x["matched"]) + [m for m in y["matched"] if m not in x["matched"]]
                merged["count"] = max(int(x.get("count", 0)), int(y.get("count", 0)))
            out.append(merged)
    return out


LEAVES = {"fact": c_fact, "any_fact": c_any_fact, "time": c_time, "day": c_day, "near": c_near, "left": c_left,
          "connector_stale": c_connector_stale}


def evaluate(cond, w: World) -> list[dict]:
    if isinstance(cond, list):
        cond = {"all": cond}
    if "all" in cond:
        result = [{}]
        for child in cond["all"]:
            result = _join(result, evaluate(child, w))
            if not result:
                return []
        return result
    if "any" in cond:
        found = []
        for child in cond["any"]:
            found.extend(evaluate(child, w))
        return found[:1] if found and not any("connector" in b for b in found) else found
    if "not" in cond:
        return [] if evaluate(cond["not"], w) else [{}]
    for key, leaf in LEAVES.items():
        if key in cond:
            return leaf(cond, w)
    raise RuleError(f"unknown condition {sorted(cond)}")


def validate(cond, where: str = "when") -> None:
    if isinstance(cond, list):
        for i, child in enumerate(cond):
            validate(child, f"{where}[{i}]")
        return
    if not isinstance(cond, dict) or not cond:
        raise RuleError(f"{where}: a condition is a mapping")
    for key in ("all", "any"):
        if key in cond:
            if len(cond) != 1 or not isinstance(cond[key], list):
                raise RuleError(f"{where}: {key} takes a list and nothing else")
            return validate(cond[key], f"{where}.{key}")
    if "not" in cond:
        if len(cond) != 1:
            raise RuleError(f"{where}: not takes one condition")
        return validate(cond["not"], f"{where}.not")
    if "said_within" in cond:
        if len(cond) != 1:
            raise RuleError(f"{where}: said_within stands alone")
        duration(cond["said_within"], 0)
        return
    if "fact" in cond:
        if set(cond) - FACT_KEYS:
            raise RuleError(f"{where}: unknown keys {sorted(set(cond) - FACT_KEYS)}")
        if not COMPARE & set(cond) and "for" not in cond:
            raise RuleError(f"{where}: fact needs a comparison")
        return
    keys = set(cond) & set(LEAVES)
    if len(keys) != 1 or len(cond) != 1:
        raise RuleError(f"{where}: unknown condition {sorted(cond)}")
    key = keys.pop()
    spec = cond[key]
    if key == "any_fact" and (not isinstance(spec, dict) or "match" not in spec or set(spec) - FACT_KEYS - {"match"}):
        raise RuleError(f"{where}: any_fact needs match and comparisons only")
    if key == "time":
        if not isinstance(spec, dict) or set(spec) - {"between", "after", "before"}:
            raise RuleError(f"{where}: time takes between/after/before")
        for v in [*spec.get("between", []), spec.get("after", "0:0"), spec.get("before", "0:0")]:
            _hhmm(v)
    if key == "day" and (not isinstance(spec, dict) or set(spec) - {"weekday", "next_is"}
                         or spec.get("next_is", "workday") not in ("workday", "weekend")):
        raise RuleError(f"{where}: day takes weekday / next_is: workday|weekend")
    if key in ("near", "left") and (not isinstance(spec, dict) or "place" not in spec or set(spec) - {
            "place", "within_m", "accuracy_max_m", "fix_max_age_s", "strict"}):
        raise RuleError(f"{where}: {key} needs place (+ within_m, accuracy_max_m, fix_max_age_s, strict)")
    if key == "connector_stale" and not isinstance(spec, dict):
        raise RuleError(f"{where}: connector_stale takes {{any: true}} or {{id: ...}}")


# ---- the rules file ----------------------------------------------------------------------------

def parse(raw) -> list[dict]:
    if not isinstance(raw, list):
        raise RuleError("the rules file is a list of rules")
    seen, out = set(), []
    for i, rule in enumerate(raw):
        if not isinstance(rule, dict) or not rule.get("id") or "when" not in rule or not isinstance(rule.get("then"), dict):
            raise RuleError(f"rule #{i + 1}: needs id, when and then")
        if rule["id"] in seen:
            raise RuleError(f"rule {rule['id']} twice")
        seen.add(rule["id"])
        then = rule["then"]
        if set(then) - THEN_KEYS or not then.get("subject") or not then.get("title"):
            raise RuleError(f"rule {rule['id']}: then needs subject and title (and only {sorted(THEN_KEYS)})")
        if then.get("hint", "push") not in ("push", "screen", "digest") or then.get("level", "normal") not in ("normal", "urgent"):
            raise RuleError(f"rule {rule['id']}: hint push|screen|digest, level normal|urgent")
        validate(rule["when"], f"{rule['id']}.when")
        for j, cond in enumerate(rule.get("unless") or []):
            validate(cond, f"{rule['id']}.unless[{j}]")
        for text in [then["subject"], then["title"], then.get("detail", "")]:
            for key in _KEY.findall(text):
                root = key.split(".", 1)[0].split("#", 1)[0]
                if root not in CONTEXT_KEYS and ":" not in key:
                    raise RuleError(f"rule {rule['id']}: unknown template key {{{key}}}")
        out.append(rule)
    return out


def _owner_file(home: Path) -> Path | None:
    for name in ("rules.json", "rules.yaml"):
        path = Path(home) / "redde-push" / name
        if path.exists():
            return path
    return None


def load_rules(home: Path, state: dict) -> list[dict]:
    """The person's rules if they have a good file, else the shipped ones; a bad file is refused,
    said in `state["error"]`, and the rules before it stay."""
    path = _owner_file(home) or SHIPPED
    try:
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".yaml":
            import yaml
            raw = yaml.safe_load(text)
        else:
            raw = json.loads(text)
        rules = parse(raw)
        state["error"] = ""
        if path != SHIPPED:
            state["good"] = raw   # (the last good file of theirs, kept for when the next one is bad)
        else:
            state.pop("good", None)
        return rules
    except Exception as exc:
        state["error"] = f"{path.name} refused, the rules before it stay: {exc}"[:400]
        if state.get("good"):
            try:
                return parse(state["good"])
            except Exception:
                pass
        return parse(json.loads(SHIPPED.read_text()))


def without_max_hold(cond):
    if isinstance(cond, dict):
        return {k: without_max_hold(v) for k, v in cond.items() if k != "max_hold"}
    if isinstance(cond, list):
        return [without_max_hold(v) for v in cond]
    return cond


def fmt(value) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return str(round(value)) if abs(value) >= 10 or value.is_integer() else f"{value:.1f}"
    if isinstance(value, list):
        return ", ".join(fmt(v) for v in value)
    return "" if value is None else str(value)


def render(text: str, binding: dict, w: World) -> str:
    def fill(m: re.Match) -> str:
        key = m.group(1)
        if key == "date":
            return w.local.date().isoformat()
        if key == "time":
            return w.local.strftime("%H:%M")
        if key in binding:
            return fmt(binding[key])
        subject, _, attr = key.partition("#")
        fact = w.fact(subject)
        if fact is None:
            return "?"
        return fmt((fact.get("attrs") or {}).get(attr) if attr else fact.get("value"))
    return _KEY.sub(fill, str(text or ""))


def actions_of(rule: dict, binding: dict, w: World) -> list[dict]:
    out = []
    for action in rule["then"].get("actions") or []:
        args = {}
        for k, v in (action.get("args") or {}).items():
            if v == "{matched}":
                args[k] = [s.split(":", 1)[1] for s in binding.get("targets") or binding.get("matched", [])]
            elif isinstance(v, str):
                args[k] = render(v, binding, w)
            else:
                args[k] = v
        out.append({"label": action.get("label", ""), "tool": action.get("tool", ""), "args": args})
    return out


def card_of(rule: dict, binding: dict, w: World) -> dict:
    """The idea card: the rule's title, its detail as why, and its button as the request."""
    title = render(rule["then"]["title"], binding, w)
    detail = render(rule["then"].get("detail", ""), binding, w)
    actions = actions_of(rule, binding, w)
    if actions:
        act = actions[0]
        args = dict(act["args"])
        service, targets = args.pop("service", ""), args.pop("targets", "")
        extra = ", ".join(f"{k} {fmt(v)}" for k, v in args.items())
        request = (f"In Home Assistant: {act['label']} ({service} on {fmt(targets)}{', ' + extra if extra else ''}). "
                   f"Check it still applies first: {title}.")
    else:
        request = f"Look into this for me: {title}" + (f" ({detail})" if detail else "")
    return {"title": title, "why": detail or "From your home's sensors", "request": request}


def _blocked(rule: dict, subject: str, w: World, said: dict) -> bool:
    for cond in rule.get("unless") or []:
        if isinstance(cond, dict) and "said_within" in cond:
            if w.now - float(said.get(subject) or 0) < duration(cond["said_within"], 0):
                return True
        elif evaluate(cond, w):
            return True
    return False


def step(home: Path, now: float | None = None, send=None, clear=None) -> dict:
    """One pass of every rule over what is sensed: cards for rules that just became true, and cards
    taken off the phone whose state ended. `send(card, level, kinds) -> note id or ""`,
    `clear(note_id)`."""
    from . import home as sensed
    now = time.time() if now is None else now
    path = Path(home) / "redde-push" / STATE
    try:
        state = json.loads(path.read_text())
    except Exception:
        state = {}
    seen = sensed.load(home)
    w = World(now, seen.get("facts") or {}, seen.get("zones") or {}, sensed.stale(seen, now))
    rules = load_rules(home, state)
    edges, said, open_cards = state.get("edges") or {}, state.get("said") or {}, state.get("open") or {}
    stats = state.get("stats") or {}
    fired, withdrawn = [], 0
    new_edges = {}
    for rule in rules:
        if rule.get("enabled") is False:
            continue
        stat = stats.setdefault(rule["id"], {"fires": 0, "last_at": None, "error": ""})
        try:
            bindings = evaluate(rule["when"], w)
        except Exception as exc:   # one bad rule never stops the others
            stat["error"] = f"{type(exc).__name__}: {exc}"[:300]
            continue
        stat["error"] = ""
        then = rule["then"]
        if then.get("until_clear"):
            live = {tuple(sorted(b.get("matched", []))) for b in evaluate(without_max_hold(rule["when"]), w)}
            for subject, kept in list(open_cards.items()):
                if kept.get("rule") != rule["id"]:
                    continue
                matched = tuple(kept.get("matched") or [])
                if matched in live or not all(_usable(w.fact(s)) for s in matched if ":" in s):
                    continue   # (still so, or a sensor gone unavailable: not a shut window)
                if clear and kept.get("note"):
                    clear(kept["note"])
                open_cards.pop(subject, None)
                withdrawn += 1
        before = set(edges.get(rule["id"], []))
        now_true = []
        for binding in bindings:
            subject = render(then["subject"], binding, w)
            if subject in now_true:
                continue
            now_true.append(subject)
            if subject in before or _blocked(rule, subject, w, said):
                continue
            card = card_of(rule, binding, w)
            level = "now" if then.get("level") == "urgent" else ""
            kinds = [f"rule:{then.get('kind', 'home')}"] + (["quiet"] if then.get("hint") in ("screen", "digest") else [])
            note_id = send(card, level, kinds) if send else ""
            said[subject] = now
            stat["fires"] += 1
            stat["last_at"] = now
            fired.append({"rule": rule["id"], "subject": subject})
            if then.get("until_clear"):
                open_cards[subject] = {"rule": rule["id"], "matched": sorted(binding.get("matched", [])), "note": note_id or ""}
        new_edges[rule["id"]] = now_true
    state.update(edges=new_edges, said={s: t for s, t in said.items() if now - float(t) < 8 * 86400},
                 open=open_cards, stats=stats, rules=len(rules))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(state, ensure_ascii=False))
    tmp.replace(path)
    return {"rules": len(rules), "fired": fired, "withdrawn": withdrawn, "error": state.get("error", "")}


def look(home: Path, store, now: float | None = None) -> dict:
    """From the schedules' loop: sense, then the rules; cards through `ideas.offer`."""
    from . import core, home as sensed, ideas
    try:
        sensed.look(home, now)
    except Exception:
        log.debug("redde-push: sensing the home failed", exc_info=True)

    def send(card: dict, level: str, kinds: list[str]) -> str:
        from . import proactive
        if not proactive.card_allowed(proactive.level(home), kinds[0].split(":", 1)[-1], level):
            return ""   # (Agents Bring Up turned down: held back, counted as said, as Redde's own cards are)
        answer = ideas.offer(store, home, "default", "Redde", [card], level=level, dialed=True, kinds=kinds)
        return str(answer.get("note") or "")

    def clear(note_id: str) -> None:
        for device in list(store.devices):
            try:
                core.push(device, core.clear_note([note_id]), ttl=21600)
            except Exception:
                log.debug("redde-push: clearing a card failed", exc_info=True)

    return step(home, now, send=send, clear=clear)


def slash(home: Path, words: list[str]) -> str:
    """`rules`: each rule, how often it fired, and any error."""
    try:
        state = json.loads((Path(home) / "redde-push" / STATE).read_text())
    except Exception:
        state = {}
    return "redde-push rules " + json.dumps({"error": state.get("error", ""), "rules": state.get("stats") or {},
                                             "open": list((state.get("open") or {}).keys())}, ensure_ascii=False)
