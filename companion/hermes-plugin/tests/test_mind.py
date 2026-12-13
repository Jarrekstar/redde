"""python3 scripts/fork-tests.py -p 'test_mind.py'

The mind (fork, redde-push/mind.py): Redde's idea runs are told what Mr. Frog's mind knew (season,
people, home, towns, errands) and its grounding rules; the other planning runs get people's dates;
chats get nothing."""
import importlib
import tempfile
import time
import unittest
from datetime import date, datetime
from pathlib import Path

from test_calls import plugin  # noqa: F401  (loads the plugin package)

mind = importlib.import_module("redde_push.mind")
people = importlib.import_module("redde_push.people")
sensed = importlib.import_module("redde_push.home")
places = importlib.import_module("redde_push.places")

NOW = time.mktime(datetime(2026, 12, 14, 7, 30).timetuple())


class MindTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())

    def test_season_follows_the_hemisphere_and_skips_the_tropics(self):
        day = date(2026, 12, 14)
        self.assertIn("winter", mind.season(47.5, day))
        self.assertIn("summer", mind.season(-33.9, day))
        self.assertEqual(mind.season(1.3, day), "It is December 2026.")
        self.assertEqual(mind.season(None, day), "It is December 2026.")

    def test_morning_ideas_get_context_and_rules(self):
        people.save(self.home, {"name": "Anna", "relation": "sister", "birthday": "1990-12-20"})
        places.offer(self.home, "ha:device_tracker.phone", 47.5, 19.04, 10, NOW - 60)
        with sensed.changing(self.home) as state:
            sensed.note(state.setdefault("facts", {}), "tesla:car1.battery_level", 31, NOW - 600)
        note = mind.run_note(self.home, "Morning ideas. Look at the user's day", "cron", NOW)
        self.assertIn("winter where they are", note)
        self.assertIn("Anna (sister): birthday Sunday 20 December (in 6 days), turns 36", note)
        self.assertIn("tesla:car1.battery_level = 31", note)
        self.assertIn("two independent things", note)

    def test_only_rules_when_nothing_is_known(self):
        note = mind.run_note(self.home, "Routine suggestions. Look over", "cron", NOW)
        self.assertIn("NOTHING NEW", note)

    def test_heads_ups_get_dates_only_and_chats_nothing(self):
        people.save(self.home, {"name": "Anna", "birthday": "12-20"})
        heads = mind.run_note(self.home, "Heads-ups, 30 minutes before. Look", "cron", NOW)
        self.assertIn("Anna: birthday", heads)
        self.assertNotIn("independent", heads)
        self.assertIsNone(mind.run_note(self.home, "Morning ideas. please", "telegram", NOW))
        self.assertIsNone(mind.run_note(self.home, "What's up?", "cron", NOW))


if __name__ == "__main__":
    unittest.main()
