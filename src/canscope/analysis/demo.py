"""A simulated network on the virtual bus, so the analyzer can be tried without hardware.

The traffic is invented, except for two frames that follow public SAE J1939 layouts (EEC1 engine speed and
CCVS wheel-based vehicle speed), so J1939 users see familiar IDs. A simulated engine ECU answers OBD-II requests
(live data, trouble codes, VIN over multi-frame ISO-TP) so the diagnostics can be tried without a car.
The signals are described in canscope/data/demo.dbc.
"""

from __future__ import annotations

import math
import random
import threading
import time

from ..drivers.virtual import VirtualDriver
from ..frame import CanFrame


class DemoNetwork:
    def __init__(self, channel: str = "demo") -> None:
        self.channel = channel
        self._node = VirtualDriver(channel)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._node.open()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="canscope-demo", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        self._node.close()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        t0 = time.monotonic()
        schedule = {name: 0.0 for name in ("engine", "wheels", "status", "eec1", "ccvs", "error")}
        periods = {"engine": 0.010, "wheels": 0.020, "status": 0.100, "eec1": 0.020, "ccvs": 0.100, "error": 7.0}
        counter = 0
        while not self._stop.is_set():
            now = time.monotonic()
            t = now - t0
            rpm = 1800 + 1200 * math.sin(t / 4)
            speed = max(0.0, 60 + 40 * math.sin(t / 9))
            self._sim = {"t": t, "rpm": rpm, "speed": speed}
            while (request := self._node.recv(timeout=0)) is not None:
                for frame in self._obd_reply(request):
                    self._node.send(frame)
            for name, due in schedule.items():
                if now < due:
                    continue
                schedule[name] = now + periods[name] * (1 + random.uniform(-0.03, 0.03))
                for frame in self._frames(name, t, rpm, speed, counter):
                    self._node.send(frame)
                counter = (counter + 1) & 0x0F
            time.sleep(0.002)

    # -- simulated engine ECU answering OBD-II (11-bit, responds from 0x7E8) ---------------------------
    _VIN = b"1CSCOPE0DEMO12345"  # invented, 17 characters
    _SUPPORTED = {0x00: {0x01, 0x04, 0x05, 0x06, 0x07, 0x0C, 0x0D, 0x0F, 0x10, 0x11, 0x1F, 0x20},
                  0x20: {0x2F, 0x33, 0x40}, 0x40: {0x42, 0x46}}

    def _obd_reply(self, req: CanFrame) -> list[CanFrame]:
        if req.is_extended or req.arbitration_id not in (0x7DF, 0x7E0) or len(req.data) < 2:
            return []
        d = req.data
        if d[0] == 0x30 and req.arbitration_id == 0x7E0:  # flow control: send the rest of the VIN
            return self._vin_consecutive()
        length, service = d[0] & 0x0F, d[1]
        pid = d[2] if length >= 2 and len(d) > 2 else None
        if service == 0x01 and pid is not None:
            data = self._pid_value(pid)
            return [] if data is None else [self._sf(bytes([0x41, pid]) + data)]
        if service == 0x03:
            codes = [] if getattr(self, "_cleared", False) else [(0x01, 0x71), (0x03, 0x00)]  # P0171, P0300
            return [self._sf(bytes([0x43, len(codes)]) + bytes(b for c in codes for b in c))]
        if service == 0x07:
            return [self._sf(bytes([0x47, 1, 0x04, 0x20]))]  # P0420 pending
        if service == 0x0A:
            return [self._sf(bytes([0x4A, 0]))]
        if service == 0x04:
            self._cleared = True
            return [self._sf(bytes([0x44]))]
        if service == 0x09 and pid == 0x02:
            payload = bytes([0x49, 0x02, 0x01]) + self._VIN
            self._vin_rest = payload[6:]
            return [CanFrame(0x7E8, bytes([0x10, len(payload)]) + payload[:6])]
        return [self._sf(bytes([0x7F, service, 0x11]))]  # service not supported

    def _vin_consecutive(self) -> list[CanFrame]:
        rest, frames, sn = getattr(self, "_vin_rest", b""), [], 1
        while rest:
            chunk, rest = rest[:7], rest[7:]
            frames.append(CanFrame(0x7E8, (bytes([0x20 | sn]) + chunk).ljust(8, b"\x00")))
            sn = (sn + 1) & 0x0F
        self._vin_rest = b""
        return frames

    @staticmethod
    def _sf(payload: bytes) -> CanFrame:
        return CanFrame(0x7E8, (bytes([len(payload)]) + payload).ljust(8, b"\x00"))

    def _pid_value(self, pid: int) -> bytes | None:
        sim = getattr(self, "_sim", {"t": 0.0, "rpm": 800.0, "speed": 0.0})
        t, rpm, speed = sim["t"], sim["rpm"], sim["speed"]
        if pid in self._SUPPORTED:
            bits = sum(1 << (31 - (p - pid - 1)) for p in self._SUPPORTED[pid])
            return bits.to_bytes(4, "big")
        cleared = getattr(self, "_cleared", False)
        values = {
            0x01: bytes([0x00 if cleared else 0x82, 0x07, 0xE5, 0x00]),  # MIL on, 2 codes
            0x04: bytes([int(40 + 30 * math.sin(t / 2))]),
            0x05: bytes([int(80 + 10 * math.sin(t / 60)) + 40]),
            0x06: bytes([128 + int(8 + 3 * math.sin(t))]),               # STFT about +6 %
            0x07: bytes([128 + 12]),                                     # LTFT +9 %
            0x0C: int(rpm * 4).to_bytes(2, "big"),
            0x0D: bytes([int(speed)]),
            0x0F: bytes([30 + 40]),
            0x10: int(rpm / 1000 * 4.5 * 100).to_bytes(2, "big"),
            0x11: bytes([int((50 + 45 * math.sin(t / 2)) * 255 / 100)]),
            0x1F: int(t).to_bytes(2, "big"),
            0x2F: bytes([int(62 * 255 / 100)]),
            0x33: bytes([101]),
            0x42: int(14000 + 150 * math.sin(t / 3)).to_bytes(2, "big"),
            0x46: bytes([22 + 40]),
        }
        return values.get(pid)

    @staticmethod
    def _frames(name: str, t: float, rpm: float, speed: float, counter: int) -> list[CanFrame]:
        if name == "engine":
            throttle = int(50 + 45 * math.sin(t / 2))
            coolant = int(80 + 10 * math.sin(t / 60)) + 40
            return [CanFrame(0x0C0, int(rpm).to_bytes(2, "big") + bytes([throttle, coolant, 0, 0, 0, 0]))]
        if name == "wheels":
            base = int(speed * 100)
            data = b"".join((base + random.randint(-15, 15)).to_bytes(2, "big") for _ in range(4))
            return [CanFrame(0x1A0, data)]
        if name == "status":
            flags = (1 if int(t) % 4 < 2 else 0) | (0b10 if speed > 80 else 0)
            payload = bytes([flags, counter, 0x00])
            return [CanFrame(0x2F0, payload + bytes([sum(payload) & 0xFF]))]
        if name == "eec1":  # J1939 EEC1, PGN 61444: engine speed in bytes 4-5, 0.125 rpm/bit, little endian
            raw = int(rpm / 0.125).to_bytes(2, "little")
            return [CanFrame(0x0CF00400, bytes([0xF0, 0x7D, 0x7D]) + raw + bytes([0x00, 0xF0, 0x7D]),
                             is_extended=True)]
        if name == "ccvs":  # J1939 CCVS, PGN 65265: wheel speed in bytes 2-3, 1/256 km/h per bit
            raw = int(speed * 256).to_bytes(2, "little")
            return [CanFrame(0x18FEF100, bytes([0xF3]) + raw + bytes([0x00, 0x00, 0x00, 0x00, 0x00]),
                             is_extended=True)]
        if name == "error":
            return [CanFrame(0, is_error=True)]
        return []
