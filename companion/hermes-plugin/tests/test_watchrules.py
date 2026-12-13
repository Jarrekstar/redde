"""python3 scripts/fork-tests.py -p 'test_watchrules.py'

Watch rules and recipes (fork, redde-push/watchrules.py + recipes.py): a watch's hard requirements
in the person's words, held in code before a find reaches the phone; revisions; recipes that
search where the person spends their days, never asking."""
import importlib
import json

from test_routines import RoutinesTests, plugin

watches, routines = plugin.watches, plugin.routines
watchrules = importlib.import_module("redde_push.watchrules")
recipes = importlib.import_module("redde_push.recipes")
places = importlib.import_module("redde_push.places")
trace = plugin.ideas.gate.trace

ASKED = "[redde-watch:w1] Watch, for the user: Santa by firetruck events. Check it now with your tools."


class WatchRuleTests(RoutinesTests):
    def watch_job(self, last=None):
        return self.job("default", last=last, deliver="local", status="ok", name="[redde-watch:w1] Santa by firetruck")

    def find(self, answer, last):
        home = self.watch_job(last="2026-12-10T07:00:00")
        self.watch.look()
        self.output(home, f"# Cron Job\n\n## Response\n\n{answer}")
        self.watch_job(last=last)
        return self.watch.look()

    def test_musts_from_words(self):
        self.assertEqual(watchrules.musts_of(["town: Tárnok", {"field": "Doors", "value": "2", "quote": "only the 2-door"}]),
                         [{"field": "municipality", "value": "Tárnok", "quote": ""},
                          {"field": "doors", "value": "2", "quote": "only the 2-door"}])

    def test_a_find_in_another_town_is_withheld(self):
        watchrules.set_must(self.root, "w1", ["municipality: Tárnok"])
        sent = self.find("Santa arrives by firetruck on Saturday at 10.\nFACTS: municipality=Érd; date=2026-12-20",
                         "2026-12-10T08:00:00")
        self.assertEqual(sent, 0)
        self.assertEqual(trace.read(self.root)[-1]["code"], "required_constraint_failed")

    def test_a_matching_find_goes_without_its_facts_line(self):
        watchrules.set_must(self.root, "w1", ["municipality: Tárnok"])
        self.assertEqual(self.find("Santa by firetruck in Tárnok, Saturday 10:00.\nFACTS: municipality=Tarnok; date=Sat",
                                   "2026-12-10T08:00:00"), 1)
        made = self.sent[-1][1]
        self.assertEqual(made["b"], "Santa by firetruck in Tárnok, Saturday 10:00.")
        self.assertNotIn("z", made)

    def test_an_unconfirmed_find_comes_quietly(self):
        watchrules.set_must(self.root, "w1", ["municipality: Tárnok"])
        self.assertEqual(self.find("**URGENT:** Santa by firetruck this weekend.", "2026-12-10T08:00:00"), 1)
        made = self.sent[-1][1]
        self.assertEqual(made["z"], "drawer")
        self.assertNotIn("l", made, "not loud when unconfirmed")
        self.assertIn("couldn't confirm municipality", made["b"])

    def test_no_requirements_change_nothing(self):
        self.assertEqual(self.find("It dropped to $39.", "2026-12-10T08:00:00"), 1)
        self.assertNotIn("z", self.sent[-1][1])

    def test_a_run_against_an_old_revision_is_held(self):
        watchrules.set_must(self.root, "w1", ["municipality: Érd"])
        watchrules.turn_note(self.root, ASKED)   # the run starts at revision 1
        watchrules.set_must(self.root, "w1", ["municipality: Tárnok"])   # changed while it ran
        self.assertEqual(self.find("Santa in Tárnok.\nFACTS: municipality=Tárnok", "2026-12-10T08:00:00"), 0)
        self.assertEqual(trace.read(self.root)[-1]["code"], "stale_revision")

    def test_the_run_is_told_its_requirements_recipe_and_area(self):
        watchrules.set_must(self.root, "w1", [{"field": "date", "value": "December", "quote": "in December"}])
        for h in range(4):
            places.offer(self.root, "tesla", 47.38, 18.90, accuracy_m=5, at=1_800_000_000 + h * 3600)
            places.sample_area(self.root, 1_800_000_000 + h * 3600, get=lambda url: {"address": {"town": "Érd"}})
        note = watchrules.turn_note(self.root, ASKED)
        self.assertIn('date = December (they said "in December")', note)
        self.assertIn("family outing", note)
        self.assertIn("FACTS: date=…; municipality=…", note)
        self.assertIsNone(watchrules.turn_note(self.root, "hello"))

    def test_recipes_are_picked_by_fields_then_words(self):
        self.assertEqual(recipes.pick("anything", ["model"])["id"], "exact_item")
        self.assertEqual(recipes.pick("a Rubicon for sale", [])["id"], "exact_item")
        self.assertEqual(recipes.pick("christmas market nearby", [])["id"], "family_outing")
        self.assertIsNone(recipes.pick("the blue kettle price", []))

    def test_the_watch_tool_takes_must_and_changes_it(self):
        tools = {}

        class Ctx:
            def register_tool(self, name, **kw):
                tools[name] = kw

        watches.register(Ctx(), lambda: self.root, lambda home: None)
        made = []
        real = watches.set_up
        watches.set_up = lambda home, what, every, days: {**real(home, what, every, days, make=lambda *a, **k: made.append(k))}
        try:
            said = json.loads(tools["keep_an_eye_on"]["handler"]({"what": "Santa by firetruck", "must": ["town: Tárnok"]}))
        finally:
            watches.set_up = real
        self.assertEqual(said["must"], ["municipality = Tárnok"])
        changed = json.loads(tools["keep_an_eye_on"]["handler"]({"watch": said["watch"], "must": ["town: Érd"]}))
        self.assertEqual(changed["changed"]["rev"], 2)


if __name__ == "__main__":
    import unittest
    unittest.main()
