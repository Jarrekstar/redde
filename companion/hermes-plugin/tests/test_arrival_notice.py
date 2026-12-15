"""python3 scripts/fork-tests.py -p 'test_arrival_notice.py'

The arrival notice's presentation (fork, redde-push/places.py, 2026-12-15). The owner's first real
run: the Tesco notice came with both codes, but a tap opened Redde on the chat list, and the card he
found later read like a data log ("FOXPOST · code 222581511", sender, locker, "nothing to pay", "390 m
away"). Now:

- (with REDDE_ARRIVAL_BOTCHAT=off since the same day's "push plus cards", test_arrival_botchat.py)
  the notice is a briefing-style note (`k` "routine", `x` "brief", `i` "place-arrival", `p` "default",
  no bot, no run session): Redde opens a briefing whole on a tap (Notifier.route, `task == "brief"`);
- one buzz a visit: the check-off cards go beside it as an ideas note marked quiet (`z` "drawer");
- short, warm words: the place's everyday name, one line per parcel with its code, and only what to
  pay, and a deadline within 24 h;
- "I collected the Alza one" drops that parcel from later notices; the other stays.
"""
from __future__ import annotations

import importlib
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

PLUGIN = Path(__file__).resolve().parent.parent / "redde-push"
if str(PLUGIN.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN.parent))

core = importlib.import_module("redde-push.core")
lists = importlib.import_module("redde-push.lists")
parcels = importlib.import_module("redde-push.parcels")
places = importlib.import_module("redde-push.places")

from test_parcels import ALZA_BODY, ALZA_MSG, FOXPOST_FWD_BODY, FOXPOST_FWD_MSG, _fake_geo  # noqa: E402

BUDAPEST = ZoneInfo("Europe/Budapest")
TESCO = {"n": "Tesco, 2040 Budaörs, Kinizsi út 1-3.", "lat": 47.4543, "lon": 18.9511}


def at(text: str) -> float:
    """A Budapest wall time as a timestamp."""
    return datetime.fromisoformat(text).replace(tzinfo=BUDAPEST).timestamp()


NOW = at("2026-12-15 10:00")


def parcel_item(**parcel) -> dict:
    return {"list": "Parcel pickups", "id": parcel.get("code") or "x", "text": "parcel", "kind": "todo",
            "parcel": {"status": "ready", **parcel}}


ALZA = dict(courier="AlzaBox", display="AlzaBox", code="795591", code_display="795 591", sender="Alza.hu",
            item="Kávéfőző", locker="AlzaBox Budaörs Tesco", deadline_ts=at("2026-12-18 20:00"),
            deadline_label="Fri Dec 18 20:00", cod_zero=True)
FOX = dict(courier="FOXPOST", display="FOXPOST", code="222581511", code_display="222581511", sender="Muziker",
           locker="FOXPOST A-BOX Budaörs Tesco", deadline_ts=at("2026-12-19 23:59"), cod_paid=True)
ZBOX = dict(courier="FOXPOST", display="FOXPOST Z-BOX", status="ready_unpaid", auth_code="000111", cod="4560 Ft",
            locker="FOXPOST Z-BOX Budaörs Tesco", deadline_ts=at("2026-12-17 11:52"))


def errand(*items, place=TESCO) -> dict:
    return {"key": "k", "place": place, "items": list(items)}


class Wording(unittest.TestCase):
    def test_two_parcels(self):
        said = places.notice_for(errand(parcel_item(**ALZA), parcel_item(**FOX)), now=NOW)
        self.assertEqual(said, {"title": "📦 2 parcels waiting at Tesco",
                                "body": "Alza locker: 795 591\nFOXPOST: 222581511"})

    def test_one_parcel(self):
        said = places.notice_for(errand(parcel_item(**FOX)), now=NOW)
        self.assertEqual(said, {"title": "📦 Your FOXPOST parcel is waiting at Tesco", "body": "Code: 222581511"})

    def test_the_same_words_on_approach_and_there(self):
        both = errand(parcel_item(**ALZA), parcel_item(**FOX))
        self.assertEqual(places.notice_for(both, 380, NOW), places.notice_for(both, None, NOW))

    def test_nothing_utilitarian(self):
        said = json.dumps(places.notice_for(errand(parcel_item(**ALZA), parcel_item(**FOX)), 390, NOW), ensure_ascii=False)
        for gone in ("paid", "nothing to pay", "Alza.hu", "Muziker", "Kávéfőző", "locker A", "A-BOX", "390", " m ",
                     "Dec 18", "Dec 19", " · ", "**", "`", "k\""):
            self.assertNotIn(gone, said)

    def test_pay_first_parcel_says_what_to_pay_and_never_calls_the_payment_code_an_opening_code(self):
        alone = places.notice_for(errand(parcel_item(**ZBOX)), now=NOW)
        self.assertEqual(alone["title"], "📦 Your FOXPOST parcel is waiting at Tesco")
        self.assertEqual(alone["body"], "Pay 4560 Ft first with payment code 000111. The opening code comes by mail "
                                        "once it's paid. The payment code doesn't open the locker.")
        self.assertNotIn("Code:", alone["body"])
        both = places.notice_for(errand(parcel_item(**ZBOX), parcel_item(**ALZA)), now=NOW)
        self.assertEqual(both["body"].splitlines(),
                         ["FOXPOST Z-BOX: pay 4560 Ft first (payment code 000111, not the opening code)",
                          "Alza locker: 795 591"])
        card = places.cards_for(errand(parcel_item(**ZBOX), parcel_item(**ALZA)), now=NOW)[0]
        self.assertEqual(card["title"], "FOXPOST Z-BOX: pay 4560 Ft first")
        self.assertIn("Payment code 000111, not the opening code.", card["why"])

    def test_cash_on_delivery_to_pay_is_said(self):
        said = places.notice_for(errand(parcel_item(**{**ALZA, "cod": "12 490 Ft"})), now=NOW)
        self.assertEqual(said["body"], "Code: 795 591 (12 490 Ft to pay)")
        said = places.notice_for(errand(parcel_item(**{**ALZA, "cod": "12 490 Ft", "cod_paid": True})), now=NOW)
        self.assertEqual(said["body"], "Code: 795 591", "paid already: nothing said")

    def test_shopping_errand(self):
        milk = {"list": "Groceries", "id": "1", "text": "milk", "kind": "shopping"}
        eggs = {"list": "Groceries", "id": "2", "text": "eggs", "kind": "shopping"}
        spar = {"n": "Spar, Érd", "lat": 47.39, "lon": 18.9}
        self.assertEqual(places.notice_for(errand(milk, eggs, place=spar), now=NOW),
                         {"title": "🛒 At Spar", "body": "milk, eggs"})
        self.assertEqual(places.notice_for(errand(milk, eggs, place=spar), 300, NOW)["title"], "🛒 Near Spar")
        pills = {"list": "To do", "id": "3", "text": "prescription", "kind": "todo"}
        self.assertEqual(places.notice_for(errand(pills, place={"n": "Gyógyszertár, Érd"}), now=NOW)["title"],
                         "📍 At Gyógyszertár")
        mixed = places.notice_for(errand(parcel_item(**FOX), milk), now=NOW)
        self.assertEqual(mixed["body"], "Code: 222581511\n🛒 Also: milk")

    def test_deadline_only_within_a_day(self):
        today = {**FOX, "deadline_ts": at("2026-12-15 20:00")}
        tomorrow = {**FOX, "deadline_ts": at("2026-12-16 08:00")}
        later = {**FOX, "deadline_ts": at("2026-12-16 10:01")}
        self.assertEqual(places.notice_for(errand(parcel_item(**today)), now=NOW)["body"], "Code: 222581511 (due today)")
        self.assertEqual(places.notice_for(errand(parcel_item(**tomorrow)), now=NOW)["body"],
                         "Code: 222581511 (due tomorrow)")
        self.assertEqual(places.notice_for(errand(parcel_item(**later)), now=NOW)["body"], "Code: 222581511")
        two = places.notice_for(errand(parcel_item(**{**ALZA, "deadline_ts": at("2026-12-15 20:00")}),
                                       parcel_item(**later)), now=NOW)
        self.assertEqual(two["body"], "Alza locker: 795 591 (due today)\nFOXPOST: 222581511")

    def test_hungarian_place_names_kept_whole(self):
        said = places.notice_for(errand(parcel_item(**FOX), place={"n": "Tesco Hipermarket Törökbálint, Raktárvárosi út"}),
                                 now=NOW)
        self.assertEqual(said["title"], "📦 Your FOXPOST parcel is waiting at Tesco Hipermarket Törökbálint")


class Delivery(unittest.TestCase):
    """What `arrive` (the loop's notify) sends, as the phone gets it, with REDDE_ARRIVAL_BOTCHAT=off.
    (2026-12-15, "push plus cards": by default the arrival is Mr. Frog's note and his cards in his
    chat, test_arrival_botchat.py; this briefing and its quiet ideas note are what off brings back.)"""

    def setUp(self):
        env = mock.patch.dict("os.environ", {"REDDE_ARRIVAL_BOTCHAT": "off"})
        env.start()
        self.addCleanup(env.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.store = core.Store(self.home / "redde-push")
        self.store.add({"id": "dev", "name": "iPhone", "relay": "https://relay.example", "pub": "A" * 43, "key": "B" * 43})
        self.pushed = []
        patcher = mock.patch.object(core, "push", side_effect=lambda d, w, **k: self.pushed.append(dict(w)) or {"apns": 200})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_one_briefing_that_a_tap_opens_and_the_check_off_card_quietly(self):
        sent = places.arrive(self.home, self.store, errand(parcel_item(**ALZA), parcel_item(**FOX)), None, NOW)
        self.assertTrue(sent)
        loud = [n for n in self.pushed if not n.get("z")]
        self.assertEqual(len(loud), 1, "one notification that rings, one per visit")
        note = loud[0]
        # The briefing route (Shared/PushSeal.swift `fill`: `x` -> userInfo "task", `AgentBriefing.id(of:)`
        # -> "briefing"; Notifier.route: task == "brief" opens BriefingsInbox.showNewest(id:)).
        self.assertEqual((note["k"], note["x"], note["i"], note["p"], note["l"]),
                         ("routine", "brief", places.ARRIVAL_JOB, "default", "now"))
        self.assertNotIn("j", note, "no run session: a tap opens the briefing, never a chat")
        self.assertNotIn("o", note, "not a goal's check-in (that opens the goal)")
        self.assertNotIn("d", note)
        self.assertEqual((note["t"], note["b"]), ("📦 2 parcels waiting at Tesco", "Alza locker: 795 591\nFOXPOST: 222581511"))
        quiet = [n for n in self.pushed if n.get("z")]
        self.assertEqual([(n["k"], n["z"], n.get("l")) for n in quiet], [("ideas", "drawer", "now")],
                         "the Do It cards: in the deck, no sound or banner (and never held for a summary)")
        self.assertEqual([c["t"] for c in quiet[0]["y"]], ["Alza locker: 795 591", "FOXPOST: 222581511"])
        self.assertTrue(all("check off" in c["r"] for c in quiet[0]["y"]))

    def test_nothing_sent_nothing_disarmed(self):
        self.store.remove("dev")
        self.assertFalse(places.arrive(self.home, self.store, errand(parcel_item(**FOX)), None, NOW))
        self.assertEqual(self.pushed, [])

    def test_dont_show_on_the_arrival_briefing_is_honoured(self):
        self.store.set_mutes(["dev"], {f"j:default|{places.ARRIVAL_JOB}": 0})
        self.assertFalse(places.arrive(self.home, self.store, errand(parcel_item(**FOX)), None, NOW))
        self.assertEqual(self.pushed, [])


class Collected(unittest.TestCase):
    """"I collected the Alza one": only that parcel drops out of later notices; the other stays."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.now = 1765800000.0
        for msg, body in ((ALZA_MSG, ALZA_BODY), (FOXPOST_FWD_MSG, FOXPOST_FWD_BODY)):
            parcels.ingest(self.home, msg, body, now=self.now, get=_fake_geo)
        both = places.errands(self.home)
        self.assertEqual(len(both), 1)
        self.assertEqual(len(both[0]["items"]), 2)

    def left(self) -> dict:
        found = places.errands(self.home)
        self.assertEqual(len(found), 1)
        return places.notice_for(found[0], now=self.now)

    def test_mark_collected_by_courier_drops_only_that_one(self):
        self.assertEqual(parcels.mark_collected(self.home, "I collected the Alza one", now=self.now + 60), 1)
        said = self.left()
        self.assertEqual(said["title"], "📦 Your FOXPOST parcel is waiting at Tesco")
        self.assertIn("551029", said["body"])
        self.assertNotIn("842913", said["body"])
        statuses = sorted(p["status"] for p in parcels.load(self.home)["parcels"].values())
        self.assertEqual(statuses, ["collected", "ready"])

    def test_mark_collected_by_code_and_words_that_name_nothing(self):
        self.assertEqual(parcels.mark_collected(self.home, "the one parcel", now=self.now), 0, "names nothing")
        self.assertEqual(parcels.mark_collected(self.home, "GLS", now=self.now), 0)
        self.assertEqual(parcels.mark_collected(self.home, "551 029", now=self.now), 1)
        self.assertIn("842913", self.left()["body"])

    def test_the_slash_command(self):
        said = parcels.slash(self.home, ["collected", "alza"])
        self.assertIn("Marked 1 parcel collected", said)
        self.assertNotIn("842913", self.left()["body"])

    def test_ticking_its_list_item_off_marks_it_collected_and_a_reminder_does_not_bring_it_back(self):
        kept = next(k for k in lists.load(self.home) if k["title"] == parcels.LIST_TITLE)
        alza = next(i for i in kept["items"] if "842" in i["text"] or "842913" in json.dumps(i.get("parcel")))
        lists.change(self.home, {"action": "check", "list": kept["id"], "items": [alza["id"]]})
        rec = next(p for p in parcels.load(self.home)["parcels"].values() if p.get("code") == "842913")
        self.assertEqual(rec["status"], "collected")
        reminder = {**ALZA_MSG, "id": "acc1:INBOX:199", "date": self.now + 7200}
        parcels.ingest(self.home, reminder, ALZA_BODY, now=self.now + 7200, get=_fake_geo)
        self.assertNotIn("842913", self.left()["body"], "the same mail again doesn't put it back")


if __name__ == "__main__":
    unittest.main()
