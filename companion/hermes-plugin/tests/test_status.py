"""python3 scripts/fork-tests.py -p 'test_status.py'

The fork's status (fork, redde-push/status.py): one read-only answer over every fork part, with the
"Update plugin" warning, and a broken part never breaks the rest."""
import importlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_calls import plugin  # noqa: F401  (loads the plugin package)

status = importlib.import_module("redde_push.status")
people = importlib.import_module("redde_push.people")
household = importlib.import_module("redde_push.household")


class StatusTests(unittest.TestCase):
    def test_every_part_and_the_warning(self):
        home = Path(tempfile.mkdtemp())
        people.save(home, {"name": "Anna", "key": True})
        out = status.report(home)
        self.assertIn("Update plugin", out["warning"])
        self.assertEqual(out["people"], {"people": 1, "key": 1})
        self.assertTrue(out["gate"]["on"])
        for part in ("home", "location", "rules", "home_routines"):
            self.assertFalse(out[part].get("error"), part)
        self.assertTrue(status.slash(home, []).startswith("redde-push fork {"))
        json.loads(status.slash(home, [])[len("redde-push fork "):])

    def test_a_broken_part_is_said_not_raised(self):
        home = Path(tempfile.mkdtemp())
        with mock.patch.object(household, "load", side_effect=OSError("disk")):
            out = status.report(home)
        self.assertIn("OSError", out["home_routines"]["error"])
        self.assertIn("budget", out["gate"])


if __name__ == "__main__":
    unittest.main()
