"""python3 scripts/fork-tests.py -p 'test_importfrog.py'

The one-off import from Mr. Frog's database (fork, redde-push/importfrog.py): people, facts,
errands and watches land in Redde's own stores; a dry run changes nothing; twice doubles nothing."""
import importlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from test_calls import plugin  # noqa: F401  (loads the plugin package)

importfrog = importlib.import_module("redde_push.importfrog")
people = importlib.import_module("redde_push.people")
facts = importlib.import_module("redde_push.facts")
lists = importlib.import_module("redde_push.lists")

SCHEMA = """
CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT, aliases TEXT DEFAULT '[]', emails TEXT DEFAULT '[]',
  relation TEXT DEFAULT '', status TEXT, last_contact_at REAL);
CREATE TABLE contacts (person_id INTEGER, at REAL, channel TEXT, direction TEXT, ref TEXT);
CREATE TABLE people_dates (person_id INTEGER, what TEXT, month INTEGER, day INTEGER, year INTEGER);
CREATE TABLE items (id INTEGER PRIMARY KEY, kind TEXT, title TEXT, status TEXT, place TEXT DEFAULT '',
  created_at REAL);
INSERT INTO people VALUES (1, 'Anna', '["Panni"]', '["anna@example.com"]', 'sister', 'key', 1765000000);
INSERT INTO people VALUES (2, 'Spam Bot', '[]', '[]', '', 'suggested', NULL);
INSERT INTO people_dates VALUES (1, 'birthday', 3, 7, 1990);
INSERT INTO contacts VALUES (1, 1764000000, 'mail', 'in', 'a'), (1, 1765000000, 'mail', 'out', 'b');
INSERT INTO items VALUES (1, 'fact', 'Driving into Austria I need a vignette', 'open', '', 1);
INSERT INTO items VALUES (2, 'errand', 'Return the drill', 'open', 'OBI Budaörs', 2);
INSERT INTO items VALUES (3, 'watch', 'Lego 10316 under 150 EUR', 'open', '', 3);
INSERT INTO items VALUES (4, 'errand', 'Old one', 'done', '', 4);
"""


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.db = self.home / "frog.db"
        conn = sqlite3.connect(self.db)
        conn.executescript(SCHEMA)
        conn.commit()
        conn.close()

    def test_dry_run_then_write_then_again(self):
        said = importfrog.slash(self.home, [str(self.db)])
        self.assertIn('"people": 1', said)
        self.assertEqual(people.load(self.home)["people"], [])
        importfrog.slash(self.home, [str(self.db), "write"])
        again = importfrog.slash(self.home, [str(self.db), "write"])
        self.assertIn('"people": 0', again)
        anna = people.find(people.load(self.home), "Panni")
        self.assertTrue(anna["key"])
        self.assertEqual(anna["dates"], [{"what": "birthday", "month": 3, "day": 7, "year": 1990}])
        self.assertEqual(len(anna["days"]), 2)
        self.assertEqual(facts.texts(self.home), ["Driving into Austria I need a vignette"])
        by_title = {k["title"]: [i["text"] for i in k["items"]] for k in lists.load(self.home)}
        self.assertEqual(by_title[importfrog.ERRANDS], ["Return the drill (at OBI Budaörs)"])
        self.assertEqual(by_title[importfrog.WATCHES], ["Lego 10316 under 150 EUR"])

    def test_no_file(self):
        self.assertIn("no file", importfrog.slash(self.home, [str(self.home / "nope.db")]))


if __name__ == "__main__":
    unittest.main()
