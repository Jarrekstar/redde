"""python3 scripts/fork-tests.py -p 'test_places_life360.py'

Places from Home Assistant's Life360 trackers (fork, redde-push/places.py): the owner's Life360
tracker read without being attached to their person, its real observation time (`last_seen`), its
speed, only ever the owner's (never another person's), the stopped-phone arrival rule, and what
`/redde-push places` shows. Coordinates and names are invented; the attribute shape is the one the
Life360 integration gives (checked live 2026-12-15)."""
import importlib
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from test_calls import plugin  # noqa: F401  (loads redde_push)

places = importlib.import_module("redde_push.places")
lists = plugin.lists

PIN = (47.3870, 18.9050)       # the pinned shop
OFFICE = (47.4500, 18.9800)    # about 9 km away
HER_SPOT = (47.3871, 18.9051)  # the other person, at the pinned shop
BUDAPEST = timezone(timedelta(hours=1))


def north(lat, lon, metres):
    return lat + metres / 111_320.0, lon


def iso(at, tz=timezone.utc):
    return datetime.fromtimestamp(at, tz).isoformat()


def life360(entity_id, name, lat, lon, seen, updated=None, speed_kmh=0.0, driving=False, state="not_home",
            accuracy=15, reported=None, **extra):
    """A Life360 tracker as HA's /api/states gives it. `seen` is Life360's own observation time."""
    attrs = {"source_type": "gps", "latitude": lat, "longitude": lon, "gps_accuracy": accuracy,
             "speed": speed_kmh, "driving": driving, "address": "Kitalált utca 1, Érd", "place": None,
             "at_loc_since": iso((seen or updated) - 600, BUDAPEST), "battery_level": 80, "battery_charging": False,
             "wifi_on": True, "in_zones": [], "friendly_name": name}
    if seen is not None:
        attrs["last_seen"] = iso(seen, BUDAPEST)
    attrs.update(extra)
    row = {"entity_id": entity_id, "state": state, "attributes": attrs,
           "last_changed": iso(updated if updated is not None else seen),
           "last_updated": iso(updated if updated is not None else seen)}
    if reported is not None:
        row["last_reported"] = iso(reported)
    return row


def person(entity_id, name, trackers, lat=None, lon=None, at=0.0):
    attrs = {"friendly_name": name, "device_trackers": trackers}
    if lat is not None:
        attrs.update(latitude=lat, longitude=lon, gps_accuracy=40)
    return {"entity_id": entity_id, "state": "not_home", "attributes": attrs,
            "last_changed": iso(at), "last_updated": iso(at)}


def iphone(entity_id, name, lat, lon, at, accuracy=10, speed=0.0):
    return {"entity_id": entity_id, "state": "not_home", "last_changed": iso(at), "last_updated": iso(at),
            "attributes": {"source_type": "gps", "latitude": lat, "longitude": lon, "gps_accuracy": accuracy,
                           "speed": speed, "friendly_name": name}}


class Base(unittest.TestCase):
    OWNER_L360 = "device_tracker.life360_zoltan_patyi"
    HER_L360 = "device_tracker.life360_krisztina_bencsik"

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.env("HASS_PERSON=person.zoltan")
        self.now = 1_800_000_000.0

    def env(self, *lines):
        (self.home / ".env").write_text("HASS_URL=http://ha.local:8123\nHASS_TOKEN=abc\n" + "".join(l + "\n" for l in lines))

    def household(self, owner_fix, her_fix=None, iphones_at=None, owner_attached=False):
        """Two people; his two iPhones attached to him; each Life360 tracker attached to nobody unless asked."""
        at = iphones_at if iphones_at is not None else self.now - 6480   # 1 h 48 min old, at the office
        mine = ["device_tracker.zoltan_iphone", "device_tracker.zoltan_iphone_2"]
        if owner_attached:
            mine.append(self.OWNER_L360)
        states = [
            person("person.zoltan", "Zoltán Patyi", mine, *OFFICE, at=at),
            person("person.kriszti", "Kriszti", []),
            iphone("device_tracker.zoltan_iphone", "Zoltán iPhone", *OFFICE, at=at),
            iphone("device_tracker.zoltan_iphone_2", "Zoltán iPhone 2", *OFFICE, at=at, accuracy=35),
            life360(self.OWNER_L360, "Zoltán Patyi", **owner_fix),
        ]
        if her_fix is not None:
            states.append(life360(self.HER_L360, "Krisztina Bencsik", **her_fix))
        return states

    def read(self, states, now):
        return places.ha_read(self.home, now=now, fetch=lambda: states)

    def kept_text(self):
        return (self.home / "redde-push" / "places.json").read_text()


class ResolutionTests(Base):
    def test_unattached_owner_tracker_becomes_a_provider(self):
        states = self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 30})
        self.read(states, self.now)
        fixes = places.load(self.home)["fixes"]
        self.assertIn(f"ha:{self.OWNER_L360}", fixes)
        self.assertEqual(places.load(self.home)["ha"]["life360"], "matched by name")
        me = places.where(self.home, self.now)
        self.assertTrue(me["known"])
        self.assertEqual(me["provider"], f"ha:{self.OWNER_L360}", "the 30 s old Life360 fix, not the 1 h 48 min iPhones")
        self.assertNotIn("zoltan_patyi", places.load(self.home)["ha"].get("phones", []),
                         "Life360 can't be asked for a fix")

    def test_two_people_two_trackers_only_the_owners(self):
        states = self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 30},
                                her_fix={"lat": HER_SPOT[0], "lon": HER_SPOT[1], "seen": self.now - 10})
        self.read(states, self.now)
        self.assertNotIn(f"ha:{self.HER_L360}", places.load(self.home)["fixes"])
        shown = places.slash(self.home, [])
        for text in (self.kept_text(), shown):
            self.assertNotIn("krisztina", text.lower())
            self.assertNotIn("bencsik", text.lower())
            self.assertNotIn(str(HER_SPOT[0]), text)
        self.assertNotIn("Kitalált", self.kept_text(), "Life360's address is never kept")

    def test_her_tracker_attached_to_her_is_never_his_even_by_setting(self):
        states = self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 30},
                                her_fix={"lat": HER_SPOT[0], "lon": HER_SPOT[1], "seen": self.now - 10})
        states[1]["attributes"]["device_trackers"] = [self.HER_L360]
        self.env("HASS_PERSON=person.zoltan", f"HASS_LIFE360={self.HER_L360}")
        self.read(states, self.now)
        self.assertNotIn(f"ha:{self.HER_L360}", places.load(self.home)["fixes"])
        problem = places.load(self.home)["ha"]["problem"]
        self.assertIn("HASS_LIFE360", problem)
        self.assertIn("another person", problem)
        self.assertNotIn("krisztina", (self.kept_text() + places.slash(self.home, [])).lower())

    def test_ambiguous_match_is_a_problem_not_a_guess(self):
        states = self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 30})
        states.append(life360("device_tracker.life360_zoltan", "Zoltán", *OFFICE, seen=self.now - 20))
        self.read(states, self.now)
        kept = places.load(self.home)
        self.assertFalse([p for p in kept["fixes"] if "life360" in p])
        self.assertIn("HASS_LIFE360", kept["ha"]["problem"])
        self.assertIn(self.OWNER_L360, kept["ha"]["problem"])
        self.assertIn("device_tracker.life360_zoltan", kept["ha"]["candidates"])
        self.assertIn("HASS_LIFE360", json.dumps(places.status(self.home, self.now), ensure_ascii=False))

    def test_no_confident_match_names_no_ones_tracker(self):
        states = self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 30},
                                her_fix={"lat": HER_SPOT[0], "lon": HER_SPOT[1], "seen": self.now - 10})
        states = [s for s in states if s["entity_id"] != self.OWNER_L360]
        self.read(states, self.now)
        kept = places.load(self.home)
        self.assertFalse([p for p in kept["fixes"] if "life360" in p])
        self.assertIn("HASS_LIFE360", kept["ha"]["problem"])
        self.assertNotIn("krisztina", kept["ha"]["problem"])

    def test_surname_alone_is_not_a_confident_match(self):
        states = self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 30})
        states[-1] = life360("device_tracker.life360_patyi", "Patyi", *OFFICE, seen=self.now - 30)
        self.read(states, self.now)
        self.assertFalse([p for p in places.load(self.home)["fixes"] if "life360" in p])

    def test_either_word_order_and_accents(self):
        states = self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 30})
        states[-1] = life360("device_tracker.life360_patyi_zoltan", "PATYI Zoltán", *OFFICE, seen=self.now - 30)
        self.read(states, self.now)
        self.assertIn("ha:device_tracker.life360_patyi_zoltan", places.load(self.home)["fixes"])

    def test_setting_wins_from_any_profile(self):
        states = self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 30})
        states.append(life360("device_tracker.life360_phone_a", "Phone A", *PIN, seen=self.now - 5))
        (self.home / "profiles" / "mr-frog").mkdir(parents=True)
        (self.home / "profiles" / "mr-frog" / ".env").write_text("HASS_LIFE360=device_tracker.life360_phone_a\n")
        self.read(states, self.now)
        fixes = places.load(self.home)["fixes"]
        self.assertIn("ha:device_tracker.life360_phone_a", fixes)
        self.assertNotIn(f"ha:{self.OWNER_L360}", fixes, "the setting, not a name match")
        self.assertEqual(places.load(self.home)["ha"]["life360"], "set by HASS_LIFE360")

    def test_setting_that_is_missing_is_a_problem(self):
        self.env("HASS_PERSON=person.zoltan", "HASS_LIFE360=device_tracker.life360_nobody")
        self.read(self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 30}), self.now)
        kept = places.load(self.home)
        self.assertIn("HASS_LIFE360", kept["ha"]["problem"])
        self.assertNotIn(f"ha:{self.OWNER_L360}", kept["fixes"], "a wrong setting isn't overridden by a guess")

    def test_unavailable_or_unknown_is_not_used(self):
        for state in ("unavailable", "unknown"):
            with self.subTest(state=state):
                self.home = Path(tempfile.mkdtemp())
                self.env("HASS_PERSON=person.zoltan")
                states = self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 30, "state": state})
                self.read(states, self.now)
                self.assertNotIn(f"ha:{self.OWNER_L360}", places.load(self.home)["fixes"])

    def test_going_unavailable_ends_the_settled_reading(self):
        fix = {"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 7200}
        self.read(self.household(fix, iphones_at=self.now - 9000), self.now)
        self.assertTrue(places.where(self.home, self.now).get("settled"))
        self.read(self.household({**fix, "state": "unavailable"}, iphones_at=self.now - 9000), self.now + 60)
        self.assertFalse(places.where(self.home, self.now + 60).get("settled"))

    def test_attached_to_the_person_is_offered_once(self):
        states = self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 30}, owner_attached=True)
        used = self.read(states, self.now)
        fixes = places.load(self.home)["fixes"]
        self.assertEqual(sorted(fixes), sorted(["ha:person.zoltan", "ha:device_tracker.zoltan_iphone",
                                                "ha:device_tracker.zoltan_iphone_2", f"ha:{self.OWNER_L360}"]))
        self.assertEqual(used, 4)
        self.assertEqual(places.load(self.home)["ha"]["life360"], "attached to the person")

    def test_another_owners_old_fixes_are_dropped(self):
        places.offer(self.home, "ha:device_tracker.someone_else", *PIN, accuracy_m=5, at=self.now - 10)
        places.offer(self.home, "tesla", *OFFICE, accuracy_m=15, at=self.now - 10)
        self.read(self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 30}), self.now)
        fixes = places.load(self.home)["fixes"]
        self.assertNotIn("ha:device_tracker.someone_else", fixes)
        self.assertIn("tesla", fixes, "the car is not Home Assistant's to drop")


class TimeAndSpeedTests(Base):
    def fix_at(self, **owner_fix):
        self.read(self.household({"lat": OFFICE[0], "lon": OFFICE[1], **owner_fix}), self.now)
        return places.load(self.home)["fixes"][f"ha:{self.OWNER_L360}"]["at"]

    def test_last_seen_older_than_last_updated(self):
        self.assertEqual(self.fix_at(seen=self.now - 900, updated=self.now - 20), self.now - 900)

    def test_last_seen_newer_than_last_updated(self):
        self.assertEqual(self.fix_at(seen=self.now - 20, updated=self.now - 900), self.now - 20)

    def test_last_seen_timezone_is_honoured(self):
        at = self.now - 120
        states = self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": at})
        states[-1]["attributes"]["last_seen"] = datetime.fromtimestamp(at, timezone(timedelta(hours=-7))).isoformat()
        self.read(states, self.now)
        self.assertEqual(places.load(self.home)["fixes"][f"ha:{self.OWNER_L360}"]["at"], at)

    def test_fallbacks_last_reported_then_last_updated(self):
        self.assertEqual(self.fix_at(seen=None, updated=self.now - 900, reported=self.now - 40), self.now - 40)
        self.home = Path(tempfile.mkdtemp())
        self.env("HASS_PERSON=person.zoltan")
        self.assertEqual(self.fix_at(seen=None, updated=self.now - 900), self.now - 900)

    def test_naive_last_seen_is_not_guessed(self):
        states = self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 30, "updated": self.now - 300})
        states[-1]["attributes"]["last_seen"] = "2027-01-15T08:00:00"
        self.read(states, self.now)
        self.assertEqual(places.load(self.home)["fixes"][f"ha:{self.OWNER_L360}"]["at"], self.now - 300)

    def test_a_clock_ahead_is_not_the_future(self):
        self.assertEqual(self.fix_at(seen=self.now + 600), self.now)

    def test_speed_is_km_h_and_driving_counts_as_moving(self):
        self.read(self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 400, "speed_kmh": 50,
                                  "driving": True}), self.now)
        fix = places.load(self.home)["fixes"][f"ha:{self.OWNER_L360}"]
        self.assertAlmostEqual(fix["speed"], 50 / 3.6, places=2)
        self.assertFalse(places._fresh(fix, self.now), "moving: 5 min, not 30")
        self.assertFalse(places._fresh({**fix, "speed": 0.0, "driving": True}, self.now), "the driving flag alone")
        self.assertTrue(places._fresh({**fix, "speed": 0.0, "driving": False}, self.now))


class ArrivalTests(Base):
    """The stationary-phone problem, replayed."""

    def setUp(self):
        super().setUp()
        lists.change(self.home, {"action": "make", "title": "Groceries", "kind": "shopping"})
        args = {"action": "add", "list": "Groceries", "items": ["sour cream"], "where": "Spar, Érd",
                "lat": PIN[0], "lon": PIN[1]}
        places.attach(self.home, args, lists.change(self.home, args), now=self.now - 3600, asker=lambda h: False,
                      wait=0)
        self.cards = []

    def tick(self, states, now):
        self.read(states, now)
        return places.visits(self.home, now, asker=lambda h: False, send=lambda c: self.cards.append((now, c)) or True)

    def drive_in(self, t0, last=None, her=None):
        """Life360 polled every 60 s while driving at 50 km/h toward the pin; `last` is the fix at t0."""
        trail = [(t0 - 180, 2500), (t0 - 120, 1670), (t0 - 60, 830)]
        for at, metres in trail:
            fix = {"lat": north(*PIN, -metres)[0], "lon": PIN[1], "seen": at - 5, "speed_kmh": 50, "driving": True}
            self.tick(self.household(fix, her_fix=her), at)
        last = last or {"lat": north(*PIN, -30)[0], "lon": PIN[1], "seen": t0, "speed_kmh": 0, "driving": True}
        return last

    def test_stopped_at_the_pin_card_within_a_minute_then_quiet(self):
        t0 = self.now
        last = self.drive_in(t0)
        self.tick(self.household(last), t0 + 45)     # the next poll sees the stopped fix
        self.assertEqual(len(self.cards), 1, "arrival card from moving-then-stopped")
        self.assertLessEqual(self.cards[0][0] - t0, 60)
        self.assertIn("sour cream", self.cards[0][1]["title"])
        for later in range(105, 600, 60):               # ten minutes: the entity stays quiet
            self.tick(self.household(last), t0 + later)
        self.assertEqual(len(self.cards), 1, "one card a visit")
        me = places.where(self.home, t0 + 600)
        seen, why, _ = places.presence(me, *PIN)
        self.assertEqual(seen, "unknown", "not 'away' because the entity stayed quiet")
        two_hours = t0 + 7200
        self.tick(self.household(last), two_hours)
        seen, why, _ = places.presence(places.where(self.home, two_hours), *PIN)
        self.assertNotEqual(seen, "there", "no 'there' from a 2 h old fix")
        self.assertNotEqual(seen, "away")

    @mock.patch.dict(os.environ, {"REDDE_PLACE_APPROACH": "off"})
    def test_drive_by_is_no_arrival(self):
        """The stop rule alone (approach notice off): a drive-by is no arrival. With it on, a drive-by
        is one approach notice (test_places_approach.py)."""
        t0 = self.now
        passing = {"lat": north(*PIN, -30)[0], "lon": PIN[1], "seen": t0, "speed_kmh": 50, "driving": True}
        self.drive_in(t0, last=passing)
        self.tick(self.household(passing), t0 + 20)
        beyond = {"lat": north(*PIN, 800)[0], "lon": PIN[1], "seen": t0 + 60, "speed_kmh": 50, "driving": True}
        self.tick(self.household(beyond), t0 + 80)
        self.assertEqual(self.cards, [])

    @mock.patch.dict(os.environ, {"REDDE_PLACE_APPROACH": "off"})
    def test_a_lone_stopped_fix_without_the_drive_needs_a_second_fix(self):
        """The there/stop rules alone (approach notice off: one good fresh fix at 20 m is an approach
        notice by itself)."""
        t0 = self.now
        here = {"lat": north(*PIN, -20)[0], "lon": PIN[1], "seen": t0, "speed_kmh": 0}
        self.tick(self.household(here), t0 + 10)
        self.assertEqual(self.cards, [], "one fix with no moving before it: not yet")
        self.tick(self.household({**here, "seen": t0 + 70}), t0 + 80)
        self.assertEqual(len(self.cards), 1, "two fixes a minute apart (the old rule)")

    def test_stationary_at_the_office_says_so_and_not_the_pin(self):
        t0 = self.now
        office = {"lat": OFFICE[0], "lon": OFFICE[1], "seen": t0 - 7200, "state": "AGCO"}
        self.tick(self.household(office, iphones_at=t0 - 7300), t0)   # the iPhones went quiet before Life360
        me = places.where(self.home, t0)
        self.assertFalse(me["known"])
        self.assertTrue(me["settled"])
        self.assertIn("2 h ago", me["note"])
        self.assertIn("AGCO", me["note"])
        self.assertNotIn("device_tracker", me["note"])
        seen, why, dist = places.presence(me, *PIN)
        self.assertEqual(seen, "unknown")
        self.assertGreater(dist, 5000)
        self.assertEqual(self.cards, [])

    def test_her_tracker_at_the_pin_is_no_card_for_him(self):
        t0 = self.now
        office = {"lat": OFFICE[0], "lon": OFFICE[1], "seen": t0 - 30}
        for at, metres, speed in ((t0 - 120, 1600, 50), (t0 - 60, 800, 50), (t0, 20, 0)):
            her = {"lat": north(*PIN, -metres)[0], "lon": PIN[1], "seen": at, "speed_kmh": speed, "driving": speed > 0}
            self.tick(self.household(office, her_fix=her), at + 10)
        self.tick(self.household(office, her_fix=her), t0 + 75)
        self.assertEqual(self.cards, [])
        self.assertNotIn("krisztina", self.kept_text().lower())


class StatusTests(Base):
    def test_each_provider_with_age_accuracy_speed_and_use(self):
        self.read(self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 30, "speed_kmh": 0}), self.now)
        shown = places.status(self.home, self.now)
        rows = {r["source"]: r for r in shown["providers"]}
        self.assertIn("Life360 (Zoltán Patyi)", rows)
        life = rows["Life360 (Zoltán Patyi)"]
        self.assertEqual((life["age"], life["accuracy_m"], life["speed_kmh"], life["used"]), ("just now", 15, 0, True))
        self.assertFalse(rows["Zoltán iPhone (Home Assistant app)"]["used"])
        self.assertEqual(rows["Zoltán iPhone (Home Assistant app)"]["age"], "2 h ago")
        text = json.dumps({k: v for k, v in shown.items() if k != "ha"}, ensure_ascii=False)
        self.assertNotIn("device_tracker", text, "no internal ids where the owner reads")

    def test_nothing_usable_shows_the_problem(self):
        states = self.household({"lat": OFFICE[0], "lon": OFFICE[1], "seen": self.now - 30})
        states.append(life360("device_tracker.life360_zoltan", "Zoltán", *OFFICE, seen=self.now - 20))
        self.read(states, self.now + 4 * 3600)
        shown = places.status(self.home, self.now + 4 * 3600)
        self.assertFalse(shown["where"]["known"])
        self.assertIn("HASS_LIFE360", shown["ha"]["problem"])

    def test_how_often_each_tracker_changes_is_measured(self):
        t0 = self.now
        for i in range(4):   # moving: a new fix every poll
            fix = {"lat": north(*PIN, -2000 + 600 * i)[0], "lon": PIN[1], "seen": t0 + 60 * i - 5, "speed_kmh": 40,
                   "driving": True}
            self.read(self.household(fix, iphones_at=t0 - 6480), t0 + 60 * i)
        for i in range(4, 10):   # still: the same fix poll after poll
            self.read(self.household({"lat": PIN[0], "lon": PIN[1], "seen": t0 + 230, "speed_kmh": 0},
                                     iphones_at=t0 - 6480), t0 + 60 * i)
        rows = {r["source"]: r for r in places.status(self.home, t0 + 600)["measured"]}
        life = rows["Life360 (Zoltán Patyi)"]
        self.assertEqual(life["moving"]["changes"], 4)
        self.assertEqual(life["moving"]["median_gap_s"], 60)
        self.assertEqual(life["unchanged_polls"], 5)
        self.assertEqual(rows["Zoltán iPhone (Home Assistant app)"]["unchanged_polls"], 9)


if __name__ == "__main__":
    unittest.main()
