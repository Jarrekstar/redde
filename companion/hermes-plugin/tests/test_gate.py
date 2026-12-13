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

gate = plugin.ideas.gate
trace = gate.trace
core, ideas, proactive, routines = (plugin.core, plugin.ideas,
                                                 plugin.proactive, plugin.routines)


class Base(unittest.TestCase):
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



class GateTests(Base):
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

    def test_gone_quiet_is_gated(self):
        (self.main / "redde-push").mkdir(exist_ok=True)
        (self.main / "redde-push" / gate.FILE).write_text('{"budget": {"normal": 0}}')
        made = core.routine_note("default", "Sol", "When you've gone quiet", "Ana is waiting on your reply")
        gate.screen_safely(self.main, made, source="quiet")
        self.assertEqual(made["z"], "drawer")
        self.assertIn("Ana is waiting", trace.read(self.main)[-1]["titles"][0])

    def test_why_says_what_happened(self):
        proactive.set_level(self.main, "less")
        self.offer("Book the vet", profile="a")
        self.offer("Book the vet", profile="b")
        said = trace.slash(self.main, ["vet"])
        self.assertIn("duplicate", said)
        self.assertIn("loud", said)
        self.assertIn("nothing kept", trace.slash(self.main, ["zebra"]))


class LearningAndWishTests(Base):
    """R1b: cards taken or left alone, and standing wishes said in chat."""

    def test_a_card_taken_is_recognised(self):
        self.offer("Book the vet", profile="sol")
        self.assertTrue(gate.took(self.main, "Do Book the vet"))
        self.assertFalse(gate.took(self.main, "something else entirely"))
        last = trace.read(self.main)[-1]
        self.assertEqual((last["route"], last["sources"]), ("taken", ["agent:sol"]))
        self.assertGreater(gate.lean(self.main, ["agent:sol"], time.time()), 0)

    def test_a_source_left_alone_goes_quiet(self):
        old = time.time() - 3 * 86400
        for n in range(6):
            trace.write(self.main, {"at": old + n, "route": "loud", "gated": True, "titles": [f"Old {n}"],
                                    "sources": ["agent:nag"]})
        self.offer("Yet another thing", profile="nag")
        self.assertEqual(self.sent()["z"], "drawer")
        self.assertEqual(trace.read(self.main)[-1]["code"], "learned")
        self.offer("Something good", profile="fine")
        self.assertNotIn("z", self.sent(), "another source isn't touched")

    def test_mute_wish_needs_every_word_and_goes_on_dont_suggest_this(self):
        said = gate.wish(self.main, "mute", "Santa Biatorbágy", "stop telling me about Santa events in Biatorbagy")
        self.assertIn("kept", said)
        self.assertIn("Santa Biatorbágy", ideas.blocked(self.main), "on Redde's own list, so the phone shows it")
        self.assertIn("error", self.offer("Santa parade in Biatorbágy"), "every word: left out")
        self.assertIn("sent", self.offer("Santa parade in Budaörs"), "only one word: still offered")

    def test_a_wish_uses_only_words_they_said(self):
        self.assertIn("error", gate.wish(self.main, "mute", "Christmas", "no more Santa stuff"))
        self.assertIn("error", gate.wish(self.main, "mute", "Santa", "no more Santa", until="2001-01-01"))

    def test_a_wish_ends(self):
        gate.wish(self.main, "less", "concert", "fewer concert tips please", until="2099-01-01")
        self.assertEqual(len(gate.wishes(self.main)), 1)
        self.assertEqual(gate.wishes(self.main, now=4102531200), [], "after its end date")

    def test_less_keeps_quiet_always_rings_past_the_budget(self):
        (self.main / "redde-push").mkdir(exist_ok=True)
        (self.main / "redde-push" / gate.FILE).write_text('{"budget": {"normal": 0}}')
        gate.wish(self.main, "always", "parcel locker", "always tell me when the parcel locker has something")
        gate.wish(self.main, "less", "concert", "fewer concert ideas")
        self.offer("Parcel locker has your box", profile="a")
        self.assertNotIn("z", self.sent())
        self.assertEqual(trace.read(self.main)[-1]["code"], "wish_always")
        self.offer("Concert on Friday", profile="b")
        self.assertEqual(self.sent()["z"], "drawer")
        self.assertEqual(trace.read(self.main)[-1]["code"], "wish_less")

    def test_saves_get_receipts(self):
        trace.saved(self.main, "redde_list", {"action": "add", "list": "Groceries", "items": ["milk"]}, '{"ok": true}')
        trace.saved(self.main, "phone_files_read", {"path": "x"}, "{}")
        trace.saved(self.main, "redde_fact", {"action": "add", "text": "x"}, '{"error": "no"}')
        found = trace.why(self.main, "groceries")
        self.assertEqual(len(found), 1)
        self.assertIn("milk", found[0]["titles"][0])
        self.assertEqual(len(trace.read(self.main)), 2, "only tools that save")
        self.assertIn("not saved", trace.said(trace.read(self.main)[-1]))

    def test_tools_are_offered(self):
        tools = {}

        class Ctx:
            def register_tool(self, name, **kw):
                tools[name] = kw

        gate.register(Ctx(), lambda: self.main)
        self.assertEqual(set(tools), {"redde_why", "redde_wish"})
        answer = tools["redde_wish"]["handler"]({"effect": "less", "about": "vet", "quote": "less vet stuff"})
        self.assertIn("kept", answer)
        self.assertIn("budget", tools["redde_why"]["handler"]({}))


if __name__ == "__main__":
    unittest.main()
