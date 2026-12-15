"""Tests for watchhealth.py (failure-streak alerts, output token caps, opt-in fallback model)."""
from __future__ import annotations

import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parent.parent / "redde-push"
if str(PLUGIN.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN.parent))

briefings = importlib.import_module("redde-push.briefings")
core = importlib.import_module("redde-push.core")
routines = importlib.import_module("redde-push.routines")
status = importlib.import_module("redde-push.status")
watchhealth = importlib.import_module("redde-push.watchhealth")


class _FakeStores:
    def __init__(self, root: Path, jobs: list[dict]):
        self.root = root
        self._jobs = jobs

    def homes(self):
        return [("default", self.root)]

    def jobs(self, home):
        return list(self._jobs)

    def name(self, home, profile):
        return "Mr. Frog"

    def output(self, home, job_id):
        return ""

    def said_nothing(self, home, job_id):
        return False

    def chat_homes(self, home, job):
        return []


class WatchHealthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.store = core.Store(self.home / "redde-push")
        self.store.add({"id": "dev-1", "name": "iPhone", "relay": "https://relay.example", "pub": "A" * 43, "key": "B" * 43})

    def tearDown(self):
        self.tmp.cleanup()

    def test_silent_local_watch_402_streak_raises_one_urgent_alert_then_resets(self):
        job = {
            "id": "job-parcel-watch",
            "name": "[redde-watch:w123] Parcel watch",
            "deliver": "local",
            "last_run_at": "2026-12-15T08:00:00Z",
            "last_status": "ok",
            "last_error": "",
        }
        stores = _FakeStores(self.home, [job])
        sent_notes = []

        def fake_send(devices, note):
            sent_notes.append(note)
            return len(devices)

        runner = routines.Routines(self.store, fake_send, stores)
        # Seed baseline run
        runner.look()
        self.assertEqual(sent_notes, [])

        # Failures 1 & 2: below threshold (no alert yet)
        for i in (1, 2):
            job["last_run_at"] = f"2026-12-15T08:0{i}:00Z"
            job["last_status"] = "error"
            job["last_error"] = "HTTP 402: This request requires more credits, or fewer max_tokens (131072)."
            runner.look()
        self.assertEqual(sent_notes, [])

        # Failure 3: raises ONE urgent model-independent alert even though deliver="local"
        job["last_run_at"] = "2026-12-15T08:03:00Z"
        runner.look()
        self.assertEqual(len(sent_notes), 1)
        alert = sent_notes[0]
        self.assertEqual(alert.get("l"), "now")
        self.assertIn("Parcel watch", alert.get("t", ""))
        self.assertIn("402", alert.get("b", ""))
        self.assertNotIn("w123", alert.get("t", ""))
        self.assertNotIn("job-parcel-watch", alert.get("b", ""))

        # Failure 4 within cooldown: no duplicate spam
        job["last_run_at"] = "2026-12-15T08:04:00Z"
        runner.look()
        self.assertEqual(len(sent_notes), 1)

        # Health surfaced in briefings.health() and status.report()
        problems = briefings.health(self.home, 1765800000.0)
        self.assertTrue(any("Parcel watch" in p for p in problems))
        rep = status.report(self.home)
        self.assertEqual(len(rep["watches"]["failing"]), 1)
        self.assertEqual(rep["watches"]["failing"][0]["streak"], 4)

        # Success resets the streak
        job["last_run_at"] = "2026-12-15T08:05:00Z"
        job["last_status"] = "ok"
        job["last_error"] = ""
        runner.look()
        self.assertEqual(watchhealth.failing(self.home, min_streak=1), [])

    def test_cap_tokens_middleware_bounds_watch_and_cron_and_leaves_chat_alone(self):
        # Normal interactive chat is untouched
        chat_req = {"model": "openai/gpt-5", "messages": [{"role": "user", "content": "hi"}]}
        self.assertIsNone(watchhealth.cap_tokens(request=chat_req, platform="desktop", session_id="sess_1"))

        # Cron run without max_tokens gets CRON_MAX_TOKENS
        cron_req = {"model": "openrouter/model", "messages": [{"role": "user", "content": "morning brief"}]}
        out = watchhealth.cap_tokens(request=cron_req, platform="cron", session_id="cron_123")
        self.assertIsNotNone(out)
        self.assertEqual(out["request"]["max_tokens"], watchhealth.CRON_MAX_TOKENS)

        # Watch run asking for 131072 gets capped to WATCH_MAX_TOKENS
        watch_req = {
            "model": "openrouter/model",
            "max_tokens": 131072,
            "messages": [{"role": "user", "content": "[redde-watch:abc] Check courier mail"}],
        }
        out2 = watchhealth.cap_tokens(request=watch_req, platform="cron", session_id="cron_watch_1")
        self.assertIsNotNone(out2)
        self.assertEqual(out2["request"]["max_tokens"], watchhealth.WATCH_MAX_TOKENS)

        # Lower explicit cap is never increased
        small_req = {"model": "openrouter/model", "max_tokens": 256, "messages": [{"role": "user", "content": "brief"}]}
        self.assertIsNone(watchhealth.cap_tokens(request=small_req, platform="cron", session_id="cron_9"))

        # Responses API uses max_output_tokens when unset
        resp_req = {"model": "openai/gpt-5", "input": [{"role": "user", "content": "brief"}]}
        out3 = watchhealth.cap_tokens(request=resp_req, platform="cron", session_id="cron_r", api_mode="responses")
        self.assertEqual(out3["request"]["max_output_tokens"], watchhealth.CRON_MAX_TOKENS)

    def test_opt_in_fallback_model_only_switches_when_configured(self):
        job = {"id": "j1", "name": "[redde-watch:w1] Mail watch", "deliver": "local"}
        fake_cron = mock.MagicMock()
        fake_cron.update_job.return_value = True

        # Without env var: does NOT call update_job
        for t in (1000, 1060, 1120):
            alert = watchhealth.record(self.home, self.home, "default", job, True, "HTTP 402 insufficient credits", now=t, cron=fake_cron)
        self.assertIsNotNone(alert)
        self.assertEqual(alert["switched_to"], "")
        fake_cron.update_job.assert_not_called()

        # With REDDE_WATCH_FALLBACK_MODEL configured: switches model on credit streak
        (self.home / ".env").write_text("REDDE_WATCH_FALLBACK_MODEL=google/gemini-2.5-flash\nREDDE_WATCH_FALLBACK_PROVIDER=openrouter\n")
        job2 = {"id": "j2", "name": "[redde-watch:w2] Second watch", "deliver": "local"}
        for t in (2000, 2060, 2120):
            alert2 = watchhealth.record(self.home, self.home, "default", job2, True, "HTTP 402 insufficient credits", now=t, cron=fake_cron)
        self.assertIsNotNone(alert2)
        self.assertEqual(alert2["switched_to"], "google/gemini-2.5-flash")
        fake_cron.update_job.assert_called_once_with(
            "j2", {"model": "google/gemini-2.5-flash", "provider": "openrouter"}
        )


if __name__ == "__main__":
    unittest.main()
