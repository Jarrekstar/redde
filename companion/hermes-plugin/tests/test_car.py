"""python3 scripts/fork-tests.py -p 'test_car.py'

The car (fork, redde-push/car.py, Mr. Frog's TeslaMate connector): MQTT packets read right,
TeslaMate topics become facts the rules read, drives give fixes and a trip's km, settings
come from the profiles' .env."""
import importlib
import struct
import tempfile
import threading
import unittest
from pathlib import Path

from test_calls import plugin  # noqa: F401  (loads the plugin package)

car = importlib.import_module("redde_push.car")
sensed = importlib.import_module("redde_push.home")
places = importlib.import_module("redde_push.places")


def packet(header: int, body: bytes) -> bytes:
    return bytes([header]) + car._remaining(len(body)) + body


def publish(topic: str, payload: str, retained=False) -> bytes:
    return packet(0x30 | (1 if retained else 0), car._str(topic) + payload.encode())


class FakeSock:
    """A broker in a list: recv hands out the chunks, then times out (or closes)."""

    def __init__(self, chunks, then_close=False):
        self.chunks, self.sent, self.then_close, self.closed = list(chunks), [], then_close, False

    def recv(self, _n):
        if self.chunks:
            return self.chunks.pop(0)
        if self.then_close:
            return b""
        raise TimeoutError

    def sendall(self, data):
        self.sent.append(data)

    def settimeout(self, _t):
        pass

    def close(self):
        self.closed = True


CONNACK = packet(0x20, b"\x00\x00")


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class MqttTests(unittest.TestCase):
    def test_connects_subscribes_and_reads_publishes_split_across_reads(self):
        data = publish("teslamate/cars/1/battery_level", "81", retained=True)
        sock = FakeSock([CONNACK, data[:3], data[3:]])
        client = car.MqttClient("x", sock=sock, user="u", password="p")
        self.assertEqual(sock.sent[0][0], 0x10)
        self.assertIn(b"MQTT", sock.sent[0])
        client.subscribe("teslamate/cars/1/+")
        self.assertEqual(sock.sent[-1][0], 0x82)
        self.assertEqual(client.read(), ("teslamate/cars/1/battery_level", b"81", True))
        self.assertIsNone(client.read())   # (a timeout)

    def test_refused_connection_raises(self):
        with self.assertRaises(car.MqttError):
            car.MqttClient("x", sock=FakeSock([packet(0x20, b"\x00\x05")]))

    def test_qos1_publish_is_acked(self):
        body = car._str("teslamate/cars/1/state") + b"\x00\x07" + b"online"
        sock = FakeSock([CONNACK, packet(0x32, body)])
        client = car.MqttClient("x", sock=sock)
        self.assertEqual(client.read(), ("teslamate/cars/1/state", b"online", False))
        self.assertEqual(sock.sent[-1], packet(0x40, b"\x00\x07"))

    def test_coerce(self):
        self.assertIs(car.coerce("true"), True)
        self.assertIsNone(car.coerce("nil"))
        self.assertEqual(car.coerce("81"), 81)
        self.assertEqual(car.coerce("4.5"), 4.5)
        self.assertEqual(car.coerce("Charging"), "Charging")


class CarTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.clock = Clock()
        self.car = car.Car(self.home, clock=self.clock)

    def say(self, leaf, value, retained=False, car_id="1"):
        self.car.message(f"teslamate/cars/{car_id}/{leaf}", str(value).encode(), retained)

    def facts(self):
        return sensed.load(self.home).get("facts") or {}

    def test_leaves_become_facts_the_rules_read(self):
        self.say("battery_level", 42, retained=True)
        self.say("plugged_in", "false", retained=True)
        self.say("nonsense_leaf", 1)
        self.car.flush(self.clock(), force=True)
        facts = self.facts()
        self.assertEqual(facts["tesla:car1.battery_level"]["value"], 42)
        self.assertIs(facts["tesla:car1.plugged_in"]["value"], False)
        self.assertNotIn("tesla:car1.nonsense_leaf", facts)
        self.assertTrue((sensed.load(self.home)["sources"]["tesla"]).get("ok_at"))

    def test_other_prefixes_and_shapes_are_ignored(self):
        self.car.message("zigbee/cars/1/battery_level", b"1", False)
        self.car.message("teslamate/cars/1/x/y", b"1", False)
        self.car.flush(self.clock(), force=True)
        self.assertEqual(self.facts(), {})

    def test_writes_are_batched(self):
        self.say("battery_level", 50)
        self.clock.t += 1
        self.say("battery_level", 49)
        self.assertEqual(self.facts()["tesla:car1.battery_level"]["value"], 50)   # (flushed once)
        self.clock.t += car.FLUSH_S
        self.say("battery_level", 48)
        self.assertEqual(self.facts()["tesla:car1.battery_level"]["value"], 48)

    def test_driving_gives_tesla_fixes_parked_does_not(self):
        self.say("latitude", 47.5, retained=True)
        self.say("longitude", 19.04, retained=True)
        self.assertNotIn("tesla", places.load(self.home).get("fixes") or {})
        self.say("state", "driving")
        self.say("speed", 54)
        fix = places.load(self.home)["fixes"]["tesla"]
        self.assertEqual((fix["lat"], fix["lon"], fix["acc"]), (47.5, 19.04, 15.0))
        self.assertAlmostEqual(fix["speed"], 15.0)

    def test_a_drive_ending_gives_its_km(self):
        self.say("odometer", 12000.0, retained=True)
        self.say("state", "online", retained=True)
        self.say("state", "driving")
        self.say("odometer", 12034.4)
        self.say("state", "online")
        self.assertEqual(self.facts()["tesla:car1.last_trip_km"]["value"], 34.4)

    def test_retained_state_on_connect_is_no_trip(self):
        self.say("odometer", 100.0, retained=True)
        self.say("state", "driving", retained=True)
        self.say("state", "asleep", retained=True)
        self.car.flush(self.clock(), force=True)
        self.assertNotIn("tesla:car1.last_trip_km", self.facts())


class SettingsAndRunTests(unittest.TestCase):
    def test_no_mqtt_host_no_car(self):
        home = Path(tempfile.mkdtemp())
        self.assertIsNone(car.settings(home))
        self.assertFalse(car.start(home))

    def test_settings_from_env(self):
        home = Path(tempfile.mkdtemp())
        (home / ".env").write_text("MQTT_HOST=broker.lan\nMQTT_PORT=8883\nMQTT_USER=me\nMQTT_TLS=true\n"
                                   "TESLAMATE_CARS=1,2\n")
        cfg = car.settings(home)
        self.assertEqual((cfg["host"], cfg["port"], cfg["user"], cfg["tls"], cfg["cars"]),
                         ("broker.lan", 8883, "me", True, ["1", "2"]))

    def test_run_once_reads_until_the_broker_closes(self):
        home = Path(tempfile.mkdtemp())
        sock = FakeSock([CONNACK, publish("teslamate/cars/1/battery_level", "77", True)], then_close=True)
        cfg = {"prefix": "teslamate", "cars": ["1"]}
        with self.assertRaises(car.MqttError):
            car.run_once(home, cfg, threading.Event(), connect=lambda: car.MqttClient("x", sock=sock))
        self.assertTrue(sock.closed)
        self.assertEqual(sensed.load(home)["facts"]["tesla:car1.battery_level"]["value"], 77)
        subscribe = [s for s in sock.sent if s[0] == 0x82][0]
        self.assertIn(b"teslamate/cars/1/+", subscribe)


if __name__ == "__main__":
    unittest.main()
