"""Tests for receipts.py (notification delivery receipts: sent/APNs, cleared/seen, tapped, failed)."""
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

redde = importlib.import_module("redde-push")
core = importlib.import_module("redde-push.core")
gate = importlib.import_module("redde-push.gate")
ideas = importlib.import_module("redde-push.ideas")
receipts = importlib.import_module("redde-push.receipts")


class ReceiptsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.store = core.Store(self.home)
        self.device = {
            "id": "dev-phone",
            "name": "Zoltán iPhone",
            "relay": "https://relay.example",
            "pub": "A" * 43,
            "send": "tok-123",
        }
        self.store.add(self.device)

    def tearDown(self):
        self.tmp.cleanup()

    def test_pusher_send_records_sent_and_failed_and_cleared_upgrades_state(self):
        pusher = core.Pusher(self.store)
        note = core.routine_note("default", "Mr. Frog", "Parcel watch", "Two parcels ready")
        note["m"] = "aabbcc112233"

        with mock.patch.object(core, "push", return_value={"apns": 200}):
            sent = pusher.send([self.device], note)
        self.assertEqual(sent, 1)

        found = receipts.recent(self.home, "parcel")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["state"], "sent")
        self.assertEqual(found[0]["devices"]["Zoltán iPhone"]["apns"], 200)
        self.assertIn("sent to APNs", receipts.format_line(found[0]))

        # Phone reports cleared via /redde-push cleared
        updated = receipts.record_cleared(self.home, ["aabbcc112233"], {"dev-phone"})
        self.assertEqual(updated, 1)
        found = receipts.recent(self.home, "parcel")
        self.assertEqual(found[0]["state"], "delivered_cleared")
        self.assertIn("confirmed on phone (seen/cleared)", receipts.format_line(found[0]))

        # Failed push records error
        note2 = core.routine_note("default", "Mr. Frog", "Failed alert", "body")
        note2["m"] = "ddeeff445566"
        with mock.patch.object(core, "push", side_effect=RuntimeError("relay 502")):
            sent2 = pusher.send([self.device], note2, tries=1)
        self.assertEqual(sent2, 0)
        failed = receipts.recent(self.home, "failed")
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["state"], "failed")
        self.assertIn("relay 502", receipts.format_line(failed[0]))

    def test_ideas_offer_cleared_by_card_id_and_tapped_via_gate_took(self):
        captured = []

        def fake_push(device, words, **_kw):
            captured.append(dict(words))
            return {"apns": 200}

        with mock.patch.object(core, "push", side_effect=fake_push):
            ans = ideas.offer(
                self.store,
                self.home,
                "default",
                "Redde",
                [{"title": "AlzaBox Budaörs", "why": "code 842913", "request": "Mark AlzaBox Budaörs collected"}],
                level="now",
                dialed=True,
            )
        self.assertIn("sent", ans)
        self.assertEqual(len(captured), 1)
        offer_id = captured[0]["i"]
        card_clear_id = receipts._idea_clear_id(offer_id, 0)

        # Cleared using per-card clearID from stock iOS app
        self.assertEqual(receipts.record_cleared(self.home, [card_clear_id], {"dev-phone"}), 1)
        rec = receipts.recent(self.home, "alzabox")[0]
        self.assertEqual(rec["state"], "delivered_cleared")

        # Tapped/taken via gate.took()
        gate.took(self.home, "Mark AlzaBox Budaörs collected")
        rec = receipts.recent(self.home, "alzabox")[0]
        self.assertEqual(rec["state"], "tapped")
        self.assertIn("tapped/taken", receipts.format_line(rec))

    def test_redde_why_tool_and_slash_expose_deliveries(self):
        note = core.routine_note("default", "Mr. Frog", "Tesco Budaörs", "code 842913")
        note["m"] = "112233445566"
        receipts.record_sent(self.home, note, self.device, ok=True, status=200)

        # Register gate tools on a fake ctx and invoke redde_why
        tools = {}

        class _Ctx:
            def register_auxiliary_task(self, *a, **kw):
                pass

            def register_tool(self, name, handler, **_kw):
                tools[name] = handler

        gate.register(_Ctx(), lambda: self.home)
        raw = tools[gate.WHY_TOOL]({"about": "tesco"})
        parsed = json.loads(raw)
        self.assertIn("deliveries", parsed)
        self.assertTrue(any("Tesco Budaörs" in d and "apns 200" in d for d in parsed["deliveries"]))

        slash_out = receipts.slash(self.home, ["tesco"])
        self.assertTrue(slash_out.startswith("redde-push receipts "))
        self.assertIn("Tesco Budaörs", slash_out)


if __name__ == "__main__":
    unittest.main()
