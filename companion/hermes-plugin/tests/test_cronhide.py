"""python3 scripts/fork-tests.py -p 'test_cronhide.py'

Scheduled runs' prompts out of sight (fork, redde-push/cronhide.py): Redde shows every user row
without display_kind "hidden" as the person's own bubble, so a cron run's prompt must never be left
visible in its transcript; the person's own words, and other sessions, are never touched."""
import importlib
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from test_calls import plugin  # noqa: F401  (loads the plugin package)

cronhide = importlib.import_module("redde_push.cronhide")

PROMPT = ("[IMPORTANT: You are running as a scheduled cron job. DELIVERY: ...]\n\n[CURRENT RUN TIME: Monday]\n\n"
          "[redde-quiet:24h] The user hasn't written to you for over 24 hours.")
SCHEMA = """
CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT NOT NULL, started_at REAL NOT NULL, title TEXT);
CREATE UNIQUE INDEX idx_title ON sessions (title) WHERE title IS NOT NULL;
CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content TEXT,
  display_kind TEXT);
"""


def visible_user_rows(db: Path, session_id: str) -> list[str]:
    """What Redde draws as the person's bubbles (ConversationHistory: hidden user rows are left out)."""
    conn = sqlite3.connect(db)
    try:
        return [r[0] for r in conn.execute(
            "SELECT content FROM messages WHERE session_id = ? AND role = 'user' "
            "AND (display_kind IS NULL OR display_kind != 'hidden') ORDER BY id", (session_id,))]
    finally:
        conn.close()


class Kit(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.db = self.home / "state.db"
        self.now = time.time()
        conn = sqlite3.connect(self.db)
        conn.executescript(SCHEMA)
        conn.commit()
        conn.close()
        (self.home / "cron").mkdir()
        (self.home / "cron" / "jobs.json").write_text(json.dumps(
            {"jobs": [{"id": "abc123", "name": "[redde-notify] When you've gone quiet"}]}))

    def run_of(self, sid, source="cron", title=None, rows=(("user", PROMPT), ("assistant", "Two things need you."))):
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)", (sid, source, self.now - 60, title))
        conn.executemany("INSERT INTO messages (session_id, role, content) VALUES (?, ?, ?)",
                         [(sid, role, text) for role, text in rows])
        conn.commit()
        conn.close()

    def title(self, sid):
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute("SELECT title FROM sessions WHERE id = ?", (sid,)).fetchone()[0]
        finally:
            conn.close()


class Hiding(Kit):
    def test_a_runs_prompt_is_hidden_and_the_run_named_after_its_job(self):
        sid = "cron_abc123_20261214_120700"
        self.run_of(sid, title=PROMPT[:60])
        self.assertEqual(cronhide.tidy(self.home, sid), 1)
        self.assertEqual(visible_user_rows(self.db, sid), [])
        self.assertTrue(self.title(sid).startswith("When you've gone quiet · "), self.title(sid))

    def test_no_run_prompt_is_ever_left_visible_after_a_sweep(self):
        for n in range(3):
            self.run_of(f"cron_abc123_2026121{n}_070000")
        self.run_of("cron_zzz_20261214_080000", rows=(("user", "Morning ideas. Look at the user's day"),
                                                     ("assistant", "IDEA: x | y | z")))
        cronhide.tidy(self.home, now=self.now)
        conn = sqlite3.connect(self.db)
        sids = [r[0] for r in conn.execute("SELECT id FROM sessions WHERE source = 'cron'")]
        conn.close()
        for sid in sids:
            self.assertEqual(visible_user_rows(self.db, sid), [], sid)

    def test_the_persons_own_words_and_other_sessions_stay(self):
        sid = "cron_abc123_20261214_120700"
        self.run_of(sid, rows=(("user", PROMPT), ("assistant", "Two things."), ("user", "Do the first one")))
        self.run_of("20261214_chat", source="api_server", rows=(("user", "Hello"), ("assistant", "Hi")))
        cronhide.tidy(self.home, now=self.now)
        self.assertEqual(visible_user_rows(self.db, sid), ["Do the first one"])
        self.assertEqual(visible_user_rows(self.db, "20261214_chat"), ["Hello"])
        self.assertIsNone(self.title("20261214_chat"))

    def test_a_good_title_is_kept(self):
        self.run_of("cron_abc123_1", title="Gone quiet check")
        cronhide.tidy(self.home, "cron_abc123_1")
        self.assertEqual(self.title("cron_abc123_1"), "Gone quiet check")

    def test_old_runs_are_left_to_the_targeted_call_and_old_hermes_alone(self):
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO sessions VALUES ('cron_old', 'cron', ?, NULL)", (self.now - 9 * 86400,))
        conn.execute("INSERT INTO messages (session_id, role, content) VALUES ('cron_old', 'user', ?)", (PROMPT,))
        conn.commit()
        conn.close()
        self.assertEqual(cronhide.tidy(self.home, now=self.now), 0)
        self.assertEqual(cronhide.tidy(self.home, "cron_old"), 1)
        bare = Path(tempfile.mkdtemp())
        conn = sqlite3.connect(bare / "state.db")
        conn.executescript("CREATE TABLE sessions (id TEXT, source TEXT, started_at REAL);"
                           "CREATE TABLE messages (id INTEGER, session_id TEXT, role TEXT, content TEXT);")
        conn.close()
        self.assertEqual(cronhide.tidy(bare), 0)
        self.assertEqual(cronhide.tidy(Path(tempfile.mkdtemp())), 0)


if __name__ == "__main__":
    unittest.main()
