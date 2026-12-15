"""python3 scripts/fork-tests.py -p 'test_places.py'

Places (fork, redde-push/places.py): where the person is from HA (companion app, Life360) and the
car, errands as list items with a place, the card when they're verifiably there, and the
2026-12-13 Spar incident replayed."""
import importlib
import json
import logging
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_calls import Relay, paired, plugin, read
from test_places_life360 import iphone, life360, person

places = importlib.import_module("redde_push.places")
core, lists, trace = plugin.core, plugin.lists, plugin.ideas.gate.trace

SPAR = (47.3870, 18.9050)


def near(lat, lon, metres_north):
    return lat + metres_north / 111_320.0, lon


class Base(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        (self.home / ".env").write_text("HASS_URL=http://ha.local:8123\nHASS_TOKEN=abc\n")
        self.now = 1_800_000_000.0


class FusionTests(Base):
    def test_most_precise_fresh_fix_wins(self):
        places.offer(self.home, "ha:device_tracker.life360_z", *SPAR, accuracy_m=120, at=self.now - 30)
        places.offer(self.home, "ha:device_tracker.pixel", *near(*SPAR, 20), accuracy_m=10, at=self.now - 20)
        places.offer(self.home, "tesla", *near(*SPAR, 5000), accuracy_m=5, at=self.now - 4000)   # stale
        me = places.where(self.home, self.now)
        self.assertEqual(me["provider"], "ha:device_tracker.pixel")
        self.assertEqual(me["accuracy_m"], 10)
        self.assertNotIn("tesla", me["providers"])

    def test_nothing_fresh_is_said_plainly(self):
        places.offer(self.home, "tesla", *SPAR, accuracy_m=5, at=self.now - 7200)
        me = places.where(self.home, self.now)
        self.assertFalse(me["known"])
        self.assertIn("too old", me["note"])

    def test_presence_numbers(self):
        there = {"known": True, "lat": near(*SPAR, 40)[0], "lon": SPAR[1], "accuracy_m": 15, "age_s": 30, "as_of": "now"}
        self.assertEqual(places.presence(there, *SPAR)[0], "there")
        rough = {**there, "accuracy_m": 120}
        self.assertEqual(places.presence(rough, *SPAR)[0], "unknown", "Life360's rough fix alone isn't 'there'")
        old = {**there, "age_s": 600}
        self.assertEqual(places.presence(old, *SPAR)[0], "unknown")
        away = {**there, "lat": near(*SPAR, 3000)[0]}
        self.assertEqual(places.presence(away, *SPAR)[0], "away")


class HomeAssistantTests(Base):
    def states(self, at):
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(at))
        return [
            {"entity_id": "person.zoltan", "state": "not_home", "last_updated": stamp,
             "attributes": {"latitude": SPAR[0], "longitude": SPAR[1], "gps_accuracy": 30,
                            "device_trackers": ["device_tracker.pixel", "device_tracker.life360_zoltan"]}},
            {"entity_id": "device_tracker.pixel", "state": "not_home", "last_updated": stamp,
             "attributes": {"latitude": SPAR[0], "longitude": SPAR[1], "gps_accuracy": 12, "source_type": "gps"}},
            {"entity_id": "device_tracker.life360_zoltan", "state": "not_home", "last_updated": stamp,
             "attributes": {"latitude": SPAR[0], "longitude": SPAR[1], "gps_accuracy": 90, "source_type": "gps"}},
            {"entity_id": "person.guest", "state": "home", "attributes": {}},
        ]

    def test_each_tracker_of_their_person_is_a_provider(self):
        used = places.ha_read(self.home, now=self.now, fetch=lambda: self.states(self.now - 10))
        self.assertEqual(used, 3)
        status = places.status(self.home, self.now)
        self.assertEqual(set(places.load(self.home)["fixes"]), {"ha:person.zoltan", "ha:device_tracker.pixel",
                                                                "ha:device_tracker.life360_zoltan"})
        self.assertEqual(len(status["providers"]), 3, "each shown by what the person reads, not its entity id")
        self.assertEqual(status["ha"]["phones"], ["pixel"], "the companion app, not Life360, can be asked")

    def test_two_people_need_a_name(self):
        states = self.states(self.now)
        states[3]["attributes"] = {"device_trackers": ["device_tracker.x"]}
        self.assertEqual(places.ha_read(self.home, now=self.now, fetch=lambda: states), 0)
        (self.home / ".env").write_text("HASS_URL=http://ha.local\nHASS_TOKEN=abc\nHASS_PERSON=person.zoltan\n")
        self.assertEqual(places.ha_read(self.home, now=self.now, fetch=lambda: states), 3)

    def test_a_fresh_fix_is_asked_within_the_limits(self):
        places.ha_read(self.home, now=self.now, fetch=lambda: self.states(self.now))
        asked = []
        post = lambda path, body: asked.append((path, body))
        self.assertTrue(places.locate(self.home, now=self.now, post=post))
        self.assertEqual(asked, [("/api/services/notify/mobile_app_pixel", {"message": "request_location_update"})])
        self.assertFalse(places.locate(self.home, now=self.now + 30, post=post), "at most every 75 s")
        self.assertTrue(places.locate(self.home, now=self.now + 80, post=post))


class ErrandTests(Base):
    def setUp(self):
        super().setUp()
        lists.change(self.home, {"action": "make", "title": "Groceries", "kind": "shopping"})

    def add(self, **kw):
        args = {"action": "add", "list": "Groceries", "items": ["sour cream", "broccoli"], "where": "Spar, Érd",
                "lat": SPAR[0], "lon": SPAR[1], **kw}
        said = lists.change(self.home, args)
        return places.attach(self.home, args, said, now=self.now, asker=lambda home: False, wait=0)

    def test_saved_while_there_comes_at_once(self):
        places.offer(self.home, "ha:device_tracker.pixel", *near(*SPAR, 30), accuracy_m=10, at=self.now - 5)
        said = self.add()
        self.assertIn("You're at Spar", said["say"])
        cards = []
        self.assertEqual(places.visits(self.home, self.now + 30, asker=lambda h: False, send=lambda c: cards.append(c) or True), 1)
        self.assertIn("sour cream, broccoli", cards[0]["title"])
        self.assertIn("check off", cards[0]["request"])
        self.assertEqual(places.visits(self.home, self.now + 90, asker=lambda h: False, send=lambda c: cards.append(c) or True), 0,
                         "once a visit")

    @mock.patch.dict(os.environ, {"REDDE_PLACE_APPROACH": "off"})
    def test_spar_incident_replayed(self):
        """2026-12-13: errand saved from the car park with an old, rough fix. No 'you're there' then;
        a verified arrival (two good fixes a minute apart) later sends the list. (The 'there' rule
        alone: with the approach notice on, the first good fix at 20 m already notifies, see
        test_places_approach.py.)"""
        places.offer(self.home, "ha:device_tracker.life360_z", *near(*SPAR, 200), accuracy_m=140, at=self.now - 900)
        asked = []
        args = {"action": "add", "list": "Groceries", "items": ["sour cream", "cold cuts"], "where": "Spar, Érd",
                "lat": SPAR[0], "lon": SPAR[1]}
        said = places.attach(self.home, args, lists.change(self.home, args), now=self.now,
                             asker=lambda home: asked.append(1) or False, wait=0)
        self.assertIn("can't tell", said["say"])
        self.assertEqual(asked, [1], "a fresh fix was asked for")
        cards = []
        send = lambda c: cards.append(c) or True
        places.visits(self.home, self.now + 10, asker=lambda h: False, send=send)
        self.assertEqual(cards, [], "rough and old: nothing")
        places.offer(self.home, "ha:device_tracker.pixel", *near(*SPAR, 20), accuracy_m=8, at=self.now + 3600)
        places.visits(self.home, self.now + 3601, asker=lambda h: False, send=send)
        self.assertEqual(cards, [], "one fix: not yet")
        places.offer(self.home, "ha:device_tracker.pixel", *near(*SPAR, 25), accuracy_m=8, at=self.now + 3670)
        places.visits(self.home, self.now + 3671, asker=lambda h: False, send=send)
        self.assertEqual(len(cards), 1)
        self.assertIn("cold cuts", cards[0]["title"])

    def test_checked_off_is_no_longer_an_errand(self):
        self.add()
        lists.change(self.home, {"action": "check", "list": "Groceries", "items": ["sour cream", "broccoli"]})
        self.assertEqual(places.errands(self.home), [])

    def test_here_lists_them_and_skips_the_card(self):
        self.add()
        said = places.here(self.home, "spar", now=self.now)
        self.assertEqual(said["errands"][0]["items"], ["sour cream", "broccoli"])
        places.offer(self.home, "ha:device_tracker.pixel", *SPAR, accuracy_m=5, at=self.now + 10)
        places.offer(self.home, "ha:device_tracker.pixel", *SPAR, accuracy_m=5, at=self.now + 80)
        cards = []
        places.visits(self.home, self.now + 81, asker=lambda h: False, send=lambda c: cards.append(c) or True)
        self.assertEqual(cards, [])

    def test_redde_places_arrival_brings_the_errands_into_the_answer(self):
        self.add()
        message = ("Arrived at Spar\n\n[Redde: sent because the user just arrived at Spar, as they set in Redde's "
                   "Places; answer briefly]")
        note = places.crossing(self.home, message, now=self.now)
        self.assertIn("sour cream, broccoli", note)
        self.assertIsNone(places.crossing(self.home, "hello", now=self.now))

    def test_unpinned_place_says_so(self):
        args = {"action": "add", "list": "Groceries", "items": ["stamps"], "where": "the post office"}
        said = places.attach(self.home, args, lists.change(self.home, args), now=self.now, get=lambda url: [], wait=0)
        self.assertIn("couldn't find", said["say"])
        self.assertEqual(places.errands(self.home)[0]["place"], {"n": "the post office"})

    def test_list_place_covers_its_items(self):
        args = {"action": "make", "title": "Aldi run", "items": ["eggs"], "where": "Aldi Tárnok", "lat": 47.36, "lon": 18.86}
        said = lists.change(self.home, args)
        places.attach(self.home, {**args, "items": []}, said, now=self.now, asker=lambda h: False, wait=0)
        lists.change(self.home, {"action": "add", "list": "Aldi run", "items": ["flour"]})
        found = [e for e in places.errands(self.home) if e["place"]["n"] == "Aldi Tárnok"]
        self.assertEqual([i["text"] for i in found[0]["items"]], ["eggs", "flour"])


class ToolAndLoopTests(Base):
    def test_the_errand_tool(self):
        tools = {}

        class Ctx:
            def register_tool(self, name, **kw):
                tools[name] = kw

        places.register(Ctx(), lambda: self.home)
        handle = tools["redde_errand"]["handler"]
        said = json.loads(handle({"action": "add", "items": ["milk"], "where": "Spar, Érd", "lat": SPAR[0], "lon": SPAR[1]}))
        self.assertIn("say", said)
        self.assertEqual([k["title"] for k in lists.load(self.home)], ["Spar"], "a list named for the place")
        lists.change(self.home, {"action": "make", "title": "Groceries", "kind": "shopping"})
        lists.change(self.home, {"action": "delete", "list": "Spar"})
        json.loads(handle({"action": "add", "items": ["eggs"], "where": "Spar, Érd", "lat": SPAR[0], "lon": SPAR[1]}))
        self.assertEqual([i["text"] for i in lists.load(self.home)[0]["items"]], ["eggs"], "their one shopping list")
        here = json.loads(handle({"action": "here", "where": "Spar"}))
        self.assertEqual(here["errands"][0]["items"], ["eggs"])
        self.assertLess(len(json.dumps(tools["redde_errand"]["schema"])), 2000)

    def test_the_loop_sends_a_now_card_past_the_gate(self):
        relay = Relay()
        self.addCleanup(relay.close)
        store = core.Store(self.home)
        key = paired(store, relay.url, "dev-z")
        (self.home / "redde-push").mkdir(exist_ok=True)
        (self.home / "redde-push" / "gate.json").write_text('{"budget": {"normal": 0}}')
        lists.change(self.home, {"action": "make", "title": "Groceries"})
        args = {"action": "add", "list": "Groceries", "items": ["milk"], "where": "Spar", "lat": SPAR[0], "lon": SPAR[1]}
        places.offer(self.home, "tesla", *SPAR, accuracy_m=5, at=time.time())
        places.attach(self.home, args, lists.change(self.home, args), asker=lambda h: False, wait=0)
        (self.home / ".env").write_text("")
        places._save(self.home, {**places.load(self.home), "ha_read_at": time.time(), "area_at": time.time()})
        self.assertEqual(places.look(self.home, store), 1)
        # (2026-12-15: the notice is a briefing a tap opens whole; the check-off card goes quietly beside it.)
        notes = [read(key, "dev-z", p["payload"]) for p in relay.pushes]
        loud = [m for m in notes if not m.get("z")]
        self.assertEqual(len(loud), 1, "one notification that rings")
        made = loud[0]
        self.assertEqual((made["k"], made.get("x"), made.get("i"), made.get("l")), ("routine", "brief", "place-arrival", "now"))
        self.assertEqual((made["t"], made["b"]), ("🛒 At Spar", "milk"))
        self.assertNotIn("z", made, "asked for: never quiet")
        self.assertEqual([(m["k"], m.get("z")) for m in notes if m.get("z")], [("ideas", "drawer")])
        self.assertEqual(trace.read(self.home)[-1]["code"], "errand")

    def test_towns_from_area_history(self):
        for h in range(5):
            places.offer(self.home, "tesla", *SPAR, accuracy_m=5, at=self.now + h * 3600)
            places.sample_area(self.home, self.now + h * 3600, get=lambda url: {"address": {"town": "Érd"}})
        self.assertEqual(places.towns(self.home, self.now + 5 * 3600)[0]["value"], "Érd")

    def test_a_held_old_places_lock_does_not_block_places_state(self):
        """Old processes (pre-fix code, up for days) hold places.lock for ever after their old
        self-deadlock: `_locked` uses places-data.lock, so a read/write still completes."""
        import fcntl
        import threading
        folder = self.home / "redde-push"
        folder.mkdir(parents=True, exist_ok=True)
        old = open(folder / "places.lock", "w")
        self.addCleanup(old.close)
        fcntl.flock(old, fcntl.LOCK_EX)              # another process's handle, held throughout
        done = []

        def work():
            places.offer(self.home, "tesla", *SPAR, accuracy_m=5, at=self.now)
            with places.changing(self.home) as state:
                state["probe"] = 1
            done.append(places.load(self.home).get("probe"))

        worker = threading.Thread(target=work, daemon=True)
        started = time.monotonic()
        worker.start()
        worker.join(1.0)
        self.assertEqual(done, [1], "places state read and written while places.lock is held")
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertTrue((folder / "places-data.lock").is_file())

    def test_routines_loop_lock_does_not_deadlock_places_write(self):
        """Gap 1: routines.py previously used rooms_lock('places') which collided with places.lock
        inside places._locked(), self-deadlocking before places.json was ever written."""
        store = core.Store(self.home)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(self.now - 10))
        states = [
            {"entity_id": "person.zoltan", "state": "not_home", "last_updated": stamp,
             "attributes": {"latitude": SPAR[0], "longitude": SPAR[1], "gps_accuracy": 15,
                            "device_trackers": ["device_tracker.zoltan_phone"]}},
            {"entity_id": "device_tracker.zoltan_phone", "state": "not_home", "last_updated": stamp,
             "attributes": {"latitude": SPAR[0], "longitude": SPAR[1], "gps_accuracy": 10, "source_type": "gps"}},
            {"entity_id": "person.kriszti", "state": "home", "last_updated": stamp,
             "attributes": {"latitude": 47.49, "longitude": 19.04, "gps_accuracy": 10,
                            "device_trackers": ["device_tracker.kriszti_phone"]}},
            {"entity_id": "device_tracker.kriszti_phone", "state": "home", "last_updated": stamp,
             "attributes": {"latitude": 47.49, "longitude": 19.04, "gps_accuracy": 10, "source_type": "gps"}},
        ]
        # HASS_URL/HASS_TOKEN in main .env, HASS_PERSON in a profile .env
        (self.home / "profiles" / "mr-frog").mkdir(parents=True)
        (self.home / "profiles" / "mr-frog" / ".env").write_text("HASS_PERSON=person.zoltan\n")
        with store.rooms_lock("home") as mine:
            self.assertTrue(mine)
            used = places.ha_read(self.home, now=self.now, fetch=lambda: states)
        self.assertEqual(used, 2)
        self.assertTrue((self.home / "redde-push" / "places.json").is_file())
        me = places.where(self.home, self.now)
        self.assertTrue(me["known"])
        self.assertEqual(me["provider"], "ha:device_tracker.zoltan_phone")
        self.assertNotIn("ha:device_tracker.kriszti_phone", me["providers"])
        self.assertNotIn("ha:person.kriszti", me["providers"])

    def test_unset_hass_person_with_two_people_surfaces_problem_and_never_uses_other(self):
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(self.now - 10))
        states = [
            {"entity_id": "person.zoltan", "state": "not_home", "last_updated": stamp,
             "attributes": {"latitude": SPAR[0], "longitude": SPAR[1], "gps_accuracy": 15,
                            "device_trackers": ["device_tracker.z"]}},
            {"entity_id": "person.kriszti", "state": "home", "last_updated": stamp,
             "attributes": {"latitude": 47.49, "longitude": 19.04, "gps_accuracy": 10,
                            "device_trackers": ["device_tracker.k"]}},
        ]
        self.assertEqual(places.ha_read(self.home, now=self.now, fetch=lambda: states), 0)
        me = places.where(self.home, self.now)
        self.assertFalse(me["known"])
        self.assertIn("HASS_PERSON", me["note"])
        self.assertIn("person.zoltan", me["note"])


class OwnerGuardTests(Base):
    """The live household's shapes (2026-12-15; coordinates invented): person.zoltan "Zoltan" with two
    iPhones, person.kriszti "Kriszti" with her Samsung, and two Life360 trackers attached to nobody,
    "Zoltan Patyi" and "Krisztina Bencsik". The owner is never located from her tracker."""
    MINE = "device_tracker.life360_zoltan_patyi"
    HERS = "device_tracker.life360_krisztina_bencsik"
    OFFICE = (47.4500, 18.9800)
    HER_SPOT = (47.3871, 18.9051)

    def setUp(self):
        super().setUp()
        self.env("HASS_PERSON=person.zoltan")

    def env(self, *lines):
        (self.home / ".env").write_text("HASS_URL=http://ha.local:8123\nHASS_TOKEN=abc\n" + "".join(l + "\n" for l in lines))

    def household(self, her_samsung="SM-S911B"):
        at = self.now - 30
        return [
            person("person.zoltan", "Zoltan", ["device_tracker.zoltan_iphone", "device_tracker.zoltan_iphone_2"],
                   *self.OFFICE, at=at),
            person("person.kriszti", "Kriszti", ["device_tracker.sm_s911b"]),
            iphone("device_tracker.zoltan_iphone", "Zoltan iPhone", *self.OFFICE, at=at),
            iphone("device_tracker.zoltan_iphone_2", "Zoltan iPhone 2", *self.OFFICE, at=at, accuracy=35),
            iphone("device_tracker.sm_s911b", her_samsung, *self.HER_SPOT, at=at),
            life360(self.MINE, "Zoltan Patyi", *self.OFFICE, seen=self.now - 20),
            life360(self.HERS, "Krisztina Bencsik", *self.HER_SPOT, seen=self.now - 5, accuracy=5),
        ]

    def read(self, states):
        return places.ha_read(self.home, now=self.now, fetch=lambda: states)

    def life360_fixes(self):
        return sorted(p for p in places.load(self.home).get("fixes") or {} if "life360" in p)

    def test_her_tracker_set_for_the_owner_is_refused(self):
        self.env("HASS_PERSON=person.zoltan", f"HASS_LIFE360={self.HERS}")
        self.read(self.household())
        kept = places.load(self.home)
        self.assertEqual(self.life360_fixes(), [], "no Life360 fix from her tracker (and no guess instead)")
        problem = kept["ha"]["problem"]
        self.assertIn("HASS_LIFE360", problem)
        self.assertIn("person.kriszti", problem)
        self.assertIn("person.zoltan", problem)
        self.assertIn("no Life360 fix used", problem)
        self.assertIn("ha:device_tracker.zoltan_iphone", kept["fixes"], "his other providers still work")
        me = places.where(self.home, self.now)
        self.assertTrue(me["known"])
        self.assertEqual(me["provider"], "ha:device_tracker.zoltan_iphone")
        self.assertAlmostEqual(me["lat"], self.OFFICE[0])

    def test_tracker_named_like_her_attached_tracker_is_refused(self):
        self.env("HASS_PERSON=person.zoltan", "HASS_LIFE360=device_tracker.life360_kb")
        states = self.household(her_samsung="Bencsik Galaxy")
        states.append(life360("device_tracker.life360_kb", "K. Bencsik", *self.HER_SPOT, seen=self.now - 5))
        self.read(states)
        self.assertEqual(self.life360_fixes(), [])
        self.assertIn("person.kriszti", places.load(self.home)["ha"]["problem"])

    def test_owner_tracker_set_by_setting_is_used(self):
        self.env("HASS_PERSON=person.zoltan", f"HASS_LIFE360={self.MINE}")
        self.read(self.household())
        kept = places.load(self.home)
        self.assertEqual(self.life360_fixes(), [f"ha:{self.MINE}"])
        self.assertEqual(kept["ha"]["life360"], "set by HASS_LIFE360")
        self.assertNotIn("problem", kept["ha"])

    def test_single_name_matches_one_whole_word_when_unique(self):
        self.read(self.household())
        kept = places.load(self.home)
        self.assertEqual(self.life360_fixes(), [f"ha:{self.MINE}"], '"Zoltan" is one whole word of "Zoltan Patyi"')
        self.assertEqual(kept["ha"]["life360"], "matched by name")
        self.assertNotIn("problem", kept["ha"])

    def test_single_name_with_two_trackers_having_the_word_is_ambiguous(self):
        states = self.household()
        states.append(life360("device_tracker.life360_zoltan_kovacs", "Zoltan Kovacs", *self.OFFICE, seen=self.now - 20))
        self.read(states)
        kept = places.load(self.home)
        self.assertEqual(self.life360_fixes(), [], "no guess")
        self.assertIn("more than one", kept["ha"]["problem"])
        self.assertEqual(kept["ha"]["candidates"], ["device_tracker.life360_zoltan_kovacs", self.MINE])

    def test_single_name_claimed_by_another_person_is_not_matched(self):
        states = self.household()
        states.append(person("person.zoltan_jr", "Zoltan", []))
        self.read(states)
        self.assertEqual(self.life360_fixes(), [])
        self.assertIn("HASS_LIFE360", places.load(self.home)["ha"]["problem"])

    def test_single_name_is_not_a_prefix(self):
        self.env("HASS_PERSON=person.kriszti")
        self.read(self.household())
        kept = places.load(self.home)
        self.assertEqual(self.life360_fixes(), [], '"Kriszti" is not "Krisztina": left to HASS_LIFE360')
        self.assertIn("no Life360 tracker is clearly person.kriszti's", kept["ha"]["problem"])

    def test_her_tracker_never_reaches_the_store_status_or_logs(self):
        # (as an earlier read with the hole would have left it)
        places.offer(self.home, f"ha:{self.HERS}", *self.HER_SPOT, accuracy_m=5, at=self.now - 60,
                     label="Life360 (Krisztina Bencsik)")
        self.env("HASS_PERSON=person.zoltan", f"HASS_LIFE360={self.HERS}")
        logger = logging.getLogger("redde_push")
        seen = []
        handler = logging.Handler(level=logging.DEBUG)
        handler.emit = lambda record: seen.append(record.getMessage())
        before = logger.level
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
        try:
            self.read(self.household())
            self.read(self.household())
            shown = places.slash(self.home, []) + json.dumps(places.status(self.home, self.now), ensure_ascii=False)
        finally:
            logger.removeHandler(handler)
            logger.setLevel(before)
        stored = (self.home / "redde-push" / "places.json").read_text()
        for text in (stored, shown, "\n".join(seen)):
            low = text.lower()
            for hers in ("krisztina", "bencsik", str(self.HER_SPOT[0]), "sm_s911b", "sm-s911b"):
                self.assertNotIn(hers.lower(), low)


if __name__ == "__main__":
    unittest.main()
