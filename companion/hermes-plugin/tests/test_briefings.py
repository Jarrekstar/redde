"""python3 scripts/fork-tests.py -p 'test_briefings.py'

The briefings (fork, redde-push/briefings.py): the Evening Wrap-up run is told what the gate held
back today and, only when something is wrong, a health line."""
import importlib
import json
import tempfile
import time
import unittest
from pathlib import Path

from test_calls import plugin  # noqa: F401  (loads the plugin package)

briefings = importlib.import_module("redde_push.briefings")
trace = importlib.import_module("redde_push.trace")
sensed = importlib.import_module("redde_push.home")

WRAP = "Evening wrap-up for the user. Look back at today"


class WrapUp(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.now = time.time()

    def test_held_back_cards_are_named_and_a_quiet_day_has_no_health_line(self):
        trace.write(self.home, {"route": "loud", "code": "loud", "gated": True, "titles": ["Book the vet"]})
        trace.write(self.home, {"route": "quiet", "code": "over_budget", "gated": True, "titles": ["Buy milk"]})
        note = briefings.run_note(self.home, WRAP, "cron", self.now)
        self.assertIn("1 of 5 unasked cards rang today", note)
        self.assertIn("Buy milk (over_budget)", note)
        self.assertNotIn("Health", note)

    def test_health_line_when_something_is_wrong(self):
        with sensed.changing(self.home) as state:
            state["sources"] = {"ha": {"ok_at": self.now - 5 * 3600, "error": "URLError: refused"}}
            sensed.note(state.setdefault("facts", {}), "host:disk:/", 4.2, self.now)
        (self.home / "redde-push" / "rules-state.json").write_text(json.dumps({"error": "rules.yaml refused"}))
        trace.write(self.home, {"route": "pass", "code": "fail_open", "gated": False, "titles": ["x"]})
        note = briefings.run_note(self.home, WRAP, "cron", self.now)
        for bit in ("ha stopped answering 5 h ago", "disk 4.2% free", "rules: rules.yaml refused",
                    "failed open 1 time", "Health: "):
            self.assertIn(bit, note)

    def test_only_the_wrap_up_run(self):
        self.assertIsNone(briefings.run_note(self.home, WRAP, "telegram", self.now))
        self.assertIsNone(briefings.run_note(self.home, "Morning ideas. Look", "cron", self.now))


if __name__ == "__main__":
    unittest.main()
