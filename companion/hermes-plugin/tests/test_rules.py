"""python3 scripts/fork-tests.py -p 'test_rules.py'

The home's rules (fork, redde-push/rules.py + home.py, Mr. Frog's rules engine): one case per
shipped rule (fires, and holds back), the engine's own behaviour, and cards through the gate."""
import importlib
import json
import os
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

from test_calls import Relay, paired, plugin, read

rules = importlib.import_module("redde_push.rules")
sensed = importlib.import_module("redde_push.home")
core, trace = plugin.core, plugin.ideas.gate.trace

D = "2026-12-14"   # a Monday; the 15th is a workday, the 19th a Saturday


def at(text: str) -> float:
    shape = "%Y-%m-%d %H:%M:%S" if text.count(":") == 2 else "%Y-%m-%d %H:%M"
    return time.mktime(datetime.strptime(text, shape).timetuple())


class Kit:
    def __init__(self):
        self.home = Path(tempfile.mkdtemp())
        self.stale = []
        self.sent = []

    def state(self, subject, value, when, **attrs):
        with sensed.changing(self.home) as kept:
            facts = kept.setdefault("facts", {})
            sensed.note(facts, subject, value, at(when), attrs)
            facts[subject]["changed_at"] = at(when)

    def run(self, when):
        now = at(when)
        if self.stale:
            with sensed.changing(self.home) as kept:
                for row in self.stale:
                    kept.setdefault("sources", {})[row["id"]] = {"ok_at": now - row["stale_for_s"]}
        result = rules.step(self.home, now, send=lambda card, level, kinds: self.sent.append((card, level, kinds)) or "n1")
        assert not result["error"], result["error"]
        return result

    def fired(self, when):
        return {f["rule"] for f in self.run(when)["fired"]}


def away(k, since=f"{D} 09:00"):
    k.state("ha:house.occupied", False, since)


def home_(k, since=f"{D} 09:00"):
    k.state("ha:house.occupied", True, since)


def weather(k, temp):
    k.state("ha:weather.home", "cloudy", f"{D} 08:00", temperature=temp)


CASES = [
    ("bedroom_window_open_cold",
     lambda k: (k.state("ha:binary_sensor.bedroom_window_contact", "on", f"{D} 07:00"), weather(k, 3)), f"{D} 07:11",
     lambda k: (k.state("ha:binary_sensor.bedroom_window_contact", "on", f"{D} 07:00"), weather(k, 12)), f"{D} 07:11"),
    ("window_open_heat_on",
     lambda k: (k.state("ha:binary_sensor.bedroom_window_contact", "on", f"{D} 07:00"), weather(k, 5),
                k.state("ha:climate.heater", "heat", f"{D} 06:00", temperature=21)), f"{D} 07:16",
     lambda k: (k.state("ha:binary_sensor.bedroom_window_contact", "on", f"{D} 07:00"), weather(k, 5),
                k.state("ha:climate.heater", "heat", f"{D} 06:00", temperature=16)), f"{D} 07:16"),
    ("garage_open_long",
     lambda k: k.state("ha:binary_sensor.garage_door", "on", f"{D} 10:00"), f"{D} 10:21",
     lambda k: k.state("ha:binary_sensor.garage_door", "on", f"{D} 10:00"), f"{D} 10:15"),
    ("main_gate_open_long",
     lambda k: (home_(k), k.state("ha:binary_sensor.main_gate_contact", "on", f"{D} 10:00")), f"{D} 10:31",
     lambda k: k.state("ha:binary_sensor.main_gate_contact", "on", f"{D} 10:45"), f"{D} 11:00"),
    ("opening_at_night",
     lambda k: k.state("ha:binary_sensor.main_gate_contact", "on", f"{D} 23:40"), f"{D} 23:42",
     lambda k: k.state("ha:binary_sensor.main_gate_contact", "on", f"{D} 14:00"), f"{D} 14:02"),
    ("empty_house_alarm_off",
     lambda k: (away(k), k.state("ha:alarm_control_panel.alarmo", "disarmed", f"{D} 08:00")), f"{D} 09:11",
     lambda k: (away(k), k.state("ha:alarm_control_panel.alarmo", "armed_away", f"{D} 08:00")), f"{D} 09:11"),
    ("lights_left_away",
     lambda k: (away(k), k.state("ha:light.kitchen", "on", f"{D} 08:00", friendly_name="Kitchen")), f"{D} 09:11",
     lambda k: (home_(k), k.state("ha:light.kitchen", "on", f"{D} 08:00")), f"{D} 09:11"),
    ("doors_open_away",
     lambda k: (away(k), k.state("ha:binary_sensor.back_door", "on", f"{D} 09:00", device_class="door",
                                 friendly_name="Back door")), f"{D} 09:11",
     lambda k: (away(k), k.state("ha:binary_sensor.hall_motion", "on", f"{D} 09:00", device_class="motion")),
     f"{D} 09:11"),
    ("gate_opened_empty",
     lambda k: (away(k), k.state("ha:binary_sensor.main_gate_contact", "on", f"{D} 13:00")), f"{D} 13:01",
     lambda k: (home_(k), k.state("ha:binary_sensor.main_gate_contact", "on", f"{D} 13:00")), f"{D} 13:01"),
    ("gate_open_both_home",
     lambda k: (home_(k), k.state("ha:binary_sensor.main_gate_contact", "on", f"{D} 13:00")), f"{D} 13:46",
     lambda k: (home_(k), k.state("ha:binary_sensor.main_gate_contact", "off", f"{D} 13:00")), f"{D} 13:46"),
    ("arm_on_empty",
     lambda k: (away(k), *(k.state(f"ha:binary_sensor.{s}", "off", f"{D} 08:00")
                           for s in ("bedroom_window_contact", "main_gate_contact", "garage_door")),
                k.state("ha:alarm_control_panel.alarmo", "disarmed", f"{D} 08:00")), f"{D} 09:11",
     lambda k: (away(k), k.state("ha:binary_sensor.bedroom_window_contact", "on", f"{D} 08:00"),
                k.state("ha:alarm_control_panel.alarmo", "disarmed", f"{D} 08:00")), f"{D} 09:11"),
    ("frost_morning",
     lambda k: (k.state("ha:weather.today_min", -3.0, f"{D} 05:00"),
                k.state("ha:weather.precip_next_3h_mm", 0.0, f"{D} 05:00")), f"{D} 06:30",
     lambda k: (k.state("ha:weather.today_min", -3.0, "2026-12-19 05:00"),
                k.state("ha:weather.precip_next_3h_mm", 0.0, "2026-12-19 05:00")), "2026-12-19 06:30"),
    ("heavy_rain_morning",
     lambda k: k.state("ha:weather.precip_next_3h_mm", 6.5, f"{D} 06:00"), f"{D} 06:40",
     lambda k: k.state("ha:weather.precip_next_3h_mm", 1.0, f"{D} 06:00"), f"{D} 06:40"),
    ("car_low_before_workday",
     lambda k: (k.state("tesla:car1.battery_level", 28, f"{D} 18:00"),
                k.state("tesla:car1.plugged_in", False, f"{D} 18:00")), f"{D} 21:00",
     lambda k: (k.state("tesla:car1.battery_level", 28, "2026-12-18 18:00"),
                k.state("tesla:car1.plugged_in", False, "2026-12-18 18:00")), "2026-12-18 21:00"),
    ("car_charge_stalled",
     lambda k: (k.state("tesla:car1.plugged_in", True, f"{D} 18:00"),
                k.state("tesla:car1.charging_state", "Stopped", f"{D} 18:00"),
                k.state("tesla:car1.battery_level", 40, f"{D} 18:00")), f"{D} 18:50",
     lambda k: (k.state("tesla:car1.plugged_in", True, f"{D} 18:00"),
                k.state("tesla:car1.charging_state", "Complete", f"{D} 18:00"),
                k.state("tesla:car1.battery_level", 80, f"{D} 18:00")), f"{D} 18:50"),
    ("car_big_trip",
     lambda k: (k.state("tesla:car1.last_trip_km", 42.5, f"{D} 17:30"),
                k.state("tesla:car1.battery_level", 51, f"{D} 17:30")), f"{D} 17:31",
     lambda k: k.state("tesla:car1.last_trip_km", 8.0, f"{D} 17:30"), f"{D} 17:31"),
    ("car_cold_night_unplugged",
     lambda k: (k.state("tesla:car1.outside_temp", -1.0, f"{D} 19:00"),
                k.state("tesla:car1.battery_level", 45, f"{D} 19:00"),
                k.state("tesla:car1.plugged_in", False, f"{D} 19:00")), f"{D} 20:00",
     lambda k: (k.state("tesla:car1.outside_temp", -1.0, f"{D} 19:00"),
                k.state("tesla:car1.battery_level", 45, f"{D} 19:00"),
                k.state("tesla:car1.plugged_in", True, f"{D} 19:00")), f"{D} 20:00"),
    ("car_departure_unplugged",
     lambda k: (k.state("tesla:car1.battery_level", 40, f"{D} 05:00"),
                k.state("tesla:car1.plugged_in", False, f"{D} 05:00")), f"{D} 06:30",
     lambda k: (k.state("tesla:car1.battery_level", 40, "2026-12-19 05:00"),
                k.state("tesla:car1.plugged_in", False, "2026-12-19 05:00")), "2026-12-19 06:30"),
    ("car_open_unlocked",
     lambda k: (k.state("tesla:car1.doors_open", True, f"{D} 12:00"),
                k.state("tesla:car1.locked", False, f"{D} 12:00")), f"{D} 12:16",
     lambda k: (k.state("tesla:car1.doors_open", True, f"{D} 12:00"),
                k.state("tesla:car1.locked", True, f"{D} 12:00")), f"{D} 12:16"),
    ("connector_quiet",
     lambda k: k.stale.append({"id": "tesla", "stale_for_s": 3900}), f"{D} 12:00",
     None, ""),
    ("disk_low",
     lambda k: k.state("host:disk:/", 6, f"{D} 11:00"), f"{D} 12:00",
     lambda k: k.state("host:disk:/", 40, f"{D} 11:00"), f"{D} 12:00"),
    ("memory_low",
     lambda k: k.state("host:memory", 5, f"{D} 11:00"), f"{D} 11:20",
     lambda k: k.state("host:memory", 5, f"{D} 11:10"), f"{D} 11:20"),
]


class RuleTests(unittest.TestCase):
    def setUp(self):
        self.tz = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/Budapest"
        time.tzset()

    def tearDown(self):
        if self.tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.tz
        time.tzset()

    def test_every_shipped_rule_has_a_case(self):
        shipped = {r["id"] for r in rules.parse(json.loads(rules.SHIPPED.read_text()))}
        self.assertEqual(shipped, {c[0] for c in CASES})

    def test_each_rule_fires_and_holds_back(self):
        for rule, fire, when, hold, hold_when in CASES:
            with self.subTest(rule=rule):
                kit = Kit()
                fire(kit)
                self.assertIn(rule, kit.fired(when))
                if hold is not None:
                    other = Kit()
                    hold(other)
                    self.assertNotIn(rule, other.fired(hold_when))

    def test_rising_edge_fires_once_then_rearms(self):
        kit = Kit()
        kit.state("ha:binary_sensor.garage_door", "on", f"{D} 10:00")
        self.assertIn("garage_open_long", kit.fired(f"{D} 10:21"))
        self.assertNotIn("garage_open_long", kit.fired(f"{D} 10:22"), "still true: not again")

    def test_urgent_is_now_screen_is_quiet_and_buttons_are_the_request(self):
        kit = Kit()
        kit.state("ha:binary_sensor.main_gate_contact", "on", f"{D} 23:40")
        kit.state("ha:binary_sensor.garage_door", "on", f"{D} 23:00")
        kit.run(f"{D} 23:42")
        by_title = {card["title"]: (level, kinds, card) for card, level, kinds in kit.sent}
        night = next(v for t, v in by_title.items() if "garage" not in t.lower())
        self.assertEqual(night[0], "now")
        garage = next(v for t, v in by_title.items() if "garage" in t.lower())
        self.assertIn("quiet", garage[1])
        self.assertIn("In Home Assistant: Close it (cover.close_cover on cover.garage)", garage[2]["request"])

    def test_until_clear_takes_the_card_off_when_the_state_ends(self):
        kit = Kit()
        kit.state("ha:binary_sensor.bedroom_window_contact", "on", f"{D} 07:00")
        weather(kit, 3)
        cleared = []
        rules.step(kit.home, at(f"{D} 07:11"), send=lambda c, l, k: "note1", clear=cleared.append)
        kit.state("ha:binary_sensor.bedroom_window_contact", "unavailable", f"{D} 07:20")
        rules.step(kit.home, at(f"{D} 07:21"), send=lambda c, l, k: "", clear=cleared.append)
        self.assertEqual(cleared, [], "a sensor gone unavailable is not a shut window")
        kit.state("ha:binary_sensor.bedroom_window_contact", "off", f"{D} 07:30")
        rules.step(kit.home, at(f"{D} 07:31"), send=lambda c, l, k: "", clear=cleared.append)
        self.assertEqual(cleared, ["note1"])

    def test_boot_artifact_and_stuck_sensor_are_not_news(self):
        kit = Kit()
        kit.state("ha:binary_sensor.garage_door", "on", f"{D} 10:00", boot_artifact=True)
        self.assertNotIn("garage_open_long", kit.fired(f"{D} 10:21"))
        kit = Kit()
        kit.state("ha:binary_sensor.garage_door", "on", "2026-12-12 10:00")
        self.assertNotIn("garage_open_long", kit.fired(f"{D} 10:21"), "held for days: stuck")

    def test_owner_rules_replace_shipped_and_a_bad_file_keeps_the_old(self):
        kit = Kit()
        (kit.home / "redde-push").mkdir(exist_ok=True)
        own = [{"id": "mine", "when": {"fact": "host:memory", "below": 50}, "then": {"subject": "m", "title": "Low"}}]
        (kit.home / "redde-push" / "rules.json").write_text(json.dumps(own))
        kit.state("host:memory", 10, f"{D} 11:00")
        self.assertEqual(kit.fired(f"{D} 11:01"), {"mine"})
        (kit.home / "redde-push" / "rules.json").write_text("[{\"id\": \"bad\"}]")
        result = rules.step(kit.home, at(f"{D} 11:02"))
        self.assertIn("refused", result["error"])
        self.assertEqual(result["rules"], 1, "the good rules stay")

    def test_bad_rules_are_refused(self):
        for bad in ([{"id": "x", "when": {"fact": "a"}, "then": {"subject": "s", "title": "t"}}],
                    [{"id": "x", "when": {"nope": 1}, "then": {"subject": "s", "title": "t"}}],
                    [{"id": "x", "when": {"fact": "a", "is": 1}, "then": {"subject": "{bogus}", "title": "t"}}]):
            with self.assertRaises(rules.RuleError):
                rules.parse(bad)

    def test_near_and_left_use_has_zones(self):
        kit = Kit()
        with sensed.changing(kit.home) as kept:
            kept["zones"] = {"Work": {"lat": 47.5, "lon": 19.04, "radius_m": 100}}
            sensed.note(kept.setdefault("facts", {}), "location:owner", "tesla", at(f"{D} 12:59"),
                        {"lat": 47.5001, "lon": 19.04, "accuracy_m": 10, "at": at(f"{D} 12:59")})
        w = rules.World(at(f"{D} 13:00"), sensed.load(kit.home)["facts"], sensed.load(kit.home)["zones"])
        self.assertTrue(rules.evaluate({"near": {"place": "work"}}, w))
        self.assertFalse(rules.evaluate({"left": {"place": "Work"}}, w))

    def test_home_assistant_states_become_facts_and_zones(self):
        home = Path(tempfile.mkdtemp())
        stamp = "2026-12-14T08:00:00+00:00"
        states = [{"entity_id": "binary_sensor.garage_door", "state": "on", "last_changed": stamp,
                   "attributes": {"device_class": "garage_door"}},
                  {"entity_id": "person.z", "state": "not_home", "attributes": {}},
                  {"entity_id": "zone.home", "state": "0", "attributes": {"latitude": 47.4, "longitude": 18.9, "radius": 80,
                                                                          "friendly_name": "Home"}},
                  {"entity_id": "sensor.random", "state": "1", "attributes": {}}]
        sensed.look(home, now=at(f"{D} 10:00"), fetch=lambda: states)
        kept = sensed.load(home)
        self.assertEqual(kept["facts"]["ha:binary_sensor.garage_door"]["value"], "on")
        self.assertIs(kept["facts"]["ha:house.occupied"]["value"], False)
        self.assertNotIn("ha:sensor.random", kept["facts"])
        self.assertEqual(kept["zones"]["Home"]["radius_m"], 80)
        self.assertIn("host:disk:/", kept["facts"])

    def test_the_loop_sends_through_the_gate(self):
        relay = Relay()
        self.addCleanup(relay.close)
        kit = Kit()
        store = core.Store(kit.home)
        key = paired(store, relay.url, "dev-z")
        kit.state("host:disk:/", 6, "2026-12-14 11:00")
        with sensed.changing(kit.home) as kept:
            kept["read_at"] = at(f"{D} 12:00")   # (just read: the real disk isn't looked at)
        rules.look(kit.home, store, now=at(f"{D} 12:00"))
        made = read(key, "dev-z", relay.pushes[-1]["payload"])
        self.assertEqual(made["z"], "drawer", "disk_low is a screen rule: quiet")
        self.assertEqual(trace.read(kit.home)[-1]["code"], "screen")


if __name__ == "__main__":
    unittest.main()
