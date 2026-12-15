"""python3 scripts/fork-tests.py -p 'test_places_approach.py'

Errand notice on APPROACH (fork, redde-push/places.py, 2026-12-15): the owner wants the errand when
he gets near a place, every pass, even when he drives past; never repeated while he stays there.
Live shapes: his Life360 tracker (last_seen, speed in km/h, accuracy ~15 m) read through HA, his
iPhones gone quiet, her Life360 tracker beside it. Coordinates invented; the pin is 47.450674, 18.964396.
"""
import importlib
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_calls import plugin  # noqa: F401  (loads redde_push)
from test_places_life360 import Base as LifeBase, north

places = importlib.import_module("redde_push.places")
parcels = importlib.import_module("redde_push.parcels")
lists = plugin.lists

PIN = (47.450674, 18.964396)
ALDI = north(*PIN, 3000)           # a second errand place, 3 km north
FAR_OFFICE = north(*PIN, -9000)     # where the iPhones last were (stale anyway)
KMH = 45.0


class Approach(LifeBase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("REDDE_PLACE_APPROACH", None)
        lists.change(self.home, {"action": "make", "title": "Groceries", "kind": "shopping"})
        self.errand(["sour cream"], "Spar", PIN)
        self.cards = []
        self.notices = []   # (when, dist: None "there" else metres away, the notice)

    def errand(self, items, where, at):
        args = {"action": "add", "list": "Groceries", "items": items, "where": where, "lat": at[0], "lon": at[1]}
        places.attach(self.home, args, lists.change(self.home, args), now=self.now - 3600,
                      asker=lambda h: False, wait=0)

    def fix(self, metres, at, kmh=KMH, accuracy=15, pin=PIN):
        """His Life360 fix `metres` north of `pin` (negative: south), observed at `at`."""
        lat, lon = north(*pin, metres)
        return {"lat": lat, "lon": lon, "seen": at, "speed_kmh": kmh, "driving": kmh > 5, "accuracy": accuracy}

    def tick(self, owner_fix, now, her=None):
        states = self.household(owner_fix, her_fix=her, iphones_at=self.now - 6480)
        for s in states:   # the iPhones and the person entity sit far away (and are stale)
            if s["entity_id"] != self.OWNER_L360 and "latitude" in s["attributes"]:
                s["attributes"]["latitude"], s["attributes"]["longitude"] = FAR_OFFICE
        self.read(states, now)

        def notify(errand, dist, at):   # (the loop's own path: `look` sends `arrive`'s notice)
            self.cards.append((now, places.cards_for(errand, dist, at)))
            self.notices.append((now, dist, places.notice_for(errand, dist, at)))
            return True
        return places.visits(self.home, now, asker=lambda h: False, notify=notify)

    def drive(self, start_m, end_m, t0, step_s=30, kmh=KMH, pin=PIN):
        """Drives from `start_m` to `end_m` (north of the pin) at `kmh`, a fresh Life360 fix every
        `step_s` (5 s old when read), the last one at `end_m`. The time after the last fix."""
        per = kmh / 3.6 * step_s * (1 if end_m >= start_m else -1)
        metres, t = start_m, t0
        while (end_m - metres) * (1 if per > 0 else -1) > 1e-6:
            self.tick(self.fix(metres, t - 5, kmh, pin=pin), t)
            metres += per
            t += step_s
        self.tick(self.fix(end_m, t - 5, kmh, pin=pin), t)
        return t + step_s

    def stay(self, metres, t0, t1, step_s=30, kmh=0.0):
        t = t0
        while t <= t1:
            self.tick(self.fix(metres, t - 5, kmh), t)
            t += step_s
        return t

    def text(self, cards):
        return json.dumps(cards, ensure_ascii=False)


class ApproachTests(Approach):
    def test_a_approach_from_2km_one_notice_within_400m_none_while_staying(self):
        t = self.drive(-2100, -100, self.now)   # every 30 s at 45 km/h: ..., 600 m, 225 m, 100 m
        self.assertEqual(len(self.cards), 1, "one notice on the way in")
        at, cards = self.cards[0]
        # (2026-12-15, the notice's wording: no distance is said any more; it is what `notify` is given.)
        _, dist, notice = self.notices[0]
        self.assertIsNotNone(dist, "an approach notice")
        self.assertIn(places._metres(dist), (220, 230), "the first fix within 400 m, none at 600 m")
        self.assertEqual(notice, {"title": "🛒 Near Spar", "body": "sour cream"})
        self.assertIn("sour cream", self.text(cards))
        t = self.stay(-150, t, t + 1800, kmh=3)          # crawls, then parks, inside 400 m for 30 min
        self.stay(-60, t, t + 1800)
        self.assertEqual(len(self.cards), 1, "none while he stays")

    def test_b_drive_past_one_on_approach_none_on_departure(self):
        self.drive(-2000, 2000, self.now)
        self.assertEqual(len(self.cards), 1)
        self.assertIsNotNone(self.notices[0][1], "an approach notice, not a stop")

    def test_c_back_after_15_min_is_a_second_notice(self):
        t = self.drive(-1500, 0, self.now)
        self.assertEqual(len(self.cards), 1)
        t = self.drive(0, 1200, t)                         # away beyond 600 m
        t = self.stay(1200, t, self.now + 1200, kmh=0)     # waits there
        self.drive(1200, 100, t)                            # comes back
        self.assertEqual(len(self.cards), 2, "a second pass, a second notice")

    def test_c_back_within_15_min_waits_for_the_cooldown(self):
        t = self.drive(-1500, 0, self.now)
        first = self.cards[0][0]
        t = self.drive(0, 1000, t)
        t = self.drive(1000, 100, t)
        self.assertLess(t - first, places.COOLDOWN_S)
        self.assertEqual(len(self.cards), 1, "re-armed, but inside the 15 min")
        self.stay(100, t, first + places.COOLDOWN_S + 120)
        self.assertEqual(len(self.cards), 2, "once the cooldown ends")
        self.assertGreaterEqual(self.cards[1][0] - first, places.COOLDOWN_S)

    def test_d_approach_then_stop_is_one_notice(self):
        t = self.now
        for metres in (-1500, -1000, -700, -380):
            self.tick(self.fix(metres, t - 5), t)
            t += 30
        self.assertEqual(len(self.cards), 1, "approach notice at 380 m")
        self.assertEqual(places._metres(self.notices[0][1]), 380, "the approach notice, at 380 m")
        self.tick(self.fix(-40, t - 5, kmh=0), t)           # stopped at 40 m after moving
        self.tick(self.fix(-40, t + 55, kmh=0), t + 60)
        self.stay(-40, t + 90, t + 1200)
        self.assertEqual(len(self.cards), 1, "one notice for the visit")

    def test_d_first_report_inside_the_circle_is_a_stop_notice(self):
        t = self.now
        self.tick(self.fix(-1500, t - 5), t)
        self.tick(self.fix(-30, t + 85, kmh=0), t + 90)    # the phone's next word: stopped at the shop
        self.assertEqual(len(self.cards), 1)
        self.assertIsNone(self.notices[0][1], "a stop notice (there), not an approach")
        self.assertEqual(self.notices[0][2]["title"], "🛒 At Spar")
        why = places.status(self.home, t + 90)["errands"][0]["notice"]["why"]
        self.assertIn("stopped about", why)

    def test_e_stale_or_rough_fix_is_nothing(self):
        self.tick(self.fix(-100, self.now - 130), self.now)
        self.assertEqual(self.cards, [], "130 s old")
        self.tick(self.fix(-100, self.now + 55, accuracy=300), self.now + 60)
        self.assertEqual(self.cards, [], "±300 m")
        self.tick(self.fix(-100, self.now + 85, accuracy=120, kmh=10), self.now + 90)
        self.assertEqual(self.cards, [], "±120 m: worse than 100 m")
        self.tick(self.fix(-490, self.now + 115, accuracy=95), self.now + 120)
        self.assertEqual(len(self.cards), 1, "a rougher fix that still can't be farther than 400 m")

    def test_f_her_tracker_at_the_pin_is_nothing_for_him(self):
        t = self.now
        for metres, kmh in ((-1600, 50), (-800, 50), (-20, 0), (-20, 0)):
            her = {"lat": north(*PIN, metres)[0], "lon": PIN[1], "seen": t - 5, "speed_kmh": kmh,
                   "driving": kmh > 0, "accuracy": 5}
            self.tick(self.fix(-9000, t - 5, kmh=0), t, her=her)
            t += 60
        self.assertEqual(self.cards, [])

    def test_g_checked_off_is_nothing(self):
        lists.change(self.home, {"action": "check", "list": "Groceries", "items": ["sour cream"]})
        self.drive(-1500, 0, self.now)
        self.assertEqual(self.cards, [])

    def test_g_two_places_keep_their_own_state(self):
        self.errand(["eggs"], "Aldi", ALDI)
        t = self.drive(-1500, 0, self.now)
        self.assertEqual(len(self.cards), 1)
        self.assertIn("Spar", self.text(self.cards[0][1]))
        t = self.drive(0, 3000, t)                        # on to Aldi, 3 km north
        self.assertEqual(len(self.cards), 2)
        self.assertIn("Aldi", self.text(self.cards[1][1]))
        self.assertNotIn("Spar", self.text(self.cards[1][1]))
        shown = {e["place"]: e["notice"] for e in places.status(self.home, t)["errands"]}
        self.assertTrue(shown["Spar"]["armed"].startswith("armed"), "Spar re-armed: he is 3 km from it")
        self.assertTrue(shown["Aldi"]["armed"].startswith("disarmed"))

    def test_h_switched_off_is_the_old_behaviour(self):
        os.environ["REDDE_PLACE_APPROACH"] = "off"
        t = self.drive(-2000, 2000, self.now)
        self.assertEqual(self.cards, [], "a drive-past: nothing, as before")
        t = self.drive(2000, 0, t + 600)
        self.tick(self.fix(-30, t + 55, kmh=0), t + 60)    # stops after moving: the old card
        self.assertEqual(len(self.cards), 1)
        self.assertIsNone(self.notices[0][1], "the old card: stopped there")
        self.assertEqual(self.notices[0][2]["title"], "🛒 At Spar")
        t = self.drive(0, 1500, t + 600)
        t = self.drive(1500, 0, t + 1800)
        self.tick(self.fix(-30, t + 55, kmh=0), t + 60)
        self.assertEqual(len(self.cards), 1, "the old 4 h rule, not the 15 min one")

    def test_status_shows_armed_last_notice_and_why(self):
        t = self.drive(-1500, -200, self.now)
        shown = places.status(self.home, t)["errands"][0]
        self.assertEqual(shown["place"], "Spar")
        notice = shown["notice"]
        self.assertTrue(notice["armed"].startswith("disarmed"))
        self.assertIn("600 m", notice["armed"])
        self.assertRegex(notice["why"], r"^approach, about \d+ m")
        self.assertNotEqual(notice["last"], "none yet")
        text = json.dumps(places.status(self.home, t)["errands"], ensure_ascii=False)
        self.assertNotIn("device_tracker", text)
        self.assertNotIn("@", text, "no internal place keys")

    def test_locate_asked_when_within_1km_while_moving(self):
        asked = []
        states = self.household(self.fix(-800, self.now - 5), iphones_at=self.now - 6480)
        self.read(states, self.now)
        places.visits(self.home, self.now, asker=lambda h: asked.append(1) or True, send=lambda c: True, multi=True)
        self.assertEqual(asked, [1], "800 m and moving: ask for a fresh fix")
        self.assertEqual(self.cards, [], "but nothing notified")
        asked.clear()
        states = self.household(self.fix(-3000, self.now + 55), iphones_at=self.now - 6480)
        self.read(states, self.now + 60)
        places.visits(self.home, self.now + 60, asker=lambda h: asked.append(1) or True, send=lambda c: True)
        self.assertEqual(asked, [], "3 km: no ask")

    def test_here_disarms_until_he_leaves(self):
        places.here(self.home, "spar", now=self.now)
        t = self.stay(-40, self.now + 30, self.now + 7200 + 600)
        self.assertEqual(self.cards, [], "'I'm at Spar' covers this visit, even after its 2 h")
        t = self.drive(-40, -1500, t)
        self.drive(-1500, -200, t + 1800)
        self.assertEqual(len(self.cards), 1, "gone more than 600 m and back: a notice again")

    def test_the_car_near_the_pin_is_not_his_approach(self):
        t = self.now
        for metres in (-1500, -900, -300, -100):
            places.offer(self.home, "tesla", *north(*PIN, metres), accuracy_m=5, at=t - 5, speed=12.5)
            self.tick(self.fix(-9000, t - 5, kmh=0), t)
            t += 30
        self.assertEqual(self.cards, [], "anyone may drive the car")

    def test_g_parcel_past_its_deadline_is_nothing(self):
        lists.change(self.home, {"action": "check", "list": "Groceries", "items": ["sour cream"]})
        kept = lists.load(self.home)
        kept[0]["items"].append({"id": "p9", "text": "Foxpost · code 551 029", "done": False,
                                 "place": {"n": "Spar", "lat": PIN[0], "lon": PIN[1]},
                                 "parcel": {"title": "Foxpost · code 551 029", "why": "by Mon Dec 14 23:59",
                                            "deadline_ts": self.now - 60, "status": "ready"}})
        lists.save(self.home, kept)
        self.drive(-1500, 0, self.now)
        self.assertEqual(self.cards, [], "expired, even before the parcel sweep checks it off")


class ParcelCardTests(Approach):
    def parcel(self, **kw):
        record = {"courier": "Alza", "display": "AlzaBox", "item": "Kávéfőző", "locker": "Budaörs - Kinizsi út (TESCO)",
                  "code": "795591", "code_display": "795 591", "cod": "12 490 Ft", "status": "ready",
                  "deadline_label": "Wed Dec 16 23:59", **kw}
        texts = parcels._texts(record)
        return {**record, "title": texts["title"], "why": texts["why"]}

    def test_i_parcel_cards_keep_code_and_what_to_pay(self):
        # (2026-12-15: the cards say what the notice says, the code and anything to pay; no sender,
        # locker, "paid", far deadline or distance any more: the owner found those a data log.)
        errand = {"key": "k", "place": {"n": "Tesco Budaörs", "lat": PIN[0], "lon": PIN[1]},
                  "items": [{"list": "Parcel pickups", "id": "a", "text": "AlzaBox · code 795 591", "parcel": self.parcel()},
                            {"list": "Parcel pickups", "id": "b", "text": "Foxpost · code 551 029",
                             "parcel": self.parcel(display="FOXPOST", code="551029", code_display="551 029", cod=None,
                                                   cod_paid=True)}]}
        for dist in (None, 340):
            cards = places.cards_for(errand, dist)
            self.assertEqual(len(cards), 2, "one card per parcel")
            text = self.text(cards)
            for want in ("Alza locker: 795 591", "FOXPOST: 551 029", "12 490 Ft to pay", "Waiting at Tesco Budaörs"):
                self.assertIn(want, text)
            for gone in ('"k"', "paid", "Kávéfőző", "Kinizsi", "Wed Dec 16", " m from", "m away"):
                self.assertNotIn(gone, text)

    def test_i_approach_end_to_end_with_a_parcel_item(self):
        lists.change(self.home, {"action": "check", "list": "Groceries", "items": ["sour cream"]})
        kept = lists.load(self.home)
        kept[0]["items"].append({"id": "p1", "text": "AlzaBox · code 795 591", "done": False,
                                 "place": {"n": "Tesco Budaörs", "lat": PIN[0], "lon": PIN[1]},
                                 "parcel": self.parcel()})
        lists.save(self.home, kept)
        self.drive(-1500, 0, self.now)
        self.assertEqual(len(self.cards), 1)
        self.assertIn("795 591", self.text(self.cards[0][1]))
        self.assertEqual(self.notices[0][2], {"title": "📦 Your Alza parcel is waiting at Tesco Budaörs",
                                              "body": "Code: 795 591 (12 490 Ft to pay)"})


if __name__ == "__main__":
    unittest.main()
