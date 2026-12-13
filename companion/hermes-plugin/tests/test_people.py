"""python3 scripts/fork-tests.py -p 'test_people.py'

People (fork, redde-push/people.py, Mr. Frog's people + relationships): kept by the tool, dates
a week ahead and on the day for key people (dated: never gated), in-touch days from
Follow-Through's mail, gone-quiet check-ins with a reason, and the weekly suggestion."""
import importlib
import json
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

from test_calls import plugin  # noqa: F401  (loads the plugin package)

people = importlib.import_module("redde_push.people")
gate = importlib.import_module("redde_push.gate")


def at(text: str) -> float:
    return time.mktime(datetime.strptime(text, "%Y-%m-%d %H:%M").timetuple())


class Kit(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.sent = []

    def step(self, when):
        return people.step(self.home, at(when), send=lambda card, level, kinds: self.sent.append((card, level, kinds)))

    def mail(self, rows):
        path = self.home / "redde-push" / "followthrough.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(path.read_text()) if path.exists() else {}
        data.setdefault("people", {}).update(rows)
        path.write_text(json.dumps(data))


class Keeping(Kit):
    def test_save_find_by_alias_and_first_name_and_change(self):
        people.save(self.home, {"name": "Anna Kovács", "relation": "sister", "aliases": ["Panni"],
                                "birthday": "1990-03-07", "emails": ["Anna@Example.com"]}, at("2026-03-01 09:00"))
        people.save(self.home, {"name": "Panni", "key": True})
        state = people.load(self.home)
        self.assertEqual(len(state["people"]), 1)
        person = people.find(state, "anna")
        self.assertTrue(person["key"])
        self.assertEqual(person["emails"], ["anna@example.com"])
        shown = people.shown(person, at("2026-03-01 09:00"))
        self.assertEqual(shown["birthday"], "2026-03-07 (turns 36)")

    def test_bad_dates_are_refused(self):
        self.assertIn("error", people.save(self.home, {"name": "Bob", "birthday": "next spring"}))
        self.assertIn("error", people.save(self.home, {"name": "Bob", "birthday": "02-30"}))
        self.assertIn("error", people.change(self.home, {"action": "contacted", "name": "Nobody"}))

    def test_context_for_planning_runs(self):
        people.save(self.home, {"name": "Anna", "relation": "sister", "birthday": "1990-03-07"})
        people.save(self.home, {"name": "Bea", "anniversary": "06-01"})
        lines = people.context(self.home, at("2026-03-01 09:00"))
        self.assertEqual(lines, ["Anna (sister): birthday Saturday 07 March (in 6 days), turns 36"])


class Dates(Kit):
    def test_a_key_persons_birthday_a_week_ahead_and_on_the_day_once(self):
        people.save(self.home, {"name": "Anna", "relation": "sister", "key": True, "birthday": "1990-03-07"})
        people.save(self.home, {"name": "Bob", "birthday": "03-07"})   # (not key: context only)
        self.step("2026-02-28 08:00")
        self.step("2026-02-28 20:00")
        self.step("2026-03-01 08:00")
        self.step("2026-03-07 08:00")
        titles = [c["title"] for c, _, _ in self.sent]
        self.assertEqual(titles, ["Anna's birthday is next Saturday (turns 36)", "Anna's birthday today (turns 36)"])
        self.assertEqual({k[0] for _, _, k in self.sent}, {"person_date"})

    def test_dated_cards_pass_the_gate(self):
        made = {"k": "ideas", "y": [{"t": "Anna's birthday today", "r": "x"}]}
        receipt = gate.screen(self.home, made, ["person_date"], "redde")
        self.assertEqual(receipt["code"], "asked")
        self.assertNotIn("z", made)


class InTouch(Kit):
    def setUp(self):
        super().setUp()
        people.save(self.home, {"name": "Anna", "key": True, "emails": ["anna@example.com"], "birthday": "03-20"})

    def test_mail_days_make_a_usual_gap_and_quiet_with_a_reason_asks_once_a_week(self):
        for day in ("2026-01-01", "2026-01-08", "2026-01-15", "2026-01-22"):
            self.mail({"anna@example.com": {"name": "Anna", "date": at(f"{day} 10:00"), "way": "in"}})
            self.step(f"{day} 23:00")
        person = people.find(people.load(self.home), "Anna")
        self.assertEqual(people.cadence(person), 7.0)
        self.sent.clear()
        self.step("2026-03-01 08:00")   # (38 days quiet, but nothing to say)
        self.assertEqual(self.sent, [])
        self.step("2026-03-13 08:00")   # (birthday within the week: a reason)
        checkins = [c for c, _, k in self.sent if k == ["people"]]
        self.assertEqual(len(checkins), 1)
        self.assertIn("Last in touch 49 days ago; birthday Friday", checkins[0]["why"])
        self.step("2026-03-14 08:00")
        self.assertEqual(len([c for c, _, k in self.sent if k == ["people"]]), 1)

    def test_contacted_by_the_tool(self):
        people.change(self.home, {"action": "contacted", "name": "anna", "when": "2026-02-02"})
        person = people.find(people.load(self.home), "Anna")
        self.assertEqual(person["days"], ["2026-02-02"])


class Suggesting(Kit):
    def test_mailed_both_ways_lately_suggested_quietly_weekly(self):
        for n, (day, way) in enumerate((("2026-02-01", "in"), ("2026-02-02", "out"), ("2026-02-05", "in"),
                                        ("2026-02-06", "out"))):
            self.mail({"zoe@example.com": {"name": "Zoe Smith", "date": at(f"{day} 10:00"), "way": way}})
            self.step(f"{day} 11:00")
        quiet = [c for c, _, k in self.sent if k == ["quiet"]]
        self.assertEqual(len(quiet), 1)
        self.assertIn("Zoe Smith", quiet[0]["why"])
        self.step("2026-02-07 11:00")
        self.assertEqual(len([c for c, _, k in self.sent if k == ["quiet"]]), 1)


if __name__ == "__main__":
    unittest.main()
