"""The fork's status (fork, from Mr. Frog's status view): one answer saying how each fork part is
doing, for `/redde-push fork` and the `redde_fork_status` question in chat ("is the gate on?",
"is the car connected?"). Read-only, no network.

Also the one warning that matters: Redde's in-app "Update plugin" installs goosehouse's build over
this fork and drops all of it. Install updates only from the fork (FORK.md).
"""
from __future__ import annotations

import json
import time
from pathlib import Path

REPO = "Jarrekstar/redde"
WARNING = ("Redde's in-app \"Update plugin\" replaces this fork with goosehouse's build and drops the fork's "
           f"features; update with: hermes plugins install {REPO}/companion/hermes-plugin/redde-push --enable")


def _safe(read):
    try:
        return read()
    except Exception as error:
        return {"error": f"{type(error).__name__}: {error}"[:120]}


def report(home: Path, now: float | None = None) -> dict:
    from . import gate, home as sensed, household, judge, people, places, trace
    from .models import plugin_version
    now = time.time() if now is None else now
    out: dict = {"fork": REPO, "version": plugin_version(), "warning": WARNING}

    def gate_part():
        today = trace.read(home, gate._day_start(now))
        return {"on": gate.enabled(home), "budget": gate.budget(home), "rang_today": gate.used(home, now),
                "quiet_today": sum(1 for r in today if r.get("route") == "quiet"),
                "fail_open_today": sum(1 for r in today if r.get("code") == "fail_open"),
                "judge": "on" if judge.enabled(home) else "off",
                "judged_quiet_today": sum(1 for r in today if r.get("code") == "judged")}

    def sources_part():
        state = sensed.load(home)
        rows = {}
        for source, kept in (state.get("sources") or {}).items():
            ok = float(kept.get("ok_at") or 0)
            rows[source] = {"last_ok_min_ago": round((now - ok) / 60) if ok else None,
                            **({"error": kept["error"]} if kept.get("error") else {})}
        return {"sources": rows, "stale": [r["id"] for r in sensed.stale(state, now)],
                "facts": len(state.get("facts") or {})}

    def where_part():
        me = places.where(home, now)
        return {"known": bool(me.get("known")), "source": me.get("label"), "settled": bool(me.get("settled")),
                "age_min": round(float(me.get("age_s") or 0) / 60) if me.get("known") or me.get("settled") else None,
                "errand_places": len(places.errands(home))}

    def rules_part():
        try:
            kept = json.loads((Path(home) / "redde-push" / "rules-state.json").read_text())
        except Exception:
            kept = {}
        stats = kept.get("stats") or {}
        return {"rules": len(stats), "error": kept.get("error") or "",
                "erroring": [k for k, v in stats.items() if isinstance(v, dict) and v.get("error")]}

    def household_part():
        kept = household.load(home)
        return {"devices_read": len(kept.get("routines") or {}),
                "routines": sum(len(v.get("found") or []) for v in (kept.get("routines") or {}).values()),
                "offers_kept": len(kept.get("offers") or [])}

    def people_part():
        kept = people.load(home)["people"]
        return {"people": len(kept), "key": sum(1 for p in kept if p.get("key"))}

    def watches_part():
        from . import watchhealth
        return {"failing": watchhealth.failing(home, min_streak=1)}

    for name, read in (("gate", gate_part), ("home", sources_part), ("location", where_part),
                       ("rules", rules_part), ("home_routines", household_part), ("people", people_part),
                       ("watches", watches_part)):
        out[name] = _safe(read)
    return out


def slash(home: Path, words: list[str]) -> str:
    return "redde-push fork " + json.dumps(report(home), ensure_ascii=False)
