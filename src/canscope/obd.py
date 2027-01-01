"""OBD-II diagnostics over CAN (ISO 15765-4): live data (service 01), trouble codes (03 / 07 / 0A),
clearing codes (04) and vehicle information (09, VIN).

OBD-II is mandatory on petrol cars from 1996 (US), 2001 (EU) and diesel from 2004 (EU), and runs on CAN for US
cars from 2008, so this works on almost any modern car through the OBD port, whatever the manufacturer.
Formulas follow SAE J1979; descriptions are our own wording.

Addressing (11-bit): functional request 0x7DF, ECU responses 0x7E8-0x7EF, physical request = response - 8.
29-bit: request 0x18DB33F1, responses 0x18DAF1xx.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .frame import CanFrame, Direction

FUNCTIONAL_ID = 0x7DF
FUNCTIONAL_ID_29 = 0x18DB33F1
PAD = 0x00


def is_response_id(frame: CanFrame) -> bool:
    if frame.is_extended:
        return (frame.arbitration_id & 0x1FFFFF00) == 0x18DAF100
    return 0x7E8 <= frame.arbitration_id <= 0x7EF


def request_id_for(response: CanFrame) -> tuple[int, bool]:
    """Physical address of the ECU that sent `response` (for ISO-TP flow control)."""
    if response.is_extended:
        return 0x18DA00F1 | ((response.arbitration_id & 0xFF) << 8), True
    return response.arbitration_id - 8, False


# -- service 01 parameters --------------------------------------------------------------------------
@dataclass(frozen=True)
class Pid:
    pid: int
    name: str
    unit: str
    size: int
    formula: Callable[[bytes], float]
    minimum: float = 0.0
    maximum: float = 100.0


def _u16(d: bytes) -> int:
    return d[0] * 256 + d[1]


PIDS: dict[int, Pid] = {p.pid: p for p in [
    Pid(0x04, "Engine load", "%", 1, lambda d: d[0] * 100 / 255),
    Pid(0x05, "Coolant temperature", "°C", 1, lambda d: d[0] - 40, -40, 215),
    Pid(0x06, "Short-term fuel trim B1", "%", 1, lambda d: (d[0] - 128) * 100 / 128, -100, 99.2),
    Pid(0x07, "Long-term fuel trim B1", "%", 1, lambda d: (d[0] - 128) * 100 / 128, -100, 99.2),
    Pid(0x08, "Short-term fuel trim B2", "%", 1, lambda d: (d[0] - 128) * 100 / 128, -100, 99.2),
    Pid(0x09, "Long-term fuel trim B2", "%", 1, lambda d: (d[0] - 128) * 100 / 128, -100, 99.2),
    Pid(0x0A, "Fuel pressure", "kPa", 1, lambda d: d[0] * 3, 0, 765),
    Pid(0x0B, "Intake manifold pressure", "kPa", 1, lambda d: d[0], 0, 255),
    Pid(0x0C, "Engine speed", "rpm", 2, lambda d: _u16(d) / 4, 0, 8000),
    Pid(0x0D, "Vehicle speed", "km/h", 1, lambda d: d[0], 0, 255),
    Pid(0x0E, "Timing advance", "°", 1, lambda d: d[0] / 2 - 64, -64, 63.5),
    Pid(0x0F, "Intake air temperature", "°C", 1, lambda d: d[0] - 40, -40, 215),
    Pid(0x10, "Mass air flow", "g/s", 2, lambda d: _u16(d) / 100, 0, 655.35),
    Pid(0x11, "Throttle position", "%", 1, lambda d: d[0] * 100 / 255),
    Pid(0x1F, "Run time since start", "s", 2, lambda d: _u16(d), 0, 65535),
    Pid(0x21, "Distance with MIL on", "km", 2, lambda d: _u16(d), 0, 65535),
    Pid(0x2C, "Commanded EGR", "%", 1, lambda d: d[0] * 100 / 255),
    Pid(0x2F, "Fuel level", "%", 1, lambda d: d[0] * 100 / 255),
    Pid(0x31, "Distance since codes cleared", "km", 2, lambda d: _u16(d), 0, 65535),
    Pid(0x33, "Barometric pressure", "kPa", 1, lambda d: d[0], 0, 255),
    Pid(0x42, "Control module voltage", "V", 2, lambda d: _u16(d) / 1000, 0, 65.5),
    Pid(0x45, "Relative throttle position", "%", 1, lambda d: d[0] * 100 / 255),
    Pid(0x46, "Ambient air temperature", "°C", 1, lambda d: d[0] - 40, -40, 215),
    Pid(0x5C, "Engine oil temperature", "°C", 1, lambda d: d[0] - 40, -40, 210),
    Pid(0x5E, "Engine fuel rate", "L/h", 2, lambda d: _u16(d) / 20, 0, 3276.75),
]}
SUPPORT_PIDS = (0x00, 0x20, 0x40, 0x60, 0x80, 0xA0, 0xC0)
MONITOR_STATUS = 0x01


def supported_from_bitmap(base: int, data: bytes) -> set[int]:
    """Service 01 PID 0x00/0x20/...: 32-bit bitmap, MSB = PID base+1."""
    bits = int.from_bytes(data[:4], "big")
    return {base + i + 1 for i in range(32) if bits & (1 << (31 - i))}


def decode_dtc(a: int, b: int) -> str:
    letter = "PCBU"[a >> 6]
    return f"{letter}{(a >> 4) & 3}{a & 0xF:X}{b >> 4:X}{b & 0xF:X}"


_DTC_SYSTEMS = {"P": "Powertrain", "C": "Chassis", "B": "Body", "U": "Network"}
_P0_GROUPS = {
    "0": "fuel/air metering, auxiliary emission controls", "1": "fuel and air metering",
    "2": "fuel and air metering (injector circuit)", "3": "ignition system or misfire",
    "4": "auxiliary emission controls", "5": "vehicle speed, idle control, auxiliary inputs",
    "6": "computer and output circuits", "7": "transmission", "8": "transmission", "9": "transmission",
    "A": "hybrid propulsion",
}
_KNOWN_DTCS = {
    "P0101": "Mass air flow sensor range/performance", "P0113": "Intake air temperature sensor circuit high",
    "P0128": "Coolant below thermostat regulating temperature", "P0135": "O2 sensor heater circuit (bank 1 sensor 1)",
    "P0171": "System too lean (bank 1)", "P0172": "System too rich (bank 1)",
    "P0174": "System too lean (bank 2)", "P0175": "System too rich (bank 2)",
    "P0300": "Random/multiple cylinder misfire detected",
    "P0420": "Catalyst efficiency below threshold (bank 1)", "P0430": "Catalyst efficiency below threshold (bank 2)",
    "P0442": "Evaporative emission system small leak", "P0455": "Evaporative emission system large leak",
    "P0500": "Vehicle speed sensor", "P0562": "System voltage low", "P0563": "System voltage high",
}


def describe_dtc(code: str) -> str:
    if code in _KNOWN_DTCS:
        return _KNOWN_DTCS[code]
    if len(code) == 5 and code.startswith("P030") and code[4] in "123456789":
        return f"Cylinder {code[4]} misfire detected"
    system = _DTC_SYSTEMS.get(code[:1], "Unknown")
    if code[:2] == "P0" or code[:2] == "P2":
        group = _P0_GROUPS.get(code[2], "")
        return f"{system} (generic): {group}" if group else f"{system} (generic)"
    if code[1:2] in ("1", "3"):
        return f"{system}: manufacturer-specific code"
    return f"{system} (generic)"


# -- ISO-TP reassembly -------------------------------------------------------------------------------
@dataclass
class _Transfer:
    total: int
    data: bytearray
    next_sn: int = 1


class IsoTpReceiver:
    """Reassembles single and multi-frame ISO-TP messages, per sender ID. `send_fc` is called with the
    flow-control frame to transmit when a first frame arrives."""

    def __init__(self, send_fc: Callable[[CanFrame], None]) -> None:
        self.send_fc = send_fc
        self._open: dict[tuple[int, bool], _Transfer] = {}

    def feed(self, frame: CanFrame) -> bytes | None:
        if len(frame.data) < 1:
            return None
        key = (frame.arbitration_id, frame.is_extended)
        kind = frame.data[0] >> 4
        if kind == 0:  # single frame
            length = frame.data[0] & 0x0F
            return bytes(frame.data[1:1 + length]) if 0 < length <= len(frame.data) - 1 else None
        if kind == 1 and len(frame.data) >= 8:  # first frame
            total = ((frame.data[0] & 0x0F) << 8) | frame.data[1]
            self._open[key] = _Transfer(total, bytearray(frame.data[2:8]))
            ident, ext = request_id_for(frame)
            self.send_fc(CanFrame(ident, bytes([0x30, 0x00, 0x00, PAD, PAD, PAD, PAD, PAD]), is_extended=ext))
            return None
        if kind == 2 and key in self._open:  # consecutive frame
            transfer = self._open[key]
            if (frame.data[0] & 0x0F) != transfer.next_sn:
                del self._open[key]  # lost a frame: drop the transfer
                return None
            transfer.next_sn = (transfer.next_sn + 1) & 0x0F
            transfer.data.extend(frame.data[1:])
            if len(transfer.data) >= transfer.total:
                del self._open[key]
                return bytes(transfer.data[:transfer.total])
        return None


# -- session ----------------------------------------------------------------------------------------
@dataclass
class Finding:
    severity: str  # "info", "warning", "fault"
    text: str


@dataclass
class ObdState:
    values: dict[int, float] = field(default_factory=dict)       # pid -> latest physical value
    updated: dict[int, float] = field(default_factory=dict)      # pid -> host time of last update
    supported: set[int] = field(default_factory=set)
    dtcs: dict[str, list[str]] = field(default_factory=dict)     # "stored"/"pending"/"permanent" -> codes
    vin: str = ""
    mil_on: bool | None = None
    dtc_count: int | None = None
    ecus: set[int] = field(default_factory=set)
    last_negative: str = ""


class ObdSession:
    """Polls OBD-II data through a Measurement. Call ``tick()`` regularly; frames arrive via the
    measurement listener."""

    def __init__(self, measurement, extended: bool = False) -> None:
        self.m = measurement
        self.extended = extended
        self.state = ObdState()
        self.poll: list[int] = []
        self.interval_s = 0.05
        self.polling = False
        self._index = 0
        self._next = 0.0
        self._rx = IsoTpReceiver(self._send_flow_control)
        measurement.subscribe(self._on_frames)

    # -- requests ---------------------------------------------------------------------------------
    def request(self, service: int, *payload: int) -> bool:
        data = bytes([1 + len(payload), service, *payload])
        data = data + bytes([PAD]) * (8 - len(data))
        ident = FUNCTIONAL_ID_29 if self.extended else FUNCTIONAL_ID
        return self.m.send_frame(CanFrame(ident, data, is_extended=self.extended))

    def scan_supported(self) -> None:
        self.state.supported.clear()
        self.request(0x01, 0x00)

    def read_dtcs(self) -> None:
        self.state.dtcs.clear()
        self.request(0x01, MONITOR_STATUS)
        for service in (0x03, 0x07, 0x0A):
            self.request(service)

    def read_vin(self) -> None:
        self.request(0x09, 0x02)

    def clear_dtcs(self) -> None:
        """Service 04: clears stored codes and resets monitors on the ECUs. Only with the engine off."""
        self.request(0x04)

    def tick(self, now: float | None = None) -> None:
        if not self.polling or not self.poll or not self.m.online:
            return
        now = time.monotonic() if now is None else now
        if now < self._next:
            return
        self._next = now + self.interval_s
        pid = self.poll[self._index % len(self.poll)]
        self._index += 1
        self.request(0x01, pid)

    # -- responses --------------------------------------------------------------------------------
    def _send_flow_control(self, frame: CanFrame) -> None:
        self.m.send_frame(frame)

    def _on_frames(self, frames: list[CanFrame]) -> None:
        for frame in frames:
            if frame.direction is Direction.TX or frame.is_error or not is_response_id(frame):
                continue
            payload = self._rx.feed(frame)
            if payload:
                self.state.ecus.add(frame.arbitration_id)
                self._handle(payload)

    def _handle(self, p: bytes) -> None:
        s = self.state
        service = p[0]
        if service == 0x7F and len(p) >= 3:
            s.last_negative = f"service 0x{p[1]:02X} rejected (NRC 0x{p[2]:02X})"
        elif service == 0x41 and len(p) >= 2:
            pid, data = p[1], p[2:]
            if pid in SUPPORT_PIDS and len(data) >= 4:
                found = supported_from_bitmap(pid, data)
                s.supported |= found
                if pid + 0x20 in found and pid + 0x20 in SUPPORT_PIDS:
                    self.request(0x01, pid + 0x20)  # chain to the next bitmap
            elif pid == MONITOR_STATUS and data:
                s.mil_on = bool(data[0] & 0x80)
                s.dtc_count = data[0] & 0x7F
            elif pid in PIDS and len(data) >= PIDS[pid].size:
                s.values[pid] = PIDS[pid].formula(data)
                s.updated[pid] = time.monotonic()
        elif service in (0x43, 0x47, 0x4A):
            kind = {0x43: "stored", 0x47: "pending", 0x4A: "permanent"}[service]
            body = p[2:] if len(p) % 2 == 0 else p[1:]  # CAN responses carry a count byte after the service
            codes = [decode_dtc(body[i], body[i + 1]) for i in range(0, len(body) - 1, 2)
                     if body[i] or body[i + 1]]
            merged = s.dtcs.setdefault(kind, [])
            merged.extend(c for c in codes if c not in merged)
        elif service == 0x44:
            s.dtcs.clear()
            s.last_negative = ""
        elif service == 0x49 and len(p) >= 3 and p[1] == 0x02:
            s.vin = p[3:].decode("ascii", errors="replace").strip("\x00 ")


class PidSignal:
    """A service 01 PID as a plottable item: decodes single-frame responses seen on the bus."""

    def __init__(self, pid: Pid) -> None:
        self.pid = pid
        self.name = f"OBD.{pid.name}"
        self.unit = pid.unit

    def decode(self, frame: CanFrame) -> float | None:
        if not is_response_id(frame) or frame.direction is Direction.TX or len(frame.data) < 3:
            return None
        d = frame.data
        if d[0] >> 4 != 0 or d[1] != 0x41 or d[2] != self.pid.pid or len(d) < 3 + self.pid.size:
            return None
        return self.pid.formula(d[3:3 + self.pid.size])


def analyze(state: ObdState) -> list[Finding]:
    """Simple, conservative checks on live data and codes. Hints for diagnosis, not verdicts."""
    v = state.values
    out: list[Finding] = []
    if state.mil_on:
        out.append(Finding("fault", f"Check-engine light ON ({state.dtc_count or 0} stored code(s))"))
    for kind, codes in state.dtcs.items():
        for code in codes:
            out.append(Finding("fault" if kind == "stored" else "warning", f"{kind} {code}: {describe_dtc(code)}"))
    for bank, (st, lt) in {"1": (0x06, 0x07), "2": (0x08, 0x09)}.items():
        if st in v and lt in v:
            total = v[st] + v[lt]
            if abs(total) > 25:
                out.append(Finding("fault", f"Fuel trim bank {bank} {total:+.0f} %: running "
                                   f"{'lean (air leak, weak fuel delivery, MAF)' if total > 0 else 'rich'}"))
            elif abs(total) > 10:
                out.append(Finding("warning", f"Fuel trim bank {bank} {total:+.0f} %: mixture correction is high"))
    rpm = v.get(0x0C)
    if 0x42 in v:
        volts = v[0x42]
        if rpm and rpm > 500 and volts < 13.2:
            out.append(Finding("warning", f"Voltage {volts:.1f} V with engine running: charging system weak"))
        elif volts > 15.0:
            out.append(Finding("fault", f"Voltage {volts:.1f} V: overcharging"))
        elif (not rpm) and volts < 12.2:
            out.append(Finding("warning", f"Voltage {volts:.1f} V with engine off: battery low"))
    if 0x05 in v:
        if v[0x05] > 108:
            out.append(Finding("fault", f"Coolant {v[0x05]:.0f} °C: overheating"))
        elif v.get(0x1F, 0) > 900 and v[0x05] < 70:
            out.append(Finding("warning", f"Coolant only {v[0x05]:.0f} °C after 15 min: thermostat stuck open?"))
    if not out and v:
        out.append(Finding("info", "No problems found in the data read so far"))
    return out
