"""python3 scripts/fork-tests.py -p 'test_judge_eval.py'

The judge's eval set (tests/eval/judge_cases.jsonl, from Mr. Frog's labeled cases) and the scoring of
scripts/fork-eval.py, with a stand-in model: the set parses, both labels are there, and agreement
is counted right. The real model is checked on the host (`python3 scripts/fork-eval.py`)."""
import importlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from test_calls import plugin  # noqa: F401  (loads the plugin package)

judge = importlib.import_module("redde_push.judge")
_spec = importlib.util.spec_from_file_location(
    "fork_eval", Path(__file__).resolve().parents[3] / "scripts" / "fork-eval.py")
fork_eval = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fork_eval)


def oracle(rows):
    """A stand-in that rings the cards labeled wanted."""
    wanted = {r["title"] for r in rows if r["label"] == "wanted"}

    def call(**kw):
        cards = json.loads(kw["messages"][1]["content"])["cards"]
        hi = {"fit": 2, "delta": 2, "action": 2, "timing": 2}
        lo = {"fit": 0, "delta": 0, "action": 1, "timing": 0}
        return json.dumps([{"id": c["id"], **(hi if c["title"] in wanted else lo),
                            "evidence_ids": [e["id"] for e in c["evidence"]], "reason": "r"} for c in cards])
    return call


class EvalTests(unittest.TestCase):
    def test_the_set_parses_and_has_both_labels(self):
        rows = fork_eval.cases()
        self.assertGreaterEqual(len(rows), 10)
        self.assertEqual({r["label"] for r in rows}, {"wanted", "unwanted"})
        self.assertEqual(len({r["id"] for r in rows}), len(rows))

    def test_scoring(self):
        rows = fork_eval.cases()
        home = Path(tempfile.mkdtemp())
        perfect = fork_eval.run(judge, home, rows, 5, call=oracle(rows))
        self.assertEqual((perfect["share"], perfect["misses"]), (1.0, []))
        flipped = [{**r, "label": "unwanted" if r["label"] == "wanted" else "wanted"} for r in rows]
        worst = fork_eval.run(judge, home, rows, 5, call=oracle(flipped))
        self.assertEqual(worst["agree"], 0)
        broken = fork_eval.run(judge, home, rows[:2], 5, call=lambda **kw: "no json")
        self.assertEqual(broken["no_verdict"], 2)


if __name__ == "__main__":
    unittest.main()
