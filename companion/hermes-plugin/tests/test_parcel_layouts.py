"""Parcel mails read through declarative layout descriptors (fork, 2026-12-15).

The six real courier mails of 2026-12-15 (codes replaced by dummies, layouts as received) are the
acceptance test: `redde-push/parcel_fixtures.json`. These tests assert each case's fields here,
independently of the fixture's own `expect`, then cover the pipeline (one errand per place,
idempotence, Z-BOX follow-up in place), template drift (one plain alert, no reminder), the user
override (hot reload, broken file falls back), and self-repair with a stubbed model.
"""
from __future__ import annotations

import copy
import email.message
import email.policy
import importlib
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parent.parent / "redde-push"
if str(PLUGIN.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN.parent))

core = importlib.import_module("redde-push.core")
ideas = importlib.import_module("redde-push.ideas")
mail = importlib.import_module("redde-push.mail")
parcels = importlib.import_module("redde-push.parcels")
layouts = importlib.import_module("redde-push.parcellayouts")
places = importlib.import_module("redde-push.places")

FIXTURES = {f["name"]: f for f in json.loads((PLUGIN / "parcel_fixtures.json").read_text())["fixtures"]}


def _ts(iso: str) -> float:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def case(name: str) -> tuple[dict, str]:
    f = FIXTURES[name]
    msg = dict(f["message"])
    msg["date"] = _ts(msg["date"])
    return msg, "\n".join(f["lines"])


C1, C2, C3, C4, C5, C6, C7 = (
    "case1-alzabox-paid-ready", "case2-foxpost-abox-forwarded", "case3-foxpost-zbox-pay-first",
    "case4-foxpost-zbox-opening-code-after-payment", "case5-foxpost-prenotice",
    "case6-gls-deliverypoint-planned", "case7-gls-home-delivery-doorstep-pin")

DEC15_NOON = _ts("2026-12-15T11:00:00Z")
DEC09_NOON = _ts("2026-12-09T11:00:00Z")


def _fake_geo(url: str) -> list[dict]:
    low = url.lower()
    if "buda" in low or "kinizsi" in low:
        return [{"lat": "47.4543", "lon": "18.9511", "display_name": "Tesco, Kinizsi út 1-3., 2040 Budaörs"}]
    return []


def parse(name, home=None):
    msg, text = case(name)
    return parcels.parse(msg, text, now=msg["date"], home=home)


class SixRealMails(unittest.TestCase):
    def test_case1_alzabox_label_block(self):
        p = parse(C1)
        self.assertEqual(p["courier"], "AlzaBox")
        self.assertEqual(p["status"], "ready")
        self.assertEqual(p["locker"], "Budaörs - Kinizsi út (TESCO)")
        self.assertEqual(p["address"], "Kinizsi út 1–3, Budaörs")
        self.assertEqual(p["code"], "123456")
        self.assertEqual(p["code_display"], "123 456")
        self.assertIsNone(p["cod"])
        self.assertTrue(p["cod_paid"])
        self.assertEqual(p["deadline"], "2026-12-16T23:59")
        self.assertEqual(datetime.fromtimestamp(p["deadline_ts"], timezone.utc).isoformat(), "2026-12-16T22:59:00+00:00")
        self.assertNotEqual(p["code"], "1076145315")

    def test_case2_foxpost_forwarded(self):
        p = parse(C2)
        self.assertEqual(p["courier"], "FOXPOST")
        self.assertEqual(p["status"], "ready")
        self.assertEqual(p["sender"], "LPP Hungary Kft.")
        self.assertEqual(p["locker"], "FOXPOST A-BOX Budaörs Tesco")
        self.assertEqual(p["address"], "2040 Budaörs, Kinizsi út 1-3.")
        self.assertEqual(p["code"], "555000111")
        self.assertNotEqual(p["code"], "Z0000000001")
        self.assertIsNone(p["cod"])               # "0 Ft": nothing to pay
        self.assertEqual(p["deadline"], "2026-12-20T11:00")
        self.assertIn("Fressnapf", p["note"] or "")
        self.assertNotIn("*", json.dumps(p, ensure_ascii=False))

    def test_case3_zbox_pay_first(self):
        p = parse(C3)
        self.assertEqual(p["status"], "ready_unpaid")
        self.assertEqual(p["auth_code"], "000111")
        self.assertIsNone(p["code"])
        self.assertEqual(p["cod"], "4560 Ft")
        self.assertEqual(p["deadline"], "2026-12-14T11:52")
        self.assertEqual(p["parcel_id"], "CLFOX100000000000002")
        self.assertTrue(p["zbox"])

    def test_case4_zbox_opening_code(self):
        p = parse(C4)
        self.assertEqual(p["status"], "ready")
        self.assertEqual(p["code"], "777888")
        self.assertIsNone(p["auth_code"])
        self.assertEqual(p["parcel_id"], "CLFOX100000000000002")

    def test_case5_prenotice_waiting(self):
        p = parse(C5)
        self.assertEqual(p["status"], "waiting")
        self.assertIsNone(p["code"])
        self.assertIsNone(p["deadline"])

    def test_case6_gls_planned_delivery_is_not_a_deadline(self):
        p = parse(C6)
        self.assertEqual(p["status"], "waiting")
        self.assertIsNone(p["code"])
        self.assertIsNone(p["deadline"])
        self.assertEqual(p["locker"], "GLS Automata Tesco Kinizsi út Budaörs")
        self.assertEqual(p["address"], "2040 Budaörs, Kinizsi út 1-3.")
        self.assertEqual(p["planned"], "2026-12-16")

    def test_gls_doorstep_pin_is_never_a_locker_code(self):
        p = parse(C7)
        self.assertEqual(p["status"], "home_delivery")
        self.assertIsNone(p["code"])

    def test_every_shipped_fixture_passes(self):
        result = parcels.selftest()
        self.assertEqual(result["failed"], [], "\n".join(result["lines"]))
        self.assertGreaterEqual(result["total"], 7)

    def test_codes_are_verbatim_in_the_mail(self):
        for name in FIXTURES:
            msg, text = case(name)
            p = parcels.parse(msg, text, now=msg["date"])
            for key in ("code_display", "auth_code"):
                if p and p.get(key):
                    self.assertIn(p[key], text, name)


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def ingest(self, name, now):
        msg, text = case(name)
        return parcels.ingest(self.home, msg, text, now=now, get=_fake_geo)

    def test_one_errand_for_budaors_tesco_and_replay_is_idempotent(self):
        for _ in range(2):
            for name in (C1, C2, C5, C6, C7):
                self.ingest(name, DEC15_NOON)
        errands = places.errands(self.home)
        self.assertEqual(len(errands), 1)
        items = errands[0]["items"]
        self.assertEqual(len(items), 2)
        blob = json.dumps(items, ensure_ascii=False)
        self.assertIn("123 456", blob)
        self.assertIn("555000111", blob)
        self.assertNotIn("A4XSK", blob)
        for internal in ("CLFOX", "1076145315", "3436709729", "Z0000000001", "fx:"):
            self.assertNotIn(internal, " ".join(i["text"] for i in items))
        cards = places.cards_for(errands[0])
        shown = json.dumps([{k: c[k] for k in ("title", "why")} for c in cards], ensure_ascii=False)
        # (2026-12-15: cards and notice carry the codes only; sender, locker and far deadlines stay on
        # the Parcel pickups list item, not on what pops up: the owner found them a data log.)
        for want in ("123 456", "555000111"):
            self.assertIn(want, shown)
        notice = places.notice_for(errands[0], now=DEC15_NOON)
        self.assertEqual(notice["title"], "📦 2 parcels waiting at Tesco")
        for want in ("123 456", "555000111"):
            self.assertIn(want, notice["body"])
        for said in (shown, json.dumps(notice, ensure_ascii=False)):
            for gone in ("LPP Hungary Kft.", "FOXPOST A-BOX Budaörs Tesco", "nothing to pay", "paid"):
                self.assertNotIn(gone, said)
        for internal in ("CLFOX", "1076145315", "Z0000000001"):
            self.assertNotIn(internal, json.dumps(cards, ensure_ascii=False))
        state = parcels.load(self.home)
        self.assertEqual(sorted(p["status"] for p in state["parcels"].values()),
                         ["home_delivery", "ready", "ready", "waiting", "waiting"])

    def test_case4_updates_case3_in_place(self):
        first = self.ingest(C3, DEC09_NOON)
        self.assertEqual(first["status"], "ready_unpaid")
        items = places.errands(self.home)[0]["items"]
        self.assertEqual(len(items), 1)
        self.assertIn("pay 4560 Ft first; the opening code follows in a second mail", items[0]["text"])
        self.assertIn("000111", items[0]["text"])
        self.assertTrue(items[0]["text"].endswith("by Mon Dec 14 11:52"), items[0]["text"])
        cards = json.dumps(places.cards_for(places.errands(self.home)[0]), ensure_ascii=False)
        self.assertIn("pay 4560 ft first", cards.lower())
        # (2026-12-15: the card names the payment code as such; the notice says the rest.)
        self.assertIn("Payment code 000111, not the opening code", cards)
        second = self.ingest(C4, DEC09_NOON + 600)
        self.assertEqual(second["key"], first["key"])
        self.assertEqual(len(parcels.load(self.home)["parcels"]), 1)
        items = places.errands(self.home)[0]["items"]
        self.assertEqual(len(items), 1)
        self.assertIn("777888", items[0]["text"])
        self.assertNotIn("000111", items[0]["text"])
        self.assertIn("4560 Ft", items[0]["text"])

    def test_expired_and_collected_drop_away(self):
        self.ingest(C3, DEC09_NOON)
        self.assertEqual(len(places.errands(self.home)), 1)
        self.assertEqual(parcels.sweep(self.home, now=_ts("2026-12-14T11:00:00Z")), 1)   # 12:00 Budapest > 11:52
        self.assertEqual(places.errands(self.home), [])
        # Replaying an old mail after its deadline makes no reminder.
        self.ingest(C2, _ts("2026-12-21T12:00:00Z"))
        self.assertEqual(places.errands(self.home), [])

    def test_arrival_push_is_one_and_not_held_back_by_caps(self):
        for name in (C1, C2):
            self.ingest(name, DEC15_NOON)
        store = core.Store(self.home / "redde-push")
        store.add({"id": "dev", "name": "iPhone", "relay": "https://relay.example", "pub": "A" * 43, "key": "B" * 43})
        (self.home / "redde-push" / "gate.json").write_text(json.dumps({"enabled": True, "budget": {"normal": 0, "less": 0, "more": 0}}))
        pushed = []
        with mock.patch.object(core, "push", side_effect=lambda d, w, **k: pushed.append(w) or {"apns": 200}), \
                mock.patch.object(ideas, "sent_lately", return_value=[0.0] * 50):
            answer = ideas.offer(store, self.home, "default", "Redde", [{"title": "x", "request": "y"}], level="now",
                                 dialed=True, kinds=["errand"])
        self.assertIn("sent", answer)
        self.assertEqual(len(pushed), 1)


class HtmlBody(unittest.TestCase):
    def test_alza_html_through_mail_body_extraction(self):
        msg, _ = case(C1)
        cells = lambda row: "".join(f"<td style=\"padding:4px\">{c}</td>" for c in row)
        markup = (
            "<html><head><style>td{font-family:Arial}</style></head><body>"
            "<div>Megrendelés 1076145315</div><h1>Vedd át a megrendelésed az AlzaBoxból</h1>"
            "<p>1076145315 sz. megrendelésed megérkezett a(z) <b>Budaörs - Kinizsi út (TESCO)</b> AlzaBoxba, "
            "melynek címe: Kinizsi út 1&ndash;3, Budaörs. (<a href=\"https://example.invalid/map\">térkép/navigáció</a>)</p>"
            "<table><tr>" + cells(["Kód az átvételhez", "A fizetendő összeg", "Az átvétel határideje"]) + "</tr>"
            "<tr>" + cells(["<b>123&nbsp;456</b>", "Kifizetve", "Szerda 12.16. 23:59"]) + "</tr></table>"
            "<p>Részletek/változtatás</p></body></html>")
        m = email.message.EmailMessage(policy=email.policy.default)
        m["From"] = "Alza.hu <segito@alza.hu>"
        m["Subject"] = msg["subject"]
        m.set_content(markup, subtype="html")
        text = mail.plain(mail.body_of(m)[0])
        p = parcels.parse(msg, text, now=msg["date"])
        self.assertEqual(p["status"], "ready", text)
        self.assertEqual(p["code"], "123456")
        self.assertEqual(p["deadline"], "2026-12-16T23:59")
        self.assertEqual(p["locker"], "Budaörs - Kinizsi út (TESCO)")
        self.assertTrue(p["cod_paid"])


class AfterSyncReadsWholeMail(unittest.TestCase):
    def test_imap_courier_mail_is_read_whole_not_from_the_preview(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        msg, text = case(C2)
        msg = {**msg, "id": "acc:INBOX:7"}
        full = email.message.EmailMessage(policy=email.policy.default)
        full.set_content(text)
        box = mock.MagicMock()
        box.message.return_value = full
        inbox = mock.MagicMock()
        inbox.root = Path(tmp.name)
        inbox.split.return_value = ("acc", "INBOX", "7")
        inbox._imap.return_value.__enter__.return_value = box
        account = mock.MagicMock(via="imap")
        preview = text[:300]   # what the sync hands over: the first lines only
        with mock.patch.object(places, "pin", return_value={"n": "x", "lat": 47.45, "lon": 18.95}):
            n = parcels.after_sync(inbox, account, [msg], {msg["id"]: preview}, now=DEC15_NOON)
        self.assertEqual(n, 1)
        box.select.assert_called_with("INBOX", readonly=True)
        rec = next(iter(parcels.load(Path(tmp.name))["parcels"].values()))
        self.assertEqual(rec["code"], "555000111")


class Overrides(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        (self.home / "redde-push").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def override(self, data):
        path = self.home / "redde-push" / "parcel_layouts.json"
        path.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False))
        return path

    def mutated_alza(self):
        msg, text = case(C1)
        text = (text.replace(" Kód az átvételhez\n A fizetendő összeg\n Az átvétel határideje\n 123 456\n Kifizetve\n",
                             " Az átvétel végső napja\n A fizetendő összeg\n Átvételi kód\n Szerda 12.16. 23:59\n Kifizetve\n 123 456\n")
                .replace(" Szerda 12.16. 23:59\n Részletek", " Részletek"))
        self.assertIn("Átvételi kód\n Szerda 12.16. 23:59\n Kifizetve\n 123 456", text)
        return msg, text

    def test_mutated_alza_needs_only_a_data_edit(self):
        msg, text = self.mutated_alza()
        before = parcels.parse(msg, text, now=msg["date"], home=self.home)
        self.assertEqual(before["status"], "unreadable")
        shipped = layouts.shipped()
        alza = copy.deepcopy(next(d for d in shipped["descriptors"] if d["id"] == "alza-box"))

        def relabel(spec, old, new):
            if spec.get("strategy") == "first_of":
                for s in spec["options"]:
                    relabel(s, old, new)
            elif spec.get("strategy") == "label_block" and old in spec.get("labels", []):
                spec["labels"].append(new)
        relabel(alza["fields"]["deadline"], "Az átvétel határideje", "Az átvétel végső napja")
        relabel(alza["fields"]["code"], "Kód az átvételhez", "Átvételi kód")
        self.override({"descriptors": [alza]})
        after = parcels.parse(msg, text, now=msg["date"], home=self.home)
        self.assertEqual(after["status"], "ready")
        self.assertEqual(after["code"], "123456")
        self.assertEqual(after["deadline"], "2026-12-16T23:59")
        self.assertTrue(after["cod_paid"])
        self.assertEqual(parcels.selftest(self.home)["failed"], [])

    def test_made_up_courier_by_descriptor_and_fixture_alone(self):
        self.override({"descriptors": [{
            "id": "pelda-box", "courier": "PéldaBox",
            "match": {"senders": ["peldabox.example"], "subjects": ["csomag"]},
            "kinds": [{"kind": "ready", "any": ["kész az átvételre"]}],
            "required": {"ready": ["code", "locker", "deadline"]},
            "fields": {
                "locker": {"strategy": "same_line", "labels": ["Doboz"]},
                "code": {"strategy": "next_nonblank", "labels": ["Titkos szám"], "constraint": {"type": "code", "min": 4, "max": 8}},
                "deadline": {"strategy": "same_line", "labels": ["Utolsó nap"],
                             "constraint": {"type": "date", "formats": ["(?P<d>\\d{1,2})/(?P<m>\\d{1,2})/(?P<y>20\\d{2})"]}},
            }}]})
        (self.home / "redde-push" / "parcel_fixtures.json").write_text(json.dumps({"fixtures": [{
            "name": "made-up", "message": {"id": "x", "from": "PéldaBox", "address": "info@peldabox.example",
                                           "subject": "Csomagod", "date": "2026-12-15T08:00:00Z"},
            "lines": ["Kész az átvételre!", "Doboz: Kecske utca 1", "Titkos szám", "", "4711", "Utolsó nap: 18/12/2026"],
            "expect": {"descriptor": "pelda-box", "status": "ready", "code": "4711", "deadline": "2026-12-18 23:59"}}]}))
        result = parcels.selftest(self.home)
        self.assertEqual(result["failed"], [], "\n".join(result["lines"]))
        self.assertIn("made-up", "\n".join(result["lines"]))

    def test_broken_override_falls_back_and_is_reported(self):
        self.override("{ not json")
        msg, text = case(C2)
        self.assertEqual(parcels.parse(msg, text, now=msg["date"], home=self.home)["code"], "555000111")
        self.assertIn("ignored", parcels.slash(self.home, ["status"]).lower())
        # A schema error in one descriptor: that one falls back to the shipped one.
        self.override({"descriptors": [{"id": "foxpost-arrival", "courier": "FOXPOST", "fields": {"code": {"strategy": "telepathy"}}}]})
        self.assertEqual(parcels.parse(msg, text, now=msg["date"], home=self.home)["code"], "555000111")
        self.assertIn("foxpost-arrival", parcels.slash(self.home, ["status"]))

    def test_override_is_hot_reloaded(self):
        msg, text = case(C5)
        self.assertEqual(parcels.parse(msg, text, now=msg["date"], home=self.home)["status"], "waiting")
        pre = copy.deepcopy(next(d for d in layouts.shipped()["descriptors"] if d["id"] == "foxpost-prenotice"))
        pre["disabled"] = True
        self.override({"descriptors": [pre]})
        self.assertNotEqual((parcels.parse(msg, text, now=msg["date"], home=self.home) or {}).get("status"), "waiting")

    def test_slash_test_prints_per_field(self):
        said = parcels.slash(self.home, ["test"])
        self.assertIn("case1-alzabox-paid-ready", said)
        self.assertIn("code", said)
        self.assertIn(f"{len(FIXTURES)}/{len(FIXTURES)}", said.replace(" ", ""))


class Drift(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.sent: list[tuple[str, str]] = []

    def tearDown(self):
        self.tmp.cleanup()

    def send(self, title, body):
        self.sent.append((title, body))
        return True

    def changed_foxpost(self, mail_id="fx:drift"):
        msg, text = case(C2)
        msg = {**msg, "id": mail_id}
        text = text.replace("*Nyitókód: 555000111*", "*Kód a rekeszhez*\n*555000111*").replace(
            "Csomagátvétel határideje: *2026-12-20 11:00*", "Ennyi ideig vár rád:\n*2026-12-20 11:00*")
        return msg, text

    def test_unreadable_mail_alerts_once_and_makes_no_reminder(self):
        msg, text = self.changed_foxpost()
        rec = parcels.ingest(self.home, msg, text, now=DEC15_NOON, get=_fake_geo)
        self.assertEqual(rec["status"], "unreadable")
        self.assertIsNone(rec.get("code"))
        parcels.ingest(self.home, msg, text, now=DEC15_NOON + 60, get=_fake_geo)
        parcels.ingest(self.home, {**msg, "id": "fx:drift2"}, text, now=DEC15_NOON + 120, get=_fake_geo)
        parcels.tend(self.home, self.send, call=None, now=DEC15_NOON + 180, repair=False)
        parcels.tend(self.home, self.send, call=None, now=DEC15_NOON + 240, repair=False)
        self.assertEqual(len(self.sent), 1)
        title, body = self.sent[0]
        self.assertIn("A FOXPOST mail arrived that I couldn't read: Csomagod megérkezett, received", body)
        self.assertIn("Open it in Mail.", body)
        for internal in ("fx:", "foxpost-arrival", "CLFOX"):
            self.assertNotIn(internal, title + body)
        self.assertEqual(places.errands(self.home), [])
        self.assertIn("unreadable", parcels.slash(self.home, ["status"]))

    def test_courier_newsletter_is_not_drift(self):
        msg = {"id": "fx:news", "from": "FOXPOST", "address": "hirlevel@foxpost.hu", "subject": "Decemberi újdonságaink",
               "date": DEC15_NOON, "bulk": True}
        text = "Új csomagautomaták Budaörsön! Az átvehető csomagokat mostantól 72 óráig tároljuk. Határidő: nincs."
        self.assertIsNone(parcels.ingest(self.home, msg, text, now=DEC15_NOON, get=_fake_geo))
        parcels.tend(self.home, self.send, now=DEC15_NOON + 60, repair=False)
        self.assertEqual(self.sent, [])

    def _draft(self, current, code_labels=("Kód a rekeszhez",), deadline_labels=("Ennyi ideig vár rád",)):
        d = copy.deepcopy(current)
        d["fields"]["code"] = {"strategy": "first_of", "options": [
            d["fields"]["code"], {"strategy": "next_nonblank", "labels": list(code_labels),
                                  "constraint": d["fields"]["code"].get("constraint") or {"type": "code", "min": 4, "max": 12}}]}
        d["fields"]["deadline"] = {"strategy": "first_of", "options": [
            d["fields"]["deadline"], {"strategy": "next_nonblank", "labels": list(deadline_labels),
                                      "constraint": layouts.constraint_of(d["fields"]["deadline"])}]}
        return d

    def _current(self):
        return copy.deepcopy(next(d for d in layouts.shipped()["descriptors"] if d["id"] == "foxpost-arrival"))

    def stub(self, reply):
        calls = []

        def call(**kwargs):
            calls.append(kwargs)
            if isinstance(reply, Exception):
                raise reply
            return reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        call.calls = calls
        return call

    def test_repair_is_validated_and_activated(self):
        msg, text = self.changed_foxpost()
        parcels.ingest(self.home, msg, text, now=DEC15_NOON, get=_fake_geo)
        call = self.stub({"descriptor": self._draft(self._current()), "expect": {"code": "555000111"}})
        with mock.patch.object(places, "pin", return_value={"n": "x", "lat": 47.4543, "lon": 18.9511}):
            parcels.tend(self.home, self.send, call=call, now=DEC15_NOON + 60)
        self.assertEqual(len(call.calls), 1)
        self.assertLessEqual(call.calls[0]["max_tokens"], 4000)
        prompt = json.dumps(call.calls[0]["messages"], ensure_ascii=False)
        self.assertIn("Kód a rekeszhez", prompt)
        self.assertNotIn("Tokgalaxis", prompt)          # never another mail
        bodies = [b for _, b in self.sent]
        self.assertEqual(len(bodies), 2, bodies)
        self.assertIn("couldn't read", bodies[0])
        n = len(FIXTURES) + 1
        self.assertIn(f"FOXPOST changed its mail layout; I adjusted how I read it. All {n} test mails still read correctly.", bodies[1])
        self.assertTrue((self.home / "redde-push" / "parcel_layouts.json").exists())
        # The failing mail now reads, and its parcel became a reminder.
        self.assertEqual(parcels.parse(msg, text, now=msg["date"], home=self.home)["code"], "555000111")
        rec = next(p for p in parcels.load(self.home)["parcels"].values() if p.get("code"))
        self.assertEqual(rec["status"], "ready")
        self.assertIn("adjusted", parcels.slash(self.home, ["status"]).lower())

    def test_repair_that_breaks_an_old_fixture_is_rejected(self):
        msg, text = self.changed_foxpost()
        parcels.ingest(self.home, msg, text, now=DEC15_NOON, get=_fake_geo)
        draft = self._draft(self._current())
        draft["kinds"] = [{"kind": "ready", "any": ["."]}]   # reads the new mail, but case 3 is no longer "pay first"
        call = self.stub({"descriptor": draft})
        parcels.tend(self.home, self.send, call=call, now=DEC15_NOON + 60)
        self.assertFalse((self.home / "redde-push" / "parcel_layouts.json").exists())
        self.assertTrue((self.home / "redde-push" / "parcel_layouts.proposals.json").exists())
        self.assertEqual(parse(C3, home=self.home)["status"], "ready_unpaid")
        self.assertEqual(len(self.sent), 2)
        self.assertIn("kept the old way", self.sent[1][1])
        parcels.tend(self.home, self.send, call=call, now=DEC15_NOON + 120)
        self.assertEqual(len(call.calls), 1)
        self.assertEqual(len(self.sent), 2)

    def test_repair_with_a_code_not_in_the_mail_is_rejected(self):
        msg, text = self.changed_foxpost()
        parcels.ingest(self.home, msg, text, now=DEC15_NOON, get=_fake_geo)
        draft = self._draft(self._current())
        draft["fields"]["code"] = {"strategy": "const", "value": "999999"}
        parcels.tend(self.home, self.send, call=self.stub({"descriptor": draft}), now=DEC15_NOON + 60)
        self.assertFalse((self.home / "redde-push" / "parcel_layouts.json").exists())
        # A draft whose claimed reading has a code the mail doesn't contain.
        tmp2 = tempfile.TemporaryDirectory()
        self.addCleanup(tmp2.cleanup)
        home2 = Path(tmp2.name)
        parcels.ingest(home2, msg, text, now=DEC15_NOON, get=_fake_geo)
        parcels.tend(home2, self.send, call=self.stub({"descriptor": self._draft(self._current()), "expect": {"code": "999999"}}),
                     now=DEC15_NOON + 60)
        self.assertFalse((home2 / "redde-push" / "parcel_layouts.json").exists())
        self.assertNotIn("999999", json.dumps(parcels.load(home2), ensure_ascii=False))

    def test_credits_exhausted_no_retry_loop_alert_once(self):
        msg, text = self.changed_foxpost()
        parcels.ingest(self.home, msg, text, now=DEC15_NOON, get=_fake_geo)
        call = self.stub(RuntimeError("HTTP 402: insufficient credits"))
        for i in range(5):
            parcels.tend(self.home, self.send, call=call, now=DEC15_NOON + 60 * (i + 1))
        self.assertEqual(len(call.calls), 1)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("couldn't read", self.sent[0][1])

    def test_repair_off_by_setting_and_daily_cap(self):
        self.assertIn("off", parcels.slash(self.home, ["repair", "off"]))
        msg, text = self.changed_foxpost()
        parcels.ingest(self.home, msg, text, now=DEC15_NOON, get=_fake_geo)
        call = self.stub(RuntimeError("boom"))
        parcels.tend(self.home, self.send, call=call, now=DEC15_NOON + 60)
        self.assertEqual(call.calls, [])
        parcels.slash(self.home, ["repair", "on"])
        # Seven different drifts in a day: at most five model calls.
        for i in range(7):
            m, t = self.changed_foxpost(f"fx:d{i}")
            t = t.replace("Utánvételi összeg", "Utánvételi összeg " + "x" * (i + 1))   # a new label: a new layout
            parcels.ingest(self.home, m, t, now=DEC15_NOON + i, get=_fake_geo)
        for i in range(3):
            parcels.tend(self.home, self.send, call=call, now=DEC15_NOON + 600 + i)
        self.assertEqual(len(call.calls), 5)


if __name__ == "__main__":
    unittest.main()
