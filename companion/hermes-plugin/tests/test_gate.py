"""python3 scripts/fork-tests.py -p 'test_gate.py'

The gate (fork, redde-push/gate.py + trace.py): unasked cards ring only within the day's budget
from the Agents Bring Up dial, go quiet to the deck otherwise (never lost), never touch anything
asked for or dated, and fail open."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_calls import Relay, paired, plugin, read

core, ideas, gate, trace, proactive, routines = (plugin.core, plugin.ideas, plugin.gate, plugin.trace,
                                                 plugin.proactive, plugin.routines)


class GateTests(unittest.TestCase):
    def setUp(self):
        self.relay = Relay()
        self.addCleanup(self.relay.close)
        self.main = Path(tempfile.mkdtemp())
        self.store = core.Store(self.main)
        self.key = paired(self.store, self.relay.url, "dev-z")

    def sent(self, n=-1):
        return read(self.key, "dev-z", self.relay.pushes[n]["payload"])

    def offer(self, title, profile="default", **kw):
        return ideas.offer(self.store, self.main, profile, "Sol", [{"title": title, "request": f"Do {title}"}],
                           now=kw.pop("now", None), **kw)

    def test_budget_follows_the_dial(self):
        for dial, n in (("off", 0), ("less", 2), ("normal", 5), ("more", 8)):
            proactive.set_level(self.main, dial)
            self.assertEqual(gate.budget(self.main), n)
        (self.main / "redde-push" / gate.FILE).write_text('{"budget": {"more": 12}}')
        self.assertEqual(gate.budget(self.main), 12, "editable in gate.json")

    def test_over_budget_goes_quiet_but_still_reaches_the_phone(self):
        proactive.set_level(self.main, "less")
        for n in range(4):
            self.assertIn("sent", self.offer(f"Idea number {n}", profile=f"bot{n}"))
            made = self.sent()
            if n < 2:
                self.assertNotIn("z", made, "within the budget: rings")
            else:
                self.assertEqual(made["z"], "drawer", "over budget: quiet in the deck, not lost")
        self.assertEqual(len(self.relay.pushes), 4)
        self.assertEqual([r["code"] for r in trace.read(self.main)], ["loud", "loud", "over_budget", "over_budget"])
        self.assertIn("2/2", gate.slash(self.main, []))

    def test_a_repeat_goes_quiet(self):
        self.offer("Book the vet", profile="a")
        self.offer("Book the vet!", profile="b")
        self.assertNotIn("z", self.sent(0))
        self.assertEqual(self.sent(1)["z"], "drawer")
        self.assertEqual(trace.read(self.main)[-1]["code"], "duplicate")

    def test_now_and_dated_kinds_pass_and_dont_count(self):
        proactive.set_level(self.main, "less")
        (self.main / "redde-push" / gate.FILE).write_text('{"budget": {"less": 0}}')
        self.offer("Someone signed in", level="now")
        self.assertNotIn("z", self.sent())
        self.offer("Pay the gas bill", dialed=True, kinds=["bill"])
        self.assertNotIn("z", self.sent(), "dated: never gated")
        self.offer("Reply to Ana", dialed=True, kinds=["followup"])
        self.assertEqual(self.sent()["z"], "drawer", "undated: gated")
        self.assertEqual(gate.used(self.main, time.time()), 0)

    def test_follow_through_passes_its_kinds(self):
        reader = routines.Routines.__new__(routines.Routines)
        reader.store, reader.stores = self.store, routines.Stores(self.main)
        (self.main / "redde-push").mkdir(exist_ok=True)
        (self.main / "redde-push" / gate.FILE).write_text('{"budget": {"normal": 0}}')
        self.assertTrue(reader._follow_offer([{"title": "Trial ends", "request": "Cancel the trial", "kind": "trial"}]))
        self.assertNotIn("z", self.sent())
        self.assertEqual(trace.read(self.main)[-1]["code"], "asked")

    def test_off_switch(self):
        (self.main / "redde-push").mkdir(exist_ok=True)
        (self.main / "redde-push" / gate.FILE).write_text('{"budget": {"normal": 0}}')
        self.assertIn("gate off", gate.slash(self.main, ["off"]))
        self.offer("Anything")
        self.assertNotIn("z", self.sent())
        self.assertEqual(trace.read(self.main)[-1]["code"], "gate_off")
        self.assertIn("gate on", gate.slash(self.main, ["on"]))

    def test_fails_open_on_an_error(self):
        (self.main / "redde-push").mkdir(exist_ok=True)
        (self.main / "redde-push" / gate.FILE).write_text('{"budget": {"normal": 0}}')
        with mock.patch.object(gate, "screen", side_effect=RuntimeError("boom")):
            self.assertIn("sent", self.offer("Still goes"))
        self.assertNotIn("z", self.sent(), "sent as Redde would")
        self.assertEqual(trace.read(self.main)[-1]["code"], "fail_open")

    def test_fails_open_when_slow(self):
        (self.main / "redde-push").mkdir(exist_ok=True)
        (self.main / "redde-push" / gate.FILE).write_text('{"budget": {"normal": 0}}')

        def slow(home, made, *a, **k):
            time.sleep(0.6)
            made["z"] = "drawer"
            return {}

        with mock.patch.object(gate, "screen", side_effect=slow):
            self.offer("Slow store")
        self.assertNotIn("z", self.sent())

    def test_job_written_ideas_are_gated(self):
        (self.main / "redde-push").mkdir(exist_ok=True)
        (self.main / "redde-push" / gate.FILE).write_text('{"budget": {"normal": 0}}')
        made = core.ideas_note("default", "Sol", [{"t": "Walk", "r": "Plan a walk"}], "abc")
        gate.screen_safely(self.main, made, source="job")
        self.assertEqual(made["z"], "drawer")

    def test_why_says_what_happened(self):
        proactive.set_level(self.main, "less")
        self.offer("Book the vet", profile="a")
        self.offer("Book the vet", profile="b")
        said = trace.slash(self.main, ["vet"])
        self.assertIn("duplicate", said)
        self.assertIn("loud", said)
        self.assertIn("nothing kept", trace.slash(self.main, ["zebra"]))


if __name__ == "__main__":
    unittest.main()
