"""Recipes (fork, from Mr. Frog v3.1 P6): how a kind of watch searches, so the person never sets up
towns, sources or filters (Zoltán, 2026-12-13: derive them from memories and location, never ask).

A recipe is picked by a watch's words or its requirements' fields (`watchrules.py`). Its run is
told what to search for, where (the towns they spend their days in, from `places.towns`, else
where they are now, else what they told Redde to keep in mind), and which facts a find must state.
The agent searches with its own tools; code holds the requirements (`watchrules.check`).
"""
from __future__ import annotations

import re
from pathlib import Path

RECIPES = (
    {"id": "exact_item", "note": "an exact item for sale (the Rubicon case): search listings with every "
                                 "requirement in the query; no exact match is NOTHING NEW",
     "match_fields": ("model", "make", "trim", "engine", "year", "km", "doors", "price"),
     "match_words": ("listing", "for sale", "used", "second hand", "second-hand"),
     "required": (), "needs_area": False},
    {"id": "family_outing", "note": "a local family outing or event: search event listings and the towns' own "
                                    "pages; a find needs its town and date",
     "match_fields": ("municipality", "venue", "date"),
     "match_words": ("event", "outing", "market", "program", "programme", "santa", "festival", "concert", "show",
                     "workshop", "kids", "fair"),
     "required": ("municipality", "date"), "needs_area": True},
)


def pick(text: str, fields: list[str]) -> dict | None:
    """The recipe for a watch: by its requirements' fields first, then its words."""
    low = " " + " ".join(re.findall(r"[\w-]+", str(text or "").casefold())) + " "
    for recipe in RECIPES:
        if set(fields) & set(recipe["match_fields"]):
            return recipe
    for recipe in RECIPES:
        if any(f" {w} " in low for w in recipe["match_words"]):
            return recipe
    return None


def area(home: Path) -> dict | None:
    """Where to search, with where it came from: their towns by hours, else where they are now."""
    from . import places
    try:
        towns = places.towns(home)
    except Exception:
        towns = []
    if towns:
        return {"towns": [t["value"] for t in towns], "from": towns[0]["from"]}
    try:
        me = places.where(home)
        if me.get("known"):
            town = places.town_of(me["lat"], me["lon"])
            if town:
                return {"towns": [town], "from": "where they are now"}
    except Exception:
        pass
    return None


def note(home: Path, recipe: dict, must: list[dict]) -> str:
    said = f"This is {recipe['note']}."
    if recipe.get("needs_area") and not any(m["field"] == "municipality" for m in must):
        found = area(home)
        if found:
            said += f" Search in and around {', '.join(found['towns'])} ({found['from']}); don't ask them where."
        else:
            said += " Their area isn't known yet: use what you know of where they live; don't ask them."
    if recipe.get("required"):
        said += f" A find must state its {' and '.join(recipe['required'])}."
    return said
