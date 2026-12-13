"""Watch rules (fork, from Mr. Frog's watches v3.1 P4 and recipes P6): what a watch must find, held
in code, and which recipe it follows.

Redde's watches are cron jobs the agent runs with its own tools (`watches.py`); they already end
after a number of days. What they lacked, and this adds:

- **Hard requirements in the person's words** ("only in Tárnok", "only the 2-door"): kept per watch
  (`must`, each {field, value, quote}). A run is told them and asked to end its answer with a
  `FACTS:` line saying each field as the page says it. Before a find reaches the phone, code checks
  that line: one that names another value is withheld (`required_constraint_failed`, with a
  receipt); one that doesn't say comes quietly, saying what couldn't be confirmed (never lost).
- **Revisions**: changing a watch's requirements bumps its revision; a run that started before the
  change can't send a find made against the old ones (`stale_revision`).
- **Recipes** (`recipes.py`): a watch whose words or fields fit a recipe (an exact item for sale, a
  family outing) is told how to search: which towns (from where they spend their days, never
  asked), which facts a find must state.

Kept in the main home's `redde-push/watch-rules.json`, by the watch's id.
"""
from __future__ import annotations

import json
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

from . import trace

FILE = "watch-rules.json"
MOST_MUST = 6
_FACTS = re.compile(r"^\s*[*_`]*FACTS[*_`]*\s*:\s*(.*)$", re.I | re.M)
_ALIASES = {"town": "municipality", "city": "municipality", "village": "municipality", "place": "municipality",
            "where": "municipality", "when": "date", "day": "date", "cost": "price", "mileage": "km"}


def field_name(name: str) -> str:
    key = "_".join(re.findall(r"\w+", str(name or "").casefold()))
    return _ALIASES.get(key, key)


def _path(home: Path) -> Path:
    return Path(home) / "redde-push" / FILE


@contextmanager
def _changing(home: Path):
    path = _path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(os.open(path.parent / "watch-rules.lock", os.O_WRONLY | os.O_CREAT, 0o600), "w")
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


def load(home: Path) -> dict:
    try:
        kept = json.loads(_path(home).read_text())
        return kept if isinstance(kept, dict) else {}
    except Exception:
        return {}


def rules(home: Path, watch: str) -> dict:
    return dict(load(home).get(watch) or {})


def musts_of(raw) -> list[dict]:
    """{field, value, quote} from what the agent gave: dicts, or "field: value" strings."""
    out = []
    for entry in raw if isinstance(raw, list) else [raw] if raw else []:
        if isinstance(entry, str):
            field, _, value = entry.partition(":") if ":" in entry else entry.partition("=")
            entry = {"field": field, "value": value}
        if not isinstance(entry, dict):
            continue
        field, value = field_name(entry.get("field")), " ".join(str(entry.get("value") or "").split())[:80]
        if field and value:
            out.append({"field": field, "value": value, "quote": " ".join(str(entry.get("quote") or "").split())[:200]})
    return out[:MOST_MUST]


def set_must(home: Path, watch: str, must, now: float | None = None) -> dict:
    """Sets (or with none, clears) a watch's hard requirements; a change is a new revision."""
    now = time.time() if now is None else now
    wanted = musts_of(must)
    with _changing(home) as state:
        kept = state.setdefault(watch, {"rev": 0})
        if kept.get("must", []) != wanted:
            kept["rev"] = int(kept.get("rev") or 0) + 1
            kept["revised"] = now
        kept["must"] = wanted
    return {"rev": kept["rev"], "must": [f"{m['field']} = {m['value']}" for m in wanted]}


def began(home: Path, watch: str) -> None:
    """A run's turn starts: the revision it runs against."""
    with _changing(home) as state:
        if watch in state:
            state[watch]["ran_rev"] = int(state[watch].get("rev") or 0)


def turn_note(home: Path, message) -> str | None:
    """For `pre_llm_call`: a watch's run starts; its requirements and recipe, if it has them."""
    from . import recipes, watches
    text = message if isinstance(message, str) else " ".join(
        str(p.get("text") or "") for p in message or [] if isinstance(p, dict)) if isinstance(message, list) else ""
    watch = watches.watch_id(text)
    if not watch:
        return None
    kept = rules(home, watch)
    if kept:
        began(home, watch)
    must = kept.get("must") or []
    recipe = recipes.pick(text, [m["field"] for m in must])
    parts = []
    if must:
        said = "; ".join(f"{m['field']} = {m['value']}" + (f" (they said \"{m['quote']}\")" if m.get("quote") else "")
                         for m in must)
        parts.append(f"Hard requirements, in their words: {said}. Check each on the source itself; if one doesn't "
                     "hold, it isn't a find.")
    if recipe:
        parts.append(recipes.note(home, recipe, must))
    fields = sorted({m["field"] for m in must} | set(recipe.get("required", []) if recipe else []))
    if not parts:
        return None
    if fields:
        parts.append("When you tell them something, end with one line `FACTS: " + "; ".join(f"{f}=…" for f in fields)
                     + "` stating each as the source says it, or `unknown`.")
    return "[Redde: " + " ".join(parts) + "]"


def facts_of(answer: str) -> tuple[dict, str]:
    """The `FACTS:` line's fields, and the answer without it."""
    found = _FACTS.search(answer or "")
    if not found:
        return {}, answer
    facts = {}
    for part in re.split(r"[;|]", found.group(1)):
        field, sep, value = part.partition("=")
        if not sep:
            field, sep, value = part.partition(":")
        value = value.strip().strip("*_` ")
        if field.strip() and value and value.casefold() not in ("unknown", "?", "n/a", "not stated"):
            facts[field_name(field)] = value
    rest = (answer[:found.start()] + answer[found.end():]).strip()
    return facts, rest


def _fold(text: str) -> str:
    from .places import fold
    return fold(text)


def hard_gate(must: list[dict], facts: dict) -> tuple[str, str]:
    """('', '') when every requirement holds; ("required_fact_unknown" | "required_constraint_failed", why)."""
    have = {field_name(k): _fold(v) for k, v in facts.items() if v}
    unknown = []
    for rule in must:
        seen = have.get(rule["field"])
        if not seen:
            unknown.append(rule["field"])
            continue
        want = _fold(rule["value"])
        if want != seen and want not in seen.split() and not seen.startswith(want + " ") and want not in seen:
            return "required_constraint_failed", f"{rule['field']} is {facts.get(rule['field'], seen)}, not {rule['value']}"
    if unknown:
        return "required_fact_unknown", "couldn't confirm " + ", ".join(unknown)
    return "", ""


def check(home: Path, watch: str, answer: str, title: str = "") -> tuple[str, str, str]:
    """Before a watch's find is sent: (route, answer to send, code). Route "send", "quiet" (sent
    with no sound, saying what couldn't be confirmed) or "hold" (not sent, with a receipt)."""
    facts, rest = facts_of(answer)
    kept = rules(home, watch) if watch else {}
    must = kept.get("must") or []
    if not must:
        return "send", rest or answer, ""
    if "ran_rev" in kept and int(kept.get("ran_rev") or 0) != int(kept.get("rev") or 0):
        trace.write(home, {"route": "held", "code": "stale_revision", "titles": [title or watch], "gated": False,
                           "detail": "the watch's requirements changed while it ran"})
        return "hold", rest, "stale_revision"
    code, why = hard_gate(must, facts)
    if code == "required_constraint_failed":
        trace.write(home, {"route": "held", "code": code, "titles": [title or watch], "gated": False, "detail": why})
        return "hold", rest, code
    if code == "required_fact_unknown":
        trace.write(home, {"route": "quiet", "code": code, "titles": [title or watch], "gated": False, "detail": why})
        return "quiet", f"{rest}\n\n(I {why}.)", code
    return "send", rest, ""
