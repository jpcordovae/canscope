"""Vehicle-external sensors for drive recording: GPS and IMU from a phone or a GPS receiver.

Sources:
  * PhoneReceiver: an HTTP endpoint for the Android/iOS app "Sensor Logger" (Data Streaming -> HTTP push).
    Point the app at  http://<this computer's IP>:<port>/data  with Location, Accelerometer and Gyroscope on.
  * NmeaSource: NMEA 0183 sentences (RMC, GGA) from tcp://host:port, udp://:port or a serial port
    (USB GPS receivers, or Android apps that share GPS as NMEA over the network).

Samples carry host time (time.time()) so they line up with CAN frames; the phone's own clock is used only to
keep the spacing between samples, after an offset estimated on the first message.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import serial


@dataclass
class GpsFix:
    t: float
    lat: float
    lon: float
    alt: float | None = None
    speed: float | None = None      # m/s
    bearing: float | None = None    # degrees
    accuracy: float | None = None   # m (horizontal)
    sats: int | None = None
    source: str = ""


@dataclass
class ImuSample:
    t: float
    kind: str                       # "accel" (without gravity), "total" (with gravity), "gyro"
    x: float
    y: float
    z: float


class SensorHub:
    """Thread-safe store of recent sensor samples, with optional recording to JSON lines."""

    def __init__(self, keep: int = 200_000) -> None:
        self.gps: deque[GpsFix] = deque(maxlen=keep)
        self.imu: deque[ImuSample] = deque(maxlen=keep)
        self.messages = 0
        self.errors: deque[str] = deque(maxlen=50)
        self._lock = threading.Lock()
        self._record = None
        self.record_path: Path | None = None
        self._listeners: list[Callable[[object], None]] = []

    def subscribe(self, callback: Callable[[object], None]) -> None:
        self._listeners.append(callback)

    def add(self, sample: GpsFix | ImuSample) -> None:
        with self._lock:
            (self.gps if isinstance(sample, GpsFix) else self.imu).append(sample)
            if self._record is not None:
                kind = "gps" if isinstance(sample, GpsFix) else "imu"
                self._record.write(json.dumps({"type": kind, **asdict(sample)}) + "\n")
        for callback in self._listeners:
            callback(sample)

    def start_recording(self, path: str | Path) -> None:
        self.stop_recording()
        with self._lock:
            self._record = open(path, "w", encoding="utf-8")
            self.record_path = Path(path)

    def stop_recording(self) -> None:
        with self._lock:
            if self._record is not None:
                self._record.close()
                self._record = None

    def clear(self) -> None:
        with self._lock:
            self.gps.clear()
            self.imu.clear()

    def load(self, path: str | Path) -> int:
        """Loads a recorded .sensors.jsonl file (offline analysis)."""
        count = 0
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    item = json.loads(line)
                    kind = item.pop("type")
                    sample = GpsFix(**item) if kind == "gps" else ImuSample(**item)
                except (ValueError, TypeError, KeyError):
                    continue
                (self.gps if kind == "gps" else self.imu).append(sample)
                count += 1
        return count

    def last_fix(self) -> GpsFix | None:
        return self.gps[-1] if self.gps else None

    def imu_rate(self, window: float = 2.0) -> float:
        if not self.imu:
            return 0.0
        now = self.imu[-1].t
        n = sum(1 for s in reversed(self.imu) if s.kind == "accel" and now - s.t <= window)
        return n / window


# -- phone: Sensor Logger HTTP push -------------------------------------------------------------------
def parse_sensor_logger(message: dict, clock: dict) -> list[GpsFix | ImuSample]:
    """Converts one Sensor Logger push message. `clock` keeps the phone->host time offset between calls."""
    out: list[GpsFix | ImuSample] = []
    for entry in message.get("payload", []):
        name = str(entry.get("name", "")).lower()
        values = entry.get("values") or {}
        phone_t = float(entry.get("time", 0)) / 1e9 if entry.get("time") else None
        if phone_t is not None and "offset" not in clock:
            clock["offset"] = time.time() - phone_t
        t = phone_t + clock["offset"] if phone_t is not None else time.time()
        try:
            if name == "location":
                out.append(GpsFix(t, float(values["latitude"]), float(values["longitude"]), _f(values, "altitude"),
                                  _f(values, "speed"), _f(values, "bearing"), _f(values, "horizontalAccuracy"),
                                  source="phone"))
            elif name in ("accelerometer", "totalacceleration", "gyroscope"):
                kind = {"accelerometer": "accel", "totalacceleration": "total", "gyroscope": "gyro"}[name]
                out.append(ImuSample(t, kind, float(values["x"]), float(values["y"]), float(values["z"])))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _f(values: dict, key: str) -> float | None:
    value = values.get(key)
    try:
        return None if value is None or float(value) < -1e6 else float(value)
    except (TypeError, ValueError):
        return None


class PhoneReceiver:
    def __init__(self, hub: SensorHub, port: int = 8000, host: str = "0.0.0.0") -> None:
        self.hub = hub
        self.port = port
        self.host = host
        self._server: ThreadingHTTPServer | None = None
        self._clock: dict = {}

    def start(self) -> None:
        hub, clock = self.hub, self._clock

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 - http.server API
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    message = json.loads(self.rfile.read(length) or b"{}")
                    for sample in parse_sensor_logger(message, clock):
                        hub.add(sample)
                    hub.messages += 1
                    self.send_response(200)
                except ValueError as exc:
                    hub.errors.append(f"bad message: {exc}")
                    self.send_response(400)
                self.end_headers()

            def do_GET(self):  # noqa: N802 - quick check from the phone's browser
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"canscope sensor receiver is running")

            def log_message(self, *args):
                pass

        self._server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.port = self._server.server_address[1]  # resolves port 0
        threading.Thread(target=self._server.serve_forever, name="canscope-phone", daemon=True).start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    @property
    def running(self) -> bool:
        return self._server is not None


def local_addresses() -> list[str]:
    """IPv4 addresses of this computer that a phone on the same network can reach."""
    found: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # TEST-NET address: no packet is sent, only picks the outgoing interface
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for addr in socket.gethostbyname_ex(socket.gethostname())[2]:
            if not addr.startswith("127.") and addr not in found:
                found.append(addr)
    except OSError:
        pass
    return found


# -- NMEA ---------------------------------------------------------------------------------------------
def _nmea_ok(sentence: str) -> bool:
    if "*" not in sentence:
        return True
    body, _, checksum = sentence.lstrip("$").partition("*")
    calc = 0
    for ch in body:
        calc ^= ord(ch)
    try:
        return calc == int(checksum[:2], 16)
    except ValueError:
        return False


def _coord(value: str, hemisphere: str) -> float | None:
    if not value:
        return None
    dot = value.index(".") if "." in value else len(value)
    degrees = float(value[:dot - 2])
    minutes = float(value[dot - 2:])
    result = degrees + minutes / 60
    return -result if hemisphere in ("S", "W") else result


def parse_nmea(line: str, state: dict) -> GpsFix | None:
    """RMC gives position, speed and course; GGA adds altitude and satellites (kept in `state`)."""
    line = line.strip()
    if not line.startswith("$") or not _nmea_ok(line):
        return None
    fields = line.split("*")[0].split(",")
    kind = fields[0][3:]
    try:
        if kind == "GGA" and len(fields) > 9:
            state["sats"] = int(fields[7]) if fields[7] else None
            state["alt"] = float(fields[9]) if fields[9] else None
            state["hdop"] = float(fields[8]) if fields[8] else None
        elif kind == "RMC" and len(fields) > 8 and fields[2] == "A":
            lat, lon = _coord(fields[3], fields[4]), _coord(fields[5], fields[6])
            if lat is None or lon is None:
                return None
            speed = float(fields[7]) * 0.514444 if fields[7] else None
            bearing = float(fields[8]) if fields[8] else None
            hdop = state.get("hdop")
            return GpsFix(time.time(), lat, lon, state.get("alt"), speed, bearing,
                          hdop * 5.0 if hdop else None, state.get("sats"), source="nmea")
    except (ValueError, IndexError):
        return None
    return None


class NmeaSource:
    """Reads NMEA from 'tcp://host:port', 'udp://:port' or a serial port name (e.g. COM8, /dev/ttyACM0)."""

    def __init__(self, hub: SensorHub, url: str, baudrate: int = 9600) -> None:
        self.hub = hub
        self.url = url
        self.baudrate = baudrate
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="canscope-nmea", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _lines(self):
        if self.url.startswith("tcp://"):
            host, _, port = self.url[6:].rpartition(":")
            with socket.create_connection((host, int(port)), timeout=5) as sock:
                sock.settimeout(0.5)
                buf = b""
                while not self._stop.is_set():
                    try:
                        chunk = sock.recv(4096)
                    except TimeoutError:
                        continue
                    if not chunk:
                        return
                    buf += chunk
                    *lines, buf = buf.split(b"\n")
                    yield from lines
        elif self.url.startswith("udp://"):
            _, _, port = self.url[6:].rpartition(":")
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.bind(("0.0.0.0", int(port)))
                sock.settimeout(0.5)
                while not self._stop.is_set():
                    try:
                        data = sock.recv(65535)
                    except TimeoutError:
                        continue
                    yield from data.split(b"\n")
        else:
            with serial.serial_for_url(self.url, baudrate=self.baudrate, timeout=0.5) as port:
                while not self._stop.is_set():
                    line = port.readline()
                    if line:
                        yield line

    def _run(self) -> None:
        state: dict = {}
        try:
            for raw in self._lines():
                fix = parse_nmea(raw.decode("ascii", errors="ignore"), state)
                if fix is not None:
                    self.hub.add(fix)
        except (OSError, serial.SerialException, ValueError) as exc:
            self.hub.errors.append(f"NMEA {self.url}: {exc}")
