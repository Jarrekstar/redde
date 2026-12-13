"""People (fork, from Mr. Frog's people + relationships): the people who matter to the person, kept
once for every bot (`redde_person`), with how they're related, their birthdays and anniversaries,
and how often they're in touch.

- Dates: a key person's birthday or anniversary gets a card a week before (time for a present) and
  on the day; a dated card, so the gate lets it through (`gate.DATED`). Everyone's dates go to the
  runs that plan ahead (Morning Ideas, Heads-Ups, the Week Ahead: `context`), with their age.
- In touch: Follow-Through already notes the last mail with each address (`followthrough.json`
  "people"); each day that moves on for one of a person's addresses is a day they were in touch, and
  `redde_person` "contacted" adds a call or a visit. From four such days, their usual gap.
- Key people gone quiet: past one and a half usual gaps, with something to say (a date within the
  week, or an open promise either way in Follow-Through), a card "Check in with Anna?" through the
  gate like any idea.
- Who matters: once a week, the people mailed both ways most in the last six weeks and not yet kept
  are suggested on a quiet card ("Keep these people?"); nothing is kept until they say so.

The main home's `redde-push/people.json`. `/redde-push people`.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from statistics import median

log = logging.getLogger("redde_push")

FILE = "people.json"
TOOLSET = "redde_ideas"
TOOL = "redde_person"
ACTIONS = ("save", "contacted", "forget", "list")
WHATS = ("birthday", "anniversary", "nameday")
MOST = 300
DAYS_KEPT = 40          # contact days kept per person
CADENCE_FROM = 4        # contact days before a usual gap is known
QUIET_FACTOR = 1.5
DATE_SOON_DAYS = 7
CONTEXT_DAYS = 45
SUGGEST_EVERY_DAYS = 7
SUGGEST_WINDOW_DAYS = 45

DESCRIPTION = (
    "Keeps the people who matter to the user, for every bot: how they're related, birthdays and anniversaries, "
    "whether they're a key person (close family and friends: Redde reminds them of their dates a week ahead and "
    "notices when they've gone quiet), and when they were last in touch. \"save\" adds or changes one (only what "
    "they told you or the contacts say; key only when they say so); \"contacted\" notes a call, visit or message "
    "you know of; \"forget\" removes one; \"list\" shows them all.")


def _path(home: Path) -> Path:
    return Path(home) / "redde-push" / FILE


def load(home: Path) -> dict:
    try:
        kept = json.loads(_path(home).read_text())
        kept = kept if isinstance(kept, dict) else {}
    except Exception:
        kept = {}
    kept["people"] = [p for p in kept.get("people") or [] if isinstance(p, dict) and p.get("name")]
    return kept


@contextmanager
def changing(home: Path):
    path = _path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(os.open(path.parent / "people.lock", os.O_WRONLY | os.O_CREAT, 0o600), "w")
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
        os.chmod(tmp, 0o600)
        tmp.replace(path)
    finally:
        handle.close()


def _fold(text: str) -> str:
    return " ".join(re.sub(r"[^\w@.+-]", " ", str(text).casefold()).split())


def find(state: dict, name: str) -> dict | None:
    wanted = _fold(name)
    if not wanted:
        return None
    for person in state["people"]:
        names = [person["name"], *(person.get("aliases") or []), *(person.get("emails") or [])]
        if wanted in {_fold(n) for n in names}:
            return person
    firsts = [p for p in state["people"] if _fold(p["name"]).split()[:1] == wanted.split()[:1] and " " not in wanted]
    return firsts[0] if len(firsts) == 1 else None


def parse_date(text: str) -> dict | None:
    """"1984-03-07" or "03-07" (or "3/7" month first): {month, day, year?}."""
    text = str(text or "").strip()
    found = re.fullmatch(r"(?:(\d{4})-)?(\d{1,2})[-/](\d{1,2})", text)
    if not found:
        return None
    year = int(found.group(1)) if found.group(1) else None
    month, day = int(found.group(2)), int(found.group(3))
    try:
        date(year or 2000, month, day)
    except ValueError:
        return None
    return {"month": month, "day": day, **({"year": year} if year else {})}


def save(home: Path, args: dict, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    name = " ".join(str(args.get("name") or "").split())[:120]
    if not name:
        return {"error": "Give the person's name."}
    with changing(home) as state:
        person = find(state, name)
        if person is None:
            if len(state["people"]) >= MOST:
                return {"error": f"{MOST} people are kept already: forget someone first."}
            person = {"id": uuid.uuid4().hex[:8], "name": name, "added": now}
            state["people"].append(person)
        if args.get("relation"):
            person["relation"] = " ".join(str(args["relation"]).split())[:80]
        if isinstance(args.get("key"), bool):
            person["key"] = args["key"]
        for field in ("aliases", "emails"):
            more = args.get(field)
            more = [more] if isinstance(more, str) else more if isinstance(more, list) else []
            clean = [str(m).strip().lower() if field == "emails" else " ".join(str(m).split()) for m in more]
            clean = [m for m in clean if m and (field != "emails" or "@" in m)]
            if clean:
                person[field] = sorted(set(person.get(field) or []) | set(clean))[:10]
        for what in WHATS:
            if args.get(what):
                parsed = parse_date(args[what])
                if parsed is None:
                    return {"error": f"{what}: give it as YYYY-MM-DD, or MM-DD without the year."}
                dates = [d for d in person.get("dates") or [] if d.get("what") != what]
                person["dates"] = dates + [{"what": what, **parsed}]
        return {"saved": shown(person, now)}


def contacted(home: Path, name: str, when: float | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    with changing(home) as state:
        person = find(state, name)
        if person is None:
            return {"error": f"No one called {name} is kept: save them first."}
        _touch(person, when or now)
        return {"contacted": shown(person, now)}


def forget(home: Path, name: str) -> dict:
    with changing(home) as state:
        person = find(state, name)
        if person is None:
            return {"error": f"No one called {name} is kept."}
        state["people"].remove(person)
        return {"forgot": person["name"]}


def _touch(person: dict, at: float) -> None:
    day = datetime.fromtimestamp(at).date().isoformat()
    days = sorted(set(person.get("days") or []) | {day})[-DAYS_KEPT:]
    person["days"] = days
    person["last"] = max(float(person.get("last") or 0), at)


def cadence(person: dict) -> float | None:
    days = [date.fromisoformat(d) for d in person.get("days") or []]
    if len(days) < CADENCE_FROM:
        return None
    return float(median((b - a).days for a, b in zip(days, days[1:])))


def next_date(entry: dict, today: date) -> tuple[date, int] | None:
    """The next time this date comes round (today included), and in how many days."""
    for year in (today.year, today.year + 1):
        try:
            when = date(year, entry["month"], entry["day"])
        except ValueError:   # (29 February in a year without one: the 28th)
            when = date(year, entry["month"], 28)
        if when >= today:
            return when, (when - today).days
    return None


def age_on(entry: dict, when: date) -> int | None:
    return when.year - entry["year"] if entry.get("year") and entry["year"] <= when.year else None


def shown(person: dict, now: float) -> dict:
    today = datetime.fromtimestamp(now).date()
    out = {"name": person["name"]}
    for field in ("relation", "aliases", "emails"):
        if person.get(field):
            out[field] = person[field]
    if person.get("key"):
        out["key"] = True
    for entry in person.get("dates") or []:
        coming = next_date(entry, today)
        if coming:
            age = age_on(entry, coming[0])
            out[entry["what"]] = coming[0].isoformat() + (f" (turns {age})" if age is not None and entry["what"] == "birthday" else "")
    if person.get("last"):
        out["last_in_touch"] = datetime.fromtimestamp(float(person["last"])).date().isoformat()
    usual = cadence(person)
    if usual is not None:
        out["usual_gap_days"] = usual
    return out


# ---- what the runs that plan ahead are told -----------------------------------------------------

def context(home: Path, now: float | None = None) -> list[str]:
    """Lines for a run that plans ahead: dates within `CONTEXT_DAYS`, with ages; key people who've
    gone quiet."""
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now).date()
    lines = []
    for person in load(home)["people"]:
        who = person["name"] + (f" ({person['relation']})" if person.get("relation") else "")
        for entry in person.get("dates") or []:
            coming = next_date(entry, today)
            if coming and coming[1] <= CONTEXT_DAYS:
                age = age_on(entry, coming[0]) if entry["what"] == "birthday" else None
                when = "today" if coming[1] == 0 else f"{coming[0].strftime('%A %d %B')} (in {coming[1]} days)"
                lines.append(f"{who}: {entry['what']} {when}" + (f", turns {age}" if age is not None else ""))
        quiet = gone_quiet(person, now)
        if person.get("key") and quiet:
            lines.append(f"{who}: last in touch {quiet} days ago, usually every {cadence(person):g}")
    return lines


def gone_quiet(person: dict, now: float) -> int | None:
    usual = cadence(person)
    if not usual or not person.get("last"):
        return None
    gap = int((now - float(person["last"])) // 86400)
    return gap if gap > usual * QUIET_FACTOR else None


# ---- the daily pass ---------------------------------------------------------------------------

def _mail_people(home: Path) -> dict:
    try:
        from . import followthrough
        return followthrough.load(home).get("people") or {}
    except Exception:
        return {}


def _open_promises(home: Path, emails: set[str]) -> list[str]:
    try:
        from . import followthrough
        items = followthrough.load(home).get("items") or {}
    except Exception:
        return []
    return [str(i.get("title") or i.get("subject") or "")[:80] for i in items.values()
            if i.get("state") == "open" and str(i.get("who") or "").lower() in emails][:2]


def step(home: Path, now: float | None = None, send=None) -> dict:
    """Once a day (and as mail comes): in-touch days from mail, date cards, gone-quiet cards, the
    weekly suggestion. `send(card, level, kinds) -> note id`."""
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now).date()
    mail = _mail_people(home)
    cards = []
    with changing(home) as state:
        for person in state["people"]:
            for address in person.get("emails") or []:
                seen = mail.get(address) or {}
                if float(seen.get("date") or 0) > float(person.get("last") or 0):
                    _touch(person, float(seen["date"]))
        _note_correspondents(state, mail, now)
        if state.get("day") == today.isoformat():
            return {"cards": 0}
        state["day"] = today.isoformat()
        sent = state.setdefault("sent", {})
        for person in state["people"]:
            if not person.get("key"):
                continue
            who = person["name"]
            for entry in person.get("dates") or []:
                coming = next_date(entry, today)
                if not coming or coming[1] not in (0, DATE_SOON_DAYS):
                    continue
                key = f"{person['id']}:{entry['what']}:{coming[0].isoformat()}:{coming[1]}"
                if key in sent:
                    continue
                sent[key] = now
                age = age_on(entry, coming[0]) if entry["what"] == "birthday" else None
                turns = f" (turns {age})" if age is not None else ""
                if coming[1] == 0:
                    cards.append(({"title": f"{who}'s {entry['what']} today{turns}",
                                   "why": f"{person.get('relation') or 'A key person'}: today",
                                   "request": f"Help me wish {who} a happy {entry['what']}"}, "look", ["person_date"]))
                else:
                    cards.append(({"title": f"{who}'s {entry['what']} is next {coming[0].strftime('%A')}{turns}",
                                   "why": "A week to plan a present or a plan",
                                   "request": f"Help me plan something for {who}'s {entry['what']} on "
                                              f"{coming[0].strftime('%A %d %B')}"}, "look", ["person_date"]))
            quiet = gone_quiet(person, now)
            week = f"{today.isocalendar()[0]}-{today.isocalendar()[1]}"
            if quiet and f"{person['id']}:quiet:{week}" not in sent:
                soon = [f"{e['what']} {next_date(e, today)[0].strftime('%A')}" for e in person.get("dates") or []
                        if next_date(e, today) and next_date(e, today)[1] <= DATE_SOON_DAYS]
                why = soon + _open_promises(home, set(person.get("emails") or []))
                if why:
                    sent[f"{person['id']}:quiet:{week}"] = now
                    cards.append(({"title": f"Check in with {who}?",
                                   "why": f"Last in touch {quiet} days ago; " + "; ".join(why),
                                   "request": f"Help me check in with {who}"}, "", ["people"]))
        picked = _suggestion(state, now)
        if picked:
            cards.append(({"title": "Keep these people?", "why": ", ".join(picked) + ": mailed both ways lately",
                           "request": "Keep these as people who matter to me: " + ", ".join(picked)}, "", ["quiet"]))
        state["sent"] = {k: v for k, v in sent.items() if now - float(v) < 400 * 86400}
    for card, level, kinds in cards:
        if send:
            try:
                send(card, level, kinds)
            except Exception:
                log.debug("redde-push: a people card failed", exc_info=True)
    return {"cards": len(cards)}


def _note_correspondents(state: dict, mail: dict, now: float) -> None:
    """Days each address was mailed, in and out, for the weekly suggestion (not yet kept people)."""
    kept = {e for p in state["people"] for e in p.get("emails") or []}
    seen = state.setdefault("seen", {})
    for address, row in mail.items():
        if address in kept or not isinstance(row, dict) or now - float(row.get("date") or 0) > SUGGEST_WINDOW_DAYS * 86400:
            continue
        mark = f"{datetime.fromtimestamp(float(row['date'])).date().isoformat()}:{row.get('way') or 'in'}"
        entry = seen.setdefault(address, {"name": row.get("name") or address, "marks": []})
        if mark not in entry["marks"]:
            entry["marks"] = (entry["marks"] + [mark])[-30:]
    cutoff = datetime.fromtimestamp(now - SUGGEST_WINDOW_DAYS * 86400).date().isoformat()
    for address in list(seen):
        seen[address]["marks"] = [m for m in seen[address]["marks"] if m[:10] >= cutoff]
        if not seen[address]["marks"] or address in kept:
            seen.pop(address)
    if len(seen) > MOST:
        for address in sorted(seen, key=lambda a: len(seen[a]["marks"]))[:len(seen) - MOST]:
            seen.pop(address)


def _suggestion(state: dict, now: float) -> list[str]:
    if now - float(state.get("suggested") or 0) < SUGGEST_EVERY_DAYS * 86400:
        return []
    scored = []
    for address, entry in (state.get("seen") or {}).items():
        ways = [m.split(":")[1] for m in entry["marks"]]
        both = min(ways.count("in"), ways.count("out"))
        offered = float((state.get("offered") or {}).get(address) or 0)
        if both >= 2 and now - offered > 60 * 86400:   # (left alone: not again for two months)
            scored.append((-both, address, entry["name"]))
    if not scored:
        return []
    state["suggested"] = now
    picked = sorted(scored)[:5]
    state["offered"] = {**{a: t for a, t in (state.get("offered") or {}).items() if now - t < 60 * 86400},
                        **{address: now for _, address, _ in picked}}
    return [name for _, _, name in picked]


# ---- the loop, the tool, the slash word -------------------------------------------------------

def look(home: Path, store, now: float | None = None) -> dict:
    """From the schedules' loop. Cards through `ideas.offer` (and so the gate)."""
    from . import ideas, proactive

    def send(card: dict, level: str, kinds: list[str]) -> str:
        if not proactive.card_allowed(proactive.level(home), kinds[0], level):
            return ""
        return str(ideas.offer(store, home, "default", "Redde", [card], level=level, dialed=True,
                               kinds=kinds).get("note") or "")

    return step(home, now, send=send)


def change(home: Path, args: dict) -> dict:
    action = str(args.get("action") or "")
    if action == "save":
        return save(home, args)
    if action == "contacted":
        when = None
        if args.get("when"):
            parsed = parse_date(args["when"])
            if parsed and parsed.get("year"):
                when = datetime(parsed["year"], parsed["month"], parsed["day"], 12).timestamp()
        return contacted(home, str(args.get("name") or ""), when)
    if action == "forget":
        return forget(home, str(args.get("name") or ""))
    if action == "list":
        now = time.time()
        return {"people": [shown(p, now) for p in load(home)["people"]]}
    return {"error": f"action is one of {', '.join(ACTIONS)}"}


def register(ctx, home_of) -> None:
    from .calls import caller

    def handle(args, **kwargs) -> str:
        root = caller(Path(home_of()))[1]
        return json.dumps(change(root, args if isinstance(args, dict) else {}), ensure_ascii=False)

    ctx.register_tool(name=TOOL, toolset=TOOLSET, emoji="👥", handler=handle, schema={
        "name": TOOL, "description": DESCRIPTION,
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": list(ACTIONS)},
            "name": {"type": "string", "description": "Their name as the user says it"},
            "relation": {"type": "string", "description": "How they're related (\"sister\", \"Anna's teacher\")"},
            "key": {"type": "boolean", "description": "A key person: only when the user says so"},
            "emails": {"type": "array", "items": {"type": "string"}},
            "aliases": {"type": "array", "items": {"type": "string"}},
            "birthday": {"type": "string", "description": "YYYY-MM-DD, or MM-DD without the year"},
            "anniversary": {"type": "string", "description": "YYYY-MM-DD, or MM-DD"},
            "nameday": {"type": "string", "description": "MM-DD"},
            "when": {"type": "string", "description": "contacted: YYYY-MM-DD; empty for today"}},
            "required": ["action"]}})


def slash(home: Path, words: list[str]) -> str:
    now = time.time()
    return "redde-push people " + json.dumps({"people": [shown(p, now) for p in load(home)["people"]],
                                              "context": context(home, now)}, ensure_ascii=False)
