"""One-off import from Mr. Frog's database (fork, R6c), run once on the host at the cut-over:
`/redde-push import-frog <path to frog.db>` shows what it would bring; add `write` to bring it.

What comes over, into Redde's own stores (nothing else of Frog's is kept):
- People known or key, with relation, aliases, emails, CRM dates, and the days they were in touch
  (`people.json`). Suggested and ignored ones stay behind: they're suggested again from mail.
- Things always true that the person said (open `fact` items) → Things to Keep in Mind (`facts.py`).
- Open errands → a list "Errands (from Mr. Frog)", "title (at place)" each; set the place again
  with `redde_errand` to have it come up there.
- Open watches → a list "Watches to set up again (from Mr. Frog)": an agent re-creates each with
  `keep_an_eye_on`, since a Redde watch is a Hermes job of its own.
Promises and commitments stay behind: Follow-Through reads them from the mail again.
Run twice and nothing doubles: people merge by name, facts and list items by their text.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

ERRANDS = "Errands (from Mr. Frog)"
WATCHES = "Watches to set up again (from Mr. Frog)"


def _loads(text, default):
    try:
        value = json.loads(text or "")
        return value if isinstance(value, type(default)) else default
    except ValueError:
        return default


def read(db_path: Path) -> dict:
    """What there is to bring, read-only."""
    conn = sqlite3.connect(f"file:{Path(db_path)}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        people = []
        for row in conn.execute("SELECT * FROM people WHERE status IN ('known', 'key') ORDER BY id"):
            dates = [{"what": d["what"], "month": d["month"], "day": d["day"], **({"year": d["year"]} if d["year"] else {})}
                     for d in conn.execute("SELECT what, month, day, year FROM people_dates WHERE person_id = ?",
                                           (row["id"],))]
            days = sorted({datetime.fromtimestamp(c["at"]).date().isoformat()
                           for c in conn.execute("SELECT at FROM contacts WHERE person_id = ?", (row["id"],))})
            people.append({"name": row["name"], "relation": row["relation"], "key": row["status"] == "key",
                           "aliases": _loads(row["aliases"], []), "emails": _loads(row["emails"], []),
                           "dates": dates, "days": days[-40:], "last": row["last_contact_at"]})
        items = {kind: [dict(r) for r in conn.execute(
            "SELECT title, place FROM items WHERE status = 'open' AND kind = ? ORDER BY created_at", (kind,))]
            for kind in ("fact", "errand", "watch")}
    finally:
        conn.close()
    return {"people": people, **items}


def bring(home: Path, found: dict) -> dict:
    from . import facts, lists, people
    counts = {"people": 0, "facts": 0, "errands": 0, "watches": 0}
    with people.changing(home) as state:
        for person in found["people"]:
            kept = people.find(state, person["name"])
            if kept is None:
                kept = {"id": uuid.uuid4().hex[:8], "name": person["name"]}
                state["people"].append(kept)
                counts["people"] += 1
            if person["relation"] and not kept.get("relation"):
                kept["relation"] = person["relation"]
            kept["key"] = bool(kept.get("key") or person["key"])
            for field in ("aliases", "emails"):
                merged = sorted(set(kept.get(field) or []) | set(map(str, person[field])))
                if merged:
                    kept[field] = merged[:10]
            whats = {d["what"] for d in kept.get("dates") or []}
            kept["dates"] = (kept.get("dates") or []) + [d for d in person["dates"] if d["what"] not in whats]
            kept["days"] = sorted(set(kept.get("days") or []) | set(person["days"]))[-40:]
            if person["last"]:
                kept["last"] = max(float(kept.get("last") or 0), float(person["last"]))
    before = len(facts.load(home))
    for row in found["fact"]:
        facts.add(home, row["title"], by="mr-frog")
    counts["facts"] = len(facts.load(home)) - before
    for title, rows, key in ((ERRANDS, found["errand"], "errands"), (WATCHES, found["watch"], "watches")):
        texts = [r["title"] + (f" (at {r['place']})" if r.get("place") else "") for r in rows]
        if not texts:
            continue
        kept = next((k for k in lists.load(home) if str(k.get("title") or "").casefold() == title.casefold()), None)
        have = {str(i.get("text")) for i in (kept or {}).get("items") or []}
        new = [t for t in texts if t not in have]
        if new:
            lists.change(home, {"action": "make", "title": title, "items": new}, by="mr-frog")
        counts[key] = len(new)
    return counts


def slash(home: Path, words: list[str]) -> str:
    if not words:
        return "redde-push import-frog: give the path to Mr. Frog's database (add write to bring it)"
    path = Path(words[0]).expanduser()
    if not path.is_file():
        return f"redde-push import-frog: no file at {path}"
    found = read(path)
    if words[1:2] != ["write"]:
        return "redde-push import-frog would bring " + json.dumps(
            {"people": len(found["people"]), "key": sum(p["key"] for p in found["people"]),
             "facts": len(found["fact"]), "errands": len(found["errand"]), "watches": len(found["watch"])})
    return "redde-push import-frog brought " + json.dumps(bring(home, found))
