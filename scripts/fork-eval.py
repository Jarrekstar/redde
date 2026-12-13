#!/usr/bin/env python3
"""Runs the judge (redde-push/judge.py) over the labeled eval set against the real helper model, on a
host with Hermes installed, and prints how often it agrees with the labels.

    python3 scripts/fork-eval.py [--min 0.8] [--budget 5]

"wanted" cards should ring, "unwanted" ones go quiet. Nothing is sent and nothing is kept (a
throwaway home). Run it after changing the judge's rubric or its model (`auxiliary.redde_judge`).
CI checks the set and the scoring (tests/test_judge_eval.py), not the model.
"""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "companion" / "hermes-plugin"
CASES = ROOT / "tests" / "eval" / "judge_cases.jsonl"
LABELS = ("wanted", "unwanted")


def cases(path: Path = CASES) -> list[dict]:
    out = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip():
            continue
        case = json.loads(line)
        if case.get("label") not in LABELS or not case.get("id") or not case.get("title"):
            raise ValueError(f"{path.name}:{n}: a case needs id, title and a label in {LABELS}")
        out.append(case)
    return out


def run(judge, home: Path, rows: list[dict], budget: int, call=None) -> dict:
    agree, misses, failed = 0, [], 0
    for case in rows:
        made = {"k": "ideas", "y": [{"t": case["title"], "w": case.get("why", ""), "r": case["title"]}]}
        verdict = judge.ask(home, made, budget, call=call)
        if verdict is None:
            failed += 1
            misses.append(f"{case['id']}: no verdict")
            continue
        if verdict["rings"] == (case["label"] == "wanted"):
            agree += 1
        else:
            misses.append(f"{case['id']}: {case['label']} but {'rang' if verdict['rings'] else 'quiet'} "
                          f"{verdict['cards'][0]}")
    return {"cases": len(rows), "agree": agree, "no_verdict": failed,
            "share": round(agree / len(rows), 3) if rows else 0.0, "misses": misses}


def load_judge():
    if "redde_push" not in sys.modules:
        spec = importlib.util.spec_from_file_location("redde_push", ROOT / "redde-push" / "__init__.py",
                                                      submodule_search_locations=[str(ROOT / "redde-push")])
        package = importlib.util.module_from_spec(spec)
        sys.modules["redde_push"] = package
        spec.loader.exec_module(package)
    return importlib.import_module("redde_push.judge")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--min", type=float, default=0.8)
    parser.add_argument("--budget", type=int, default=5)
    args = parser.parse_args()
    report = run(load_judge(), Path(tempfile.mkdtemp()), cases(), args.budget)
    print(json.dumps(report, indent=1, ensure_ascii=False))
    return 0 if report["share"] >= args.min else 1


if __name__ == "__main__":
    sys.exit(main())
