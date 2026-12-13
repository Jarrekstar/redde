"""The car (fork, from Mr. Frog's Tesla connector): TeslaMate's MQTT broker, read with a minimal
MQTT 3.1.1 subscriber (stdlib only, QoS 0, retained messages are the catch-up).

- Facts for the rules (`rules.py`, through `home.offer_facts`): `tesla:car<N>.<leaf>` (battery,
  plugged in, charging, limit, shift, temperatures, locks, doors…), `tesla:car<N>.last_trip_km`
  when a drive ends.
- Where they are while driving (`places.offer(home, "tesla", …)`, about 15 m).

One process reads it (a lock in the main home), in a thread of its own, reconnecting with a
growing wait. Set up by what the person's bots already have: MQTT_HOST (and MQTT_PORT, MQTT_USER,
MQTT_PASSWORD, MQTT_TLS, TESLAMATE_PREFIX, TESLAMATE_CARS) in any profile's .env.
"""
from __future__ import annotations

import logging
import os
import socket
import ssl
import struct
import threading
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("redde_push")

LEAVES = {
    "battery_level", "usable_battery_level", "plugged_in", "charging_state", "charge_limit_soc", "state",
    "shift_state", "ideal_battery_range_km", "est_battery_range_km", "rated_battery_range_km", "outside_temp",
    "inside_temp", "odometer", "locked", "doors_open", "windows_open", "trunk_open", "frunk_open", "is_climate_on",
    "geofence", "healthy", "sentry_mode", "charger_power", "time_to_full_charge", "is_user_present",
    "scheduled_charging_start_time", "update_available",
}
POSITION = {"latitude", "longitude", "speed", "heading"}
DRIVING_SHIFTS = {"D", "R", "N"}
FLUSH_S = 10.0
FIX_EVERY_S = 10.0
BACKOFF_S = (5, 30, 120, 600)


class MqttError(ConnectionError):
    pass


def _str(value: str) -> bytes:
    data = value.encode()
    return struct.pack(">H", len(data)) + data


def _remaining(n: int) -> bytes:
    out = b""
    while True:
        byte, n = n % 128, n // 128
        out += bytes([byte | (0x80 if n else 0)])
        if not n:
            return out


class MqttClient:
    def __init__(self, host: str, port: int = 1883, *, user: str = "", password: str = "", tls: bool = False,
                 keepalive: int = 60, client_id: str = "", timeout: float = 15.0, sock: Any = None) -> None:
        self.keepalive = keepalive
        self.buf = b""
        self.last_sent = time.monotonic()
        self.last_pong = time.monotonic()
        self._mid = 0
        if sock is not None:
            self.sock = sock
        else:
            raw = socket.create_connection((host, port), timeout=timeout)
            self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host) if tls else raw
        cid = client_id or f"redde-push-{os.getpid()}-{os.urandom(3).hex()}"
        flags = 0x02  # clean session
        payload = _str(cid)
        if user:
            flags |= 0x80
            payload += _str(user)
            if password:
                flags |= 0x40
                payload += _str(password)
        var = _str("MQTT") + bytes([4, flags]) + struct.pack(">H", keepalive)
        self._send(0x10, var + payload)
        ptype, body = self._read_packet(block=True) or (0, b"")
        if ptype != 0x20 or len(body) < 2:
            raise MqttError("no CONNACK")
        if body[1] != 0:
            raise MqttError(f"connection refused, code {body[1]}")

    def _send(self, header: int, body: bytes) -> None:
        self.sock.sendall(bytes([header]) + _remaining(len(body)) + body)
        self.last_sent = time.monotonic()

    def subscribe(self, *topics: str) -> None:
        self._mid = (self._mid % 65535) + 1
        body = struct.pack(">H", self._mid) + b"".join(_str(t) + b"\x00" for t in topics)
        self._send(0x82, body)

    def ping_if_due(self) -> None:
        if time.monotonic() - self.last_sent >= self.keepalive / 2:
            self._send(0xC0, b"")

    def _parse(self) -> tuple[int, bytes] | None:
        if len(self.buf) < 2:
            return None
        mult, length, pos = 1, 0, 1
        while True:
            if pos >= len(self.buf):
                return None
            byte = self.buf[pos]
            length += (byte & 0x7F) * mult
            mult *= 128
            pos += 1
            if not byte & 0x80:
                break
            if pos > 5:
                raise MqttError("bad remaining length")
        if len(self.buf) < pos + length:
            return None
        header, body = self.buf[0], self.buf[pos:pos + length]
        self.buf = self.buf[pos + length:]
        return header, body

    def _read_packet(self, *, block: bool = False) -> tuple[int, bytes] | None:
        while True:
            packet = self._parse()
            if packet is not None:
                return packet[0] & 0xF0, packet[1] if packet[0] & 0xF0 != 0x30 else bytes([packet[0]]) + packet[1]
            try:
                chunk = self.sock.recv(65536)
            except TimeoutError:
                if block:
                    raise MqttError("timed out") from None
                return None
            if not chunk:
                raise MqttError("connection closed")
            self.buf += chunk

    def read(self) -> tuple[str, bytes, bool] | None:
        """The next publish as (topic, payload, retained); None on a timeout or a control packet."""
        packet = self._read_packet()
        if packet is None:
            return None
        ptype, body = packet
        if ptype == 0xD0:  # PINGRESP
            self.last_pong = time.monotonic()
            return None
        if ptype != 0x30:
            return None
        header, body = body[0], body[1:]
        qos = (header >> 1) & 0x03
        n = struct.unpack(">H", body[:2])[0]
        topic = body[2:2 + n].decode(errors="replace")
        rest = body[2 + n:]
        if qos:
            mid, rest = rest[:2], rest[2:]
            self._send(0x40, mid)  # PUBACK (QoS 1; QoS 2 is never asked for)
        return topic, rest, bool(header & 0x01)

    def close(self) -> None:
        try:
            self._send(0xE0, b"")
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass



def coerce(raw: str):
    text = raw.strip()
    low = text.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("", "nil", "null"):
        return None
    try:
        number = float(text)
    except ValueError:
        return text
    return int(number) if number.is_integer() and "." not in text else number


class Car:
    """What TeslaMate says, turned into facts and fixes for the main home."""

    def __init__(self, home: Path, prefix: str = "teslamate", cars: list[str] | None = None, clock=time.time):
        self.home, self.prefix, self.cars, self.clock = Path(home), prefix, cars or ["1"], clock
        self.live: dict[str, dict] = {}
        self.trip: dict[str, dict] = {}
        self.pending: dict = {}
        self.flushed = 0.0
        self.fixed = 0.0

    def message(self, topic: str, payload: bytes, retained: bool) -> None:
        parts = topic.split("/")
        if len(parts) != 4 or parts[0] != self.prefix or parts[1] != "cars":
            return
        car, leaf = parts[2], parts[3]
        if leaf not in LEAVES and leaf not in POSITION:
            return
        value = coerce(payload.decode(errors="replace"))
        now = self.clock()
        live = self.live.setdefault(car, {})
        before = live.get(leaf)
        live[leaf] = value
        if leaf in LEAVES:
            self.pending[f"tesla:car{car}.{leaf}"] = value
        if leaf == "state" and not retained:
            self._trip(car, str(before or ""), str(value or ""), now)
        if leaf in ("latitude", "longitude", "speed") and self.driving(car) and now - self.fixed >= FIX_EVERY_S:
            lat, lon = live.get("latitude"), live.get("longitude")
            if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
                from . import places
                speed = live.get("speed")
                places.offer(self.home, "tesla", lat, lon, 15, now,
                             (float(speed) / 3.6) if isinstance(speed, (int, float)) else 0.0)
                self.fixed = now
        self.flush(now)

    def driving(self, car: str) -> bool:
        live = self.live.get(car, {})
        return live.get("state") == "driving" or str(live.get("shift_state") or "") in DRIVING_SHIFTS

    def _trip(self, car: str, before: str, after: str, now: float) -> None:
        live = self.live.get(car, {})
        if after == "driving" and before != "driving":
            self.trip[car] = {"start_at": now, "odometer": live.get("odometer"), "soc": live.get("battery_level")}
        elif before == "driving" and after != "driving" and car in self.trip:
            start = self.trip.pop(car)
            if isinstance(live.get("odometer"), (int, float)) and isinstance(start.get("odometer"), (int, float)):
                self.pending[f"tesla:car{car}.last_trip_km"] = round(float(live["odometer"]) - float(start["odometer"]), 1)
                self.flush(now, force=True)

    def flush(self, now: float, force: bool = False) -> None:
        if not self.pending or (not force and now - self.flushed < FLUSH_S):
            return
        from . import home as sensed
        sensed.offer_facts(self.home, "tesla", self.pending, now)
        self.pending, self.flushed = {}, now


def settings(root: Path) -> dict | None:
    from . import envs
    host = envs.key(root, ("MQTT_HOST", "TESLAMATE_MQTT_HOST"))
    if not host:
        return None
    return {"host": host, "port": int(envs.key(root, ("MQTT_PORT",)) or 1883),
            "user": envs.key(root, ("MQTT_USER", "MQTT_USERNAME")) or "",
            "password": envs.key(root, ("MQTT_PASSWORD", "MQTT_PASS")) or "",
            "tls": (envs.key(root, ("MQTT_TLS",)) or "").lower() in ("1", "true", "yes"),
            "prefix": envs.key(root, ("TESLAMATE_PREFIX",)) or "teslamate",
            "cars": [c.strip() for c in (envs.key(root, ("TESLAMATE_CARS",)) or "1").split(",") if c.strip()]}


def run_once(home: Path, cfg: dict, stop: threading.Event, connect=None) -> None:
    """One connection: subscribe, read until it drops or `stop` is set."""
    from . import home as sensed
    client = (connect or (lambda: MqttClient(cfg["host"], cfg["port"], user=cfg["user"], password=cfg["password"],
                                             tls=cfg["tls"], keepalive=60)))()
    car = Car(home, cfg["prefix"], cfg["cars"])
    seen = 0.0
    try:
        client.sock.settimeout(5.0)
        client.subscribe(*(f"{cfg['prefix']}/cars/{c}/+" for c in cfg["cars"]))
        while not stop.is_set():
            message = client.read()
            if message is not None:
                car.message(*message)
            elif time.monotonic() - client.last_pong > client.keepalive * 2:
                raise MqttError("broker stopped answering pings")
            else:
                car.flush(time.time(), force=True)
                if time.time() - seen >= 60:   # (the broker is there: once a minute is plenty)
                    with sensed.changing(home) as state:
                        sensed.source_ok(state, "tesla", time.time())
                    seen = time.time()
            client.ping_if_due()
    finally:
        car.flush(time.time(), force=True)
        client.close()


_thread: threading.Thread | None = None
_stop = threading.Event()


def start(home: Path) -> bool:
    """From the schedules' loop: reads the car in a thread of its own, if it's set up and no other
    process does. Whether one is running here."""
    global _thread
    if _thread is not None and _thread.is_alive():
        return True
    cfg = settings(home)
    if cfg is None:
        return False

    def loop() -> None:
        folder = Path(home) / "redde-push"
        folder.mkdir(parents=True, exist_ok=True)
        handle = open(os.open(folder / "car.lock", os.O_WRONLY | os.O_CREAT, 0o600), "w")
        try:
            try:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except ImportError:
                pass
            except OSError:
                return   # (another process reads it)
            tries = 0
            while not _stop.is_set():
                try:
                    run_once(home, cfg, _stop)
                    tries = 0
                except Exception as error:
                    from . import home as sensed
                    with sensed.changing(home) as state:
                        sensed.source_ok(state, "tesla", time.time(), f"{type(error).__name__}: {error}")
                    log.debug("redde-push: TeslaMate MQTT: %s", error)
                _stop.wait(BACKOFF_S[min(tries, len(BACKOFF_S) - 1)])
                tries += 1
        finally:
            handle.close()

    _thread = threading.Thread(target=loop, name="redde-push-car", daemon=True)
    _thread.start()
    return True
