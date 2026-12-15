"""Tests for parcels.py (parcel pickup mail pipeline) and mail.py UTF-8 search / read args."""
from __future__ import annotations

import importlib
import imaplib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parent.parent / "redde-push"
if str(PLUGIN.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN.parent))

core = importlib.import_module("redde-push.core")
gate = importlib.import_module("redde-push.gate")
mail = importlib.import_module("redde-push.mail")
parcels = importlib.import_module("redde-push.parcels")
places = importlib.import_module("redde-push.places")
botchat = importlib.import_module("redde-push.botchat")
trace = importlib.import_module("redde-push.trace")

# Four realistic Hungarian/English courier mails matching the real-world Budaörs scenario.
ALZA_MSG = {
    "id": "acc1:INBOX:101",
    "from": "Alza.hu <info@alza.hu>",
    "subject": "Csomagod megérkezett az AlzaBoxba",
    "date": 1765789200,  # 2025-12-15 09:00 UTC
}
ALZA_BODY = (
    "Kedves Zoltán!\n"
    "Rendelésed átvehető az AlzaBox csomagautomatában.\n"
    "Csomagautomata: AlzaBox Budaörs Tesco\n"
    "Cím: 2040 Budaörs, Kinizsi út 1-3.\n"
    "Nyitókód: 842913\n"
    "Átvételi határidő: 2025.12.18 20:00\n"
)

FOXPOST_FWD_MSG = {
    "id": "acc1:INBOX:102",
    "from": "Kriszti <kriszti@example.com>",
    "subject": "Fwd: FOXPOST csomagod megérkezett!",
    "date": 1765792800,
}
FOXPOST_FWD_BODY = (
    "---------- Forwarded message ---------\n"
    "From: FOXPOST <info@foxpost.hu>\n"
    "Subject: Csomagod megérkezett a FOXPOST automatába!\n\n"
    "Feladó: Muziker\n"
    "Csomagautomata: FOXPOST A-BOX Budaörs Tesco\n"
    "Cím: 2040 Budaörs, Kinizsi út 1-3.\n"
    "Átvételi kód: 551029\n"
    "Utánvét: 12 490 Ft\n"
    "Átvehető: 2025.12.19 23:59-ig\n"
)

GLS_PRENOTICE_MSG = {
    "id": "acc1:INBOX:103",
    "from": "GLS Hungary <noreply@gls-hungary.com>",
    "subject": "GLS csomag értesítő - kézbesítés várható",
    "date": 1765796400,
}
GLS_PRENOTICE_BODY = (
    "Tisztelt Címzett!\n"
    "Csomagszám: GLS99887766\n"
    "Kézbesítés várható a következő munkanapon. Delivery planned.\n"
    "Csomagautomata: GLS Automata Budaörs Tesco\n"
    "Cím: 2040 Budaörs, Kinizsi út 1-3.\n"
)

FOXPOST_PRENOTICE_MSG = {
    "id": "acc1:INBOX:104",
    "from": "FOXPOST <info@foxpost.hu>",
    "subject": "Előértesítő: a feladó még nem adta át a csomagot",
    "date": 1765800000,
}
FOXPOST_PRENOTICE_BODY = (
    "Csomagszám: CLFOX123456\n"
    "A csomag adatai megérkeztek, a webshop még nem adta át a csomagot.\n"
)


def _fake_geo(url: str) -> list[dict]:
    """Deterministic geocoder for Budaörs Tesco retail park."""
    if "buda" in url.lower() or "kinizsi" in url.lower():
        return [{"lat": "47.4543", "lon": "18.9511", "display_name": "Tesco, Kinizsi út 1-3., 2040 Budaörs"}]
    return []


class ParcelsPipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.now = 1765800000.0  # 2025-12-15 12:00 UTC

    def tearDown(self):
        self.tmp.cleanup()

    def _ingest_all(self, pairs, now=None):
        return [parcels.ingest(self.home, m, b, now=self.now if now is None else now, get=_fake_geo) for m, b in pairs]

    def test_four_mails_consolidate_to_one_place_errand_and_replay_is_idempotent(self):
        pairs = [
            (ALZA_MSG, ALZA_BODY),
            (FOXPOST_FWD_MSG, FOXPOST_FWD_BODY),
            (GLS_PRENOTICE_MSG, GLS_PRENOTICE_BODY),
            (FOXPOST_PRENOTICE_MSG, FOXPOST_PRENOTICE_BODY),
        ]
        results = self._ingest_all(pairs)
        statuses = [r["status"] for r in results if r]
        self.assertEqual(statuses.count("ready"), 2)
        self.assertEqual(statuses.count("waiting"), 2)

        # Must consolidate AlzaBox + FOXPOST A-BOX into ONE Tesco Budaörs errand with 2 items.
        errands = places.errands(self.home)
        self.assertEqual(len(errands), 1)
        self.assertEqual(len(errands[0]["items"]), 2)
        joined = " | ".join(i["text"] for i in errands[0]["items"])
        self.assertIn("842913", joined)
        self.assertIn("551029", joined)
        self.assertIn("12 490 Ft", joined)
        # Pre-notices must NOT create errand items or invent codes.
        self.assertNotIn("GLS", joined)
        self.assertNotIn("CLFOX", joined)

        # Replay of the exact same messages creates zero duplicates.
        self._ingest_all(pairs, now=self.now + 60)
        self.assertEqual(len(places.errands(self.home)), 1)
        self.assertEqual(len(places.errands(self.home)[0]["items"]), 2)

    def test_foxpost_zbox_auth_code_kept_separate_from_opening_code(self):
        auth_msg = {
            "id": "acc1:INBOX:201",
            "from": "FOXPOST <info@foxpost.hu>",
            "subject": "Z-BOX csomagod megérkezett (utánvét)",
            "date": self.now,
        }
        auth_body = (
            "Csomagszám: CLZBOX99999\n"
            "Csomagautomata: FOXPOST Z-BOX Budaörs Tesco\n"
            "Cím: 2040 Budaörs, Kinizsi út 1-3.\n"
            "Utánvét: 8 900 Ft\n"
            "Hitelesítő kód: 774411\n"
            "Fizetés után küldjük a nyitókódot.\n"
            "Átvehető: 2025.12.20 20:00-ig\n"
        )
        parcels.ingest(self.home, auth_msg, auth_body, now=self.now, get=_fake_geo)
        state = parcels.load(self.home)
        rec = next(iter(state["parcels"].values()))
        self.assertEqual(rec["auth_code"], "774411")
        self.assertIsNone(rec.get("code"))
        errands = places.errands(self.home)
        self.assertEqual(len(errands), 1)
        item = errands[0]["items"][0]["text"]
        self.assertIn("auth code 774411", item.lower())
        self.assertNotIn("· code 774411", item.lower())

        # Follow-up mail after payment supplies the real opening code.
        open_msg = {
            "id": "acc1:INBOX:202",
            "from": "FOXPOST <info@foxpost.hu>",
            "subject": "Z-BOX nyitókódod",
            "date": self.now + 120,
        }
        open_body = (
            "Csomagszám: CLZBOX99999\n"
            "Csomagautomata: FOXPOST Z-BOX Budaörs Tesco\n"
            "Nyitókód: 339922\n"
        )
        parcels.ingest(self.home, open_msg, open_body, now=self.now + 120, get=_fake_geo)
        state = parcels.load(self.home)
        rec = next(iter(state["parcels"].values()))
        self.assertEqual(rec["code"], "339922")
        self.assertEqual(rec["auth_code"], "774411")
        errands = places.errands(self.home)
        self.assertEqual(len(errands), 1)
        self.assertEqual(len(errands[0]["items"]), 1)
        self.assertIn("code 339922", errands[0]["items"][0]["text"])
        # 2026-12-15 (real-mail CASE 4): once the opening code is in, the payment auth code is no longer shown.
        self.assertNotIn("774411", errands[0]["items"][0]["text"])

    def test_collected_mail_ticks_off_errand_and_drops_from_open_errands(self):
        parcels.ingest(self.home, ALZA_MSG, ALZA_BODY, now=self.now, get=_fake_geo)
        self.assertEqual(len(places.errands(self.home)), 1)

        collected_msg = {
            "id": "acc1:INBOX:109",
            "from": "Alza.hu <info@alza.hu>",
            "subject": "Csomagod sikeresen átvetted",
            "date": self.now + 3600,
        }
        collected_body = "Köszönjük, hogy átvetted a csomagod az AlzaBoxból."
        res = parcels.ingest(self.home, collected_msg, collected_body, now=self.now + 3600, get=_fake_geo)
        self.assertEqual(res["status"], "collected")
        self.assertEqual(places.errands(self.home), [])

    def test_sweep_ticks_off_expired_parcels(self):
        parcels.ingest(self.home, ALZA_MSG, ALZA_BODY, now=self.now, get=_fake_geo)
        self.assertEqual(len(places.errands(self.home)), 1)
        # Advance past 2025-12-18 20:00 (2025-12-20)
        expired_now = 1766232000.0
        n = parcels.sweep(self.home, now=expired_now)
        self.assertEqual(n, 1)
        self.assertEqual(places.errands(self.home), [])

    def test_arrival_at_tesco_budaors_sends_one_urgent_self_contained_notification_for_both_parcels(self):
        self._ingest_all([(ALZA_MSG, ALZA_BODY), (FOXPOST_FWD_MSG, FOXPOST_FWD_BODY)])
        # Put Zoltán at Tesco Budaörs (within 150m of 47.4543, 18.9511)
        places.offer(self.home, "ha:person.zoltan", 47.4544, 18.9512, accuracy_m=15.0, at=self.now + 300)

        # Exhaust normal daily proactive budget to prove arrival notification (l="now") is NOT held back.
        (self.home / "redde-push").mkdir(parents=True, exist_ok=True)
        (self.home / "redde-push" / "gate.json").write_text(json.dumps({"enabled": True, "budget": {"normal": 0, "less": 0, "more": 0}}))

        store = core.Store(self.home / "redde-push")
        store.add({"id": "dev-zoltan", "name": "Zoltán iPhone", "relay": "https://relay.example", "pub": "A" * 43, "key": "B" * 43})

        pushed = []

        def fake_push(device, words, **_kw):
            pushed.append((device["id"], words))
            return {"apns": 200}

        with mock.patch.object(core, "push", side_effect=fake_push), \
                mock.patch.object(places, "sample_area", return_value="Budaörs"):
            self.assertEqual(places.look(self.home, store, now=self.now + 300), 0)
            later = self.now + 300 + places.DWELL_S + 10
            places.offer(self.home, "ha:person.zoltan", 47.4544, 18.9512, accuracy_m=15.0, at=later)
            sent = places.look(self.home, store, now=later)

        self.assertEqual(sent, 1)
        # (2026-12-15, "push plus cards" (botchat.py): ONE notification, Mr. Frog's, whose tap opens his
        # Bot Chat; no briefing, no ideas note. Here there is no Bot Chat, so no cards: the notice alone.)
        self.assertEqual(len(pushed), 1, "one notification, nothing beside it")
        note = pushed[0][1]
        self.assertEqual(note.get("l"), "now")
        self.assertEqual((note.get("k"), note.get("p"), note.get("d")), ("routine", "mr-frog", "Mr. Frog"))
        for absent in ("x", "i", "o", "s", "z"):
            self.assertNotIn(absent, note)
        self.assertIn("842913", note["b"])
        self.assertIn("551029", note["b"])
        self.assertIn("12 490 Ft to pay", note["b"])
        self.assertIn("no Bot Chat", trace.read(self.home)[-1]["cards"])
        # What Mr. Frog is told to make the cards of, had he a chat: both parcels, with what to pay.
        found = places.errands(self.home)
        blob = botchat.prompt_for(found[0], later)
        self.assertEqual(blob.count("\n- title "), 2)
        self.assertIn("842913", blob)
        self.assertIn("551029", blob)
        self.assertIn("12 490 Ft", blob)


class MailUtf8AndReadArgsTests(unittest.TestCase):
    def _box(self, conn):
        acc = mock.MagicMock()
        acc.host = "imap.example.com"
        acc.imap = "imap.example.com"
        acc.port = 993
        acc.address = "zoltan@example.com"
        acc.provider = "imap"
        box = mail.Imap(acc)
        box.conn = conn
        return box

    def test_imap_search_uids_uses_utf8_literal_for_hungarian_accents(self):
        conn = mock.MagicMock()
        conn.capabilities = ("IMAP4REV1", "IDLE")
        conn.utf8_enabled = False
        conn.uid.return_value = ("OK", [b"12 19"])
        box = self._box(conn)
        uids = box.search_uids("átvételi")
        self.assertEqual(uids, [12, 19])
        args = conn.uid.call_args[0]
        self.assertEqual(args[0], "SEARCH")
        self.assertEqual(args[1], "CHARSET")
        self.assertEqual(args[2], "UTF-8")

    def test_imap_search_uids_uses_utf8_accept_when_supported(self):
        conn = mock.MagicMock()
        conn.capabilities = ("IMAP4REV1", "UTF8=ACCEPT")
        conn.utf8_enabled = True
        conn.uid.return_value = ("OK", [b"7"])
        box = self._box(conn)
        uids = box.search_uids("átvételi")
        self.assertEqual(uids, [7])
        args = conn.uid.call_args[0]
        self.assertEqual(args[0], "SEARCH")
        self.assertNotIn("CHARSET", args)

    def test_imap_search_uids_falls_back_to_ascii_when_server_rejects_utf8_charset(self):
        conn = mock.MagicMock()
        conn.capabilities = ("IMAP4REV1",)
        conn.utf8_enabled = False
        conn.uid.side_effect = [imaplib.IMAP4.error("BADCHARSET"), ("OK", [b"42"])]
        box = self._box(conn)
        uids = box.search_uids("átvételi")
        self.assertEqual(uids, [42])
        self.assertEqual(conn.uid.call_count, 2)
        self.assertIn("atveteli", conn.uid.call_args_list[1][0][-1])

    def test_ids_arg_accepts_list_string_singular_id_and_json_list(self):
        self.assertEqual(mail._ids_arg({"ids": ["acc:INBOX:1"]}), ["acc:INBOX:1"])
        self.assertEqual(mail._ids_arg({"ids": "acc:INBOX:1"}), ["acc:INBOX:1"])
        self.assertEqual(mail._ids_arg({"id": "acc:INBOX:1"}), ["acc:INBOX:1"])
        self.assertEqual(mail._ids_arg({"ids": '["acc:INBOX:1", "acc:INBOX:2"]'}), ["acc:INBOX:1", "acc:INBOX:2"])
        self.assertEqual(mail._ids_arg({}), [])


if __name__ == "__main__":
    unittest.main()
