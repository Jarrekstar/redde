"""python3 scripts/fork-tests.py -p 'test_household.py'

Home routines (fork, redde-push/household.py, Mr. Frog's household module): routines learned from
HA history (manual starts only), offered once when due, the tapped plan run exactly as offered,
and every reason not to."""
import importlib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from test_calls import plugin  # noqa: F401  (loads the plugin package)

household = importlib.import_module("redde_push.household")

TZ = ZoneInfo("Europe/Budapest")
NOW = datetime(2026, 12, 14, 18, 25, tzinfo=TZ)   # a Monday
LIGHT, AC, CAR = "light.living_room", "climate.living_room_ac", "climate.tesla_model_3"


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


class House:
    """Home Assistant in a dict: two weeks of the household switching things on by hand."""

    def __init__(self, entities=(LIGHT,), hour=18, minute=30, who="u-person", kind="", settings=None):
        self.states = {"sun.sun": {"entity_id": "sun.sun", "state": "below_horizon"},
                       "person.zoltan": {"entity_id": "person.zoltan", "state": "home"}}
        self.history, self.logbook, self.gets = {}, {}, []
        for entity in entities:
            self.states[entity] = {"entity_id": entity, "state": "off",
                                   "last_changed": iso(NOW - timedelta(hours=20)),
                                   "attributes": {"friendly_name": "Living Room " + ("AC" if "climate" in entity else "Light")}}
            rows, book = [], []
            for back in range(1, 15):
                day = (NOW - timedelta(days=back)).date()
                if day.weekday() >= 5:
                    continue
                on = datetime(day.year, day.month, day.day, hour, minute + back % 5, tzinfo=TZ)
                mode, temp = (settings or {}).get(back, ("cool", 23.0)) if "climate" in entity else ("on", None)
                rows += [{"state": "off", "last_changed": iso(on - timedelta(hours=8))},
                         {"state": mode, "last_changed": iso(on), "attributes": {"temperature": temp}},
                         {"state": "off", "last_changed": iso(on + timedelta(hours=3))}]
                book.append({"when": iso(on), "context_user_id": who, "context_event_type": kind})
            self.history[entity], self.logbook[entity] = rows, book

    def get(self, path):
        self.gets.append(path)
        if path == "/api/states":
            return list(self.states.values())
        for entity in self.history:
            if path.startswith("/api/history/") and path.endswith(f"filter_entity_id={entity}"):
                return [self.history[entity]]
            if path.startswith("/api/logbook/") and path.endswith(f"entity={entity}"):
                return self.logbook[entity]
        return []


class Kit(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.sent, self.cleared, self.calls = [], [], []

    def step(self, house, at=NOW, own=()):
        return household.step(self.home, house.get, at.timestamp(), tz=TZ, own_user_ids=own,
                              send=lambda card: self.sent.append(card) or f"n{len(self.sent)}",
                              clear=self.cleared.append)

    def tap(self, house, request, at=NOW):
        return household.took(self.home, request, house.get,
                              lambda service, targets, data: self.calls.append((service, targets, data)),
                              at.timestamp(), tz=TZ)


class LearnAndAsk(Kit):
    def test_a_lamp_switched_on_by_hand_on_weekdays_is_offered_when_due(self):
        house = House()
        result = self.step(house)
        self.assertEqual(len(self.sent), 1, result["skipped"])
        card = self.sent[0]
        self.assertIn("Living Room light usually goes on around 18:3", card["title"])
        self.assertIn("on 10 of the last 10 weekdays", card["title"])
        self.assertIn(household.TAG, card["request"])

    def test_not_due_yet_asks_nothing(self):
        self.step(House(), NOW - timedelta(hours=2))
        self.assertEqual(self.sent, [])

    def test_automations_are_not_habits(self):
        self.step(House(who="", kind="automation_triggered"))
        self.assertEqual(self.sent, [])

    def test_what_the_plugin_did_itself_is_not_a_habit(self):
        self.step(House(who="u-plugin"), own=("u-plugin",))
        self.assertEqual(self.sent, [])

    def test_daylight_nobody_home_or_already_on_hold_it_back(self):
        for change in ({"sun.sun": "above_horizon"}, {"person.zoltan": "not_home"}, {LIGHT: "on"}):
            self.home = Path(tempfile.mkdtemp())
            house = House()
            for entity, value in change.items():
                house.states[entity]["state"] = value
            self.step(house)
            self.assertEqual(self.sent, [], change)

    def test_asked_once_one_question_at_a_time(self):
        house = House()
        self.step(house)
        self.step(house, NOW + timedelta(minutes=6))
        self.assertEqual(len(self.sent), 1)

    def test_history_is_read_again_only_every_few_hours(self):
        house = House()
        self.step(house)
        reads = len([g for g in house.gets if g.startswith("/api/history/")])
        self.step(house, NOW + timedelta(minutes=6))
        self.assertEqual(len([g for g in house.gets if g.startswith("/api/history/")]), reads)

    def test_an_ac_comes_with_the_settings_the_household_agreed_on(self):
        house = House(entities=(AC,))
        self.step(house)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("cooling at 23 °C", self.sent[0]["title"])
        steps = household.load(self.home)["offers"][0]["plan"]["steps"]
        self.assertEqual([(s["service"], s["data"]) for s in steps],
                         [("set_hvac_mode", {"hvac_mode": "cool"}), ("set_temperature", {"temperature": 23.0})])

    def test_an_ac_whose_last_starts_disagree_is_never_guessed(self):
        self.step(House(entities=(AC,), settings={3: ("heat", 21.0)}))
        self.assertEqual(self.sent, [])

    def test_the_car_is_never_touched(self):
        house = House(entities=(CAR,))
        self.step(house)
        self.assertEqual(self.sent, [])
        self.assertFalse(any("history" in g for g in house.gets))


class Tap(Kit):
    def test_a_tap_runs_the_plan_offered_and_says_so(self):
        house = House()
        self.step(house)
        note = self.tap(house, self.sent[0]["request"], NOW + timedelta(minutes=2))
        self.assertEqual(self.calls, [("light.turn_on", [LIGHT], {})])
        self.assertIn("already did it", note)
        self.assertEqual(household.load(self.home)["offers"][0]["status"], "taken")
        self.assertIn("lapsed", self.tap(house, self.sent[0]["request"]))
        self.assertEqual(len(self.calls), 1)   # (twice is not twice)

    def test_a_late_tap_does_nothing(self):
        house = House()
        self.step(house)
        note = self.tap(house, self.sent[0]["request"], NOW + timedelta(hours=1))
        self.assertEqual(self.calls, [])
        self.assertIn("lapsed", note)

    def test_rechecked_before_running(self):
        house = House()
        self.step(house)
        house.states[LIGHT]["state"] = "on"
        note = self.tap(house, self.sent[0]["request"], NOW + timedelta(minutes=2))
        self.assertEqual(self.calls, [])
        self.assertIn("already on", note)

    def test_a_changed_plan_is_refused(self):
        house = House()
        self.step(house)
        with household.changing(self.home) as state:
            state["offers"][0]["plan"]["steps"][0]["entity_id"] = "light.kitchen"
        note = self.tap(house, self.sent[0]["request"], NOW + timedelta(minutes=2))
        self.assertEqual(self.calls, [])
        self.assertIn("changed", note)

    def test_other_messages_are_not_offers(self):
        self.assertEqual(self.tap(House(), "turn on the living room light"), "")


class Lapse(Kit):
    def test_a_lapsed_question_leaves_the_phone_and_counts_against_it(self):
        house = House()
        self.step(house)
        later = NOW + timedelta(minutes=25)
        self.step(house, later)
        self.assertEqual(self.cleared, ["n1"])
        self.assertEqual(household.load(self.home)["offers"][0]["status"], household.EXPIRED)

    def test_ignored_questions_rest_the_routine_longer_each_time(self):
        day = 86400
        now = NOW
        self.assertIsNone(household.cooldown_reason([(now.timestamp() - 2 * day, household.EXPIRED)], now, TZ))
        two = [(now.timestamp() - day, household.EXPIRED), (now.timestamp() - 2 * day, household.DECLINED)]
        self.assertIn("resting 3 days", household.cooldown_reason(two, now, TZ))
        held = [(now.timestamp() - 600, household.UNDELIVERED)]
        self.assertEqual(household.cooldown_reason(held, now, TZ), "held a moment ago")


if __name__ == "__main__":
    unittest.main()
