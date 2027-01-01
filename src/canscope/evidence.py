"""Offline analysis of a recorded log, with the evidence behind every statement.

`LogAnalysis` reads a candump log (it never writes to it and never touches hardware) and answers questions about it:
overview, OBD-II data and codes, message timing, decoded signals, raw frames. `findings()` applies a few conservative
checks; each finding names its rule and points to evidence items holding the exact log lines. `write_pack()` stores all
that in one zip that somebody else can check against the original log.

Times are seconds from the first frame; `line` is the line number in the log file. The VIN is masked and positions are
left out unless `private=True`.
"""

from __future__ import annotations

import bisect
import csv
import hashlib
import html
import io
import itertools
import json
import statistics
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .dbc import Database, MessageSignal, load_dbc
from .frame import CanFrame
from .logfile import format_frame, parse_line
from .obd import PIDS, ObdSession, describe_dtc, is_response_id
from .stats import BusStatistics

FORMAT = "canscope-evidence/1"
MAX_FRAMES = 3_000_000
EXCERPT = 12              # frames kept per evidence item
PLOT_POINTS = 400
COOLANT_HIGH_C = 108
CHARGING_LOW_V, CHARGING_HIGH_V = 13.2, 15.0
RUNNING_RPM = 500
TRIM_WARNING, TRIM_FAULT = 10, 25
SUSTAINED_S = 5           # shorter excursions are normal (cranking, gear changes)
VIN_MASK = "[VIN hidden]"


@dataclass
class Row:
    line: int
    t: float
    frame: CanFrame


@dataclass
class Evidence:
    id: str
    title: str
    t_start: float
    t_end: float
    lines: list[int]                       # every line it rests on (up to 1000)
    excerpt: list[str]                     # the first of them, as in the log
    unit: str = ""
    series: list[tuple[float, float]] = field(default_factory=list)


@dataclass
class LogFinding:
    id: str
    severity: str                          # "fault", "warning", "info"
    text: str
    rule: str
    evidence: list[str]


class _Offline:
    """What ObdSession needs from a measurement, without a bus: nothing is ever sent."""

    online = False

    def subscribe(self, callback) -> None: ...

    def send_frame(self, frame: CanFrame) -> bool:
        return False


class _ObdReader(ObdSession):
    """Runs the OBD-II decoder over a log and remembers which lines each answer came from."""

    def __init__(self) -> None:
        super().__init__(_Offline())
        self.series: dict[int, list[tuple[float, float, int]]] = {}         # pid -> (t, value, line)
        self.codes: dict[tuple[str, str], list[tuple[float, int]]] = {}     # (kind, code) -> (t, line)
        self.mil: list[tuple[float, int, bool]] = []
        self.cleared: list[tuple[float, int]] = []
        self.rejected: list[tuple[float, int, str]] = []
        self.vin_lines: set[int] = set()
        self._open_lines: dict[tuple[int, bool], list[int]] = {}
        self._row: Row | None = None
        self._lines: list[int] = []

    def read(self, row: Row) -> None:
        frame = row.frame
        if frame.is_error or frame.is_remote or not frame.data or not is_response_id(frame):
            return
        key, kind = (frame.arbitration_id, frame.is_extended), frame.data[0] >> 4
        if kind == 1:
            self._open_lines[key] = [row.line]
            if frame.data[2:4] == b"\x49\x02" or frame.data[2:5] == b"\x62\xf1\x90":  # OBD-II or UDS
                self.vin_lines.add(row.line)
        elif kind == 2:
            lines = self._open_lines.setdefault(key, [])
            if lines and lines[0] in self.vin_lines:  # masked even when the transfer is incomplete
                self.vin_lines.add(row.line)
            lines.append(row.line)
        self._row = row
        self._lines = self._open_lines.get(key, []) if kind == 2 else [row.line]
        self._on_frames([frame])

    def _handle(self, p: bytes) -> None:
        super()._handle(p)
        t, line, s = self._row.t, self._lines[0] if self._lines else self._row.line, self.state
        if p[0] == 0x41 and len(p) >= 2:
            pid = p[1]
            if pid == 0x01 and len(p) > 2:
                self.mil.append((t, line, bool(s.mil_on)))
            elif pid in PIDS and len(p) - 2 >= PIDS[pid].size:
                self.series.setdefault(pid, []).append((t, s.values[pid], line))
        elif p[0] in (0x43, 0x47, 0x4A):
            kind = {0x43: "stored", 0x47: "pending", 0x4A: "permanent"}[p[0]]
            for code in s.dtcs.get(kind, []):
                self.codes.setdefault((kind, code), []).extend((t, n) for n in self._lines)
            s.dtcs.pop(kind, None)  # so that the next answer only lists what it contains
        elif p[0] == 0x44:
            self.cleared.append((t, line))
        elif p[0] == 0x7F:
            self.rejected.append((t, line, s.last_negative))
        elif p[0] == 0x49 and len(p) >= 2 and p[1] == 0x02:
            self.vin_lines.update(self._lines)


def sha256_file(path: str | Path) -> str:
    with open(path, "rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest() if hasattr(hashlib, "file_digest") \
            else hashlib.sha256(fh.read()).hexdigest()


def thin(series: list[tuple[float, float]], points: int) -> list[tuple[float, float]]:
    """Fewer points for a plot or a summary, keeping the minimum and maximum of every stretch."""
    if len(series) <= points:
        return series
    size = -(-len(series) // max(points // 2, 1))
    out = []
    for i in range(0, len(series), size):
        part = series[i:i + size]
        out.extend(sorted({min(part, key=lambda p: p[1]), max(part, key=lambda p: p[1])}))
    return out


class LogAnalysis:
    def __init__(self, path: str | Path, dbc: list[str | Path] | None = None, bitrate: int = 500_000,
                 private: bool = False) -> None:
        self.path, self.private, self.bitrate = Path(path), private, bitrate
        self.sha256 = sha256_file(self.path)
        self.rows: list[Row] = []
        self.unreadable: list[int] = []
        self.backwards = 0
        self._read()
        self.db_paths = [Path(p) for p in dbc or []]
        self.db = Database()
        for p in self.db_paths:
            self.db = self.db.merge(load_dbc(p))
        self.stats = BusStatistics(bitrate=bitrate)
        self.by_id: dict[tuple[int, bool], list[Row]] = {}
        self.errors: list[Row] = []
        self.obd = _ObdReader()
        for row in self.rows:
            self.stats.add(row.frame)
            if row.frame.is_error:
                self.errors.append(row)
                continue
            self.by_id.setdefault((row.frame.arbitration_id, row.frame.is_extended), []).append(row)
            self.obd.read(row)
        self._lines = [r.line for r in self.rows]

    def _read(self) -> None:
        start = previous = None
        with open(self.path, encoding="ascii", errors="replace") as fh:
            for number, text in enumerate(fh, 1):
                if not text.strip():
                    continue
                try:
                    frame = parse_line(text)
                except ValueError:
                    frame = None
                if frame is None:
                    self.unreadable.append(number)
                    continue
                if len(self.rows) >= MAX_FRAMES:
                    raise ValueError(f"{self.path.name}: more than {MAX_FRAMES:,} frames; split the log first")
                start = frame.timestamp if start is None else start
                self.backwards += previous is not None and frame.timestamp < previous
                previous = frame.timestamp
                self.rows.append(Row(number, frame.timestamp - start, frame))
        if not self.rows:
            raise ValueError(f"{self.path.name}: no CAN frames found (expected a candump -l log)")
        self.start = start

    # -- questions -----------------------------------------------------------------------------
    @property
    def duration(self) -> float:
        return max(r.t for r in self.rows)

    @property
    def vin(self) -> str:
        vin = self.obd.state.vin
        return vin if self.private or not vin else f"{vin[:3]}{'*' * max(len(vin) - 3, 0)}"

    def text(self, row: Row) -> str:
        """The frame as in the log, with the VIN masked."""
        text = format_frame(row.frame)
        if not self.private and row.line in self.obd.vin_lines:
            text = f"{text.split('#')[0]}#{VIN_MASK}"
        return text

    def overview(self) -> dict:
        s = self.stats
        return {
            "log": self.path.name, "sha256": self.sha256,
            "start_utc": datetime.fromtimestamp(self.start, timezone.utc).isoformat(timespec="milliseconds"),
            "duration_s": round(self.duration, 3), "frames": len(self.rows), "distinct_ids": len(self.by_id),
            "channels": sorted({r.frame.channel for r in self.rows}), "error_frames": len(self.errors),
            "can_fd_frames": s.fd_frames, "unreadable_lines": len(self.unreadable),
            "peak_bus_load_percent": round(s.peak_load * 100, 1), "assumed_bitrate": self.bitrate,
            "databases": [p.name for p in self.db_paths],
            "ids_named_by_database": sum(self.db.get(*key) is not None for key in self.by_id),
            "obd_responses": bool(self.obd.state.ecus), "limitations": self.limitations(),
        }

    def limitations(self) -> list[str]:
        out = []
        if not self.obd.state.ecus:
            out.append("No OBD-II answers in this log: trouble codes and standard engine data are unknown, not absent.")
        elif not self.obd.codes and not any(True for _ in self.obd.mil):
            out.append("Trouble codes were not read during this recording: unknown, not absent.")
        if not self.db.messages:
            out.append("No signal database used: only OBD-II data has a known meaning.")
        else:
            out.append("Signal names and scaling come from the chosen database. Check one known value (e.g. vehicle "
                       "speed) before trusting the others.")
        out.append(f"Bus load assumes {self.bitrate // 1000} kbit/s; the log does not store the bit rate.")
        out.append("Times come from the computer or adapter: small jitter says nothing about the ECUs, and frames the "
                   "adapter lost leave no trace in the log.")
        if any(not r.frame.data and not r.frame.is_remote for r in self.by_id.get((0, False), [])):
            out.append("Frames with ID 000 and no data may be error frames: canscope saved them that way until v0.4.")
        if self.obd.vin_lines and not self.private:
            out.append("The VIN is hidden in the diagnostic answers. Some cars also broadcast it in other messages, "
                       "which are not masked.")
        if self.unreadable:
            out.append(f"{len(self.unreadable)} line(s) could not be read (first: line {self.unreadable[0]}).")
        if self.backwards:
            out.append(f"Time goes backwards {self.backwards} time(s): joined logs or a clock change.")
        return out

    def capture_gaps(self) -> list[tuple[Row, Row]]:
        """Silence on the whole bus: ignition off, unplugged, or the recorder stalled."""
        steps = [b.t - a.t for a, b in zip(self.rows, self.rows[1:], strict=False)]
        limit = max(0.5, 20 * statistics.median(steps)) if steps else 0.5
        return [(a, b) for a, b in zip(self.rows, self.rows[1:], strict=False) if b.t - a.t > limit]

    def timing(self) -> list[dict]:
        """Per ID: count, period and, for cyclic messages, the interruptions (without those of the whole bus)."""
        silent = [(a.t, b.t) for a, b in self.capture_gaps()]
        out = []
        for key, rows in sorted(self.by_id.items()):
            msg = self.db.get(*key)
            entry = {"id": rows[0].frame.id_text, "name": msg.name if msg else "", "count": len(rows),
                     "first_s": round(rows[0].t, 3), "last_s": round(rows[-1].t, 3), "period_ms": None,
                     "max_gap_ms": None, "cyclic": False, "interruptions": [], "stopped": False}
            steps = [b.t - a.t for a, b in zip(rows, rows[1:], strict=False)]
            if steps:
                period = statistics.median(steps)
                entry["period_ms"], entry["max_gap_ms"] = round(period * 1000, 2), round(max(steps) * 1000, 2)
                near = sum(0.5 * period <= s <= 1.5 * period for s in steps)
                if len(steps) >= 20 and period > 0 and near >= 0.8 * len(steps):
                    entry["cyclic"] = True
                    limit = max(5 * period, 0.2)
                    entry["interruptions"] = [
                        {"from_s": round(a.t, 3), "to_s": round(b.t, 3), "lines": [a.line, b.line]}
                        for a, b in zip(rows, rows[1:], strict=False)
                        if b.t - a.t > limit and not any(x < b.t and y > a.t for x, y in silent)]
                    entry["stopped"] = self.duration - rows[-1].t > max(10 * period, 1.0)
            out.append(entry)
        return out

    def obd_summary(self) -> dict:
        o = self.obd
        return {
            "vin": self.vin, "ecus": [f"{e:X}" for e in sorted(o.state.ecus)],
            "check_engine_light": o.mil[-1][2] if o.mil else None,
            "codes": [{"code": code, "kind": kind, "meaning": describe_dtc(code), "first_s": round(seen[0][0], 3),
                       "line": seen[0][1]} for (kind, code), seen in sorted(o.codes.items())],
            "codes_cleared": [{"t_s": round(t, 3), "line": line} for t, line in o.cleared],
            "rejected_requests": [{"t_s": round(t, 3), "line": line, "text": text}
                                  for t, line, text in o.rejected[:20]],
            "values": [{"name": f"OBD.{PIDS[pid].name}", "unit": PIDS[pid].unit,
                        **_summary([(t, v) for t, v, _ in s])} for pid, s in sorted(o.series.items())],
        }

    def signals(self) -> list[dict]:
        """Every database signal seen in the log with its range of values."""
        out = []
        for key, rows in sorted(self.by_id.items()):
            msg = self.db.get(*key)
            for sig in msg.signals if msg else []:
                item = MessageSignal(msg, sig)
                series = [(r.t, v) for r in rows if (v := item.decode(r.frame)) is not None]
                if series:
                    entry = {"name": item.name, "id": msg.id_text, "unit": sig.unit, **_summary(series)}
                    entry["outside_database_range"] = sig.maximum > sig.minimum and any(
                        not sig.minimum <= v <= sig.maximum for _, v in series)
                    out.append(entry)
        return out

    def series(self, name: str) -> tuple[list[tuple[float, float, int]], str]:
        """(t, value, line) of 'OBD.<name>' or '<Message>.<Signal>', and its unit."""
        for pid, s in self.obd.series.items():
            if name == f"OBD.{PIDS[pid].name}":
                return s, PIDS[pid].unit
        for msg in self.db.messages:
            for sig in msg.signals:
                item = MessageSignal(msg, sig)
                if item.name == name:
                    rows = self.by_id.get((msg.frame_id, msg.is_extended), [])
                    return [(r.t, v, r.line) for r in rows if (v := item.decode(r.frame)) is not None], sig.unit
        raise KeyError(name)

    def observed(self) -> dict[tuple[int, bool], int]:
        """IDs and payload lengths for matching databases (without the diagnostic IDs)."""
        return {k: len(rows[-1].frame.data) for k, rows in self.by_id.items()
                if not rows[-1].frame.is_remote and (k[1] or not 0x7DF <= k[0] <= 0x7EF)
                and not (k[1] and k[0] & 0x1FFE0000 == 0x18DA0000)}

    # -- findings --------------------------------------------------------------------------------
    def findings(self) -> tuple[list[LogFinding], list[Evidence]]:
        found: list[LogFinding] = []
        items: list[Evidence] = []
        o = self.obd

        def add(severity: str, text: str, rule: str, title: str, lines: list[int], unit: str = "",
                series: list[tuple[float, float]] | None = None) -> None:
            rows = [self._at(n) for n in lines[:1000]]
            ev = Evidence(f"E{len(items) + 1}", title, round(min(r.t for r in rows), 3),
                          round(max(r.t for r in rows), 3), [r.line for r in rows],
                          [self.text(r) for r in rows[:EXCERPT]], unit, thin(series or [], PLOT_POINTS))
            items.append(ev)
            found.append(LogFinding(f"F{len(found) + 1}", severity, text, rule, [ev.id]))

        def plain(pid: int) -> list[tuple[float, float]]:
            return [(t, v) for t, v, _ in o.series.get(pid, [])]

        if o.mil and any(on for _, _, on in o.mil):
            lines = [line for _, line, on in o.mil if on]
            add("fault", "The car reported its check-engine light as ON.", "OBD-II service 01, PID 01, bit 7",
                "Monitor status answers", lines)
        for (kind, code), seen in sorted(o.codes.items()):
            add("fault" if kind == "stored" else "warning", f"{kind.capitalize()} code {code}: {describe_dtc(code)}.",
                "Reported by an ECU (OBD-II service 03, 07 or 0A)", f"Answer with {code}",
                sorted({line for _, line in seen}))
        if o.cleared:
            add("info", "Trouble codes were cleared during the recording: earlier codes may be missing afterwards.",
                "OBD-II service 04 answered", "Clear confirmation", [line for _, line in o.cleared])
        hot = [(t, v, line) for t, v, line in o.series.get(0x05, []) if v > COOLANT_HIGH_C]
        if hot:
            add("fault", f"Coolant reached {max(v for _, v, _ in hot):.0f} °C.", f"Coolant above {COOLANT_HIGH_C} °C",
                "Coolant temperature", [n for _, _, n in hot], "°C", plain(0x05))
        rpm = o.series.get(0x0C, [])
        volts = [p for p in o.series.get(0x42, []) if (_last(rpm, p[0]) or 0) > RUNNING_RPM]
        for low, run in ((True, _longest_run(volts, lambda v: v < CHARGING_LOW_V)),
                         (False, _longest_run(volts, lambda v: v > CHARGING_HIGH_V))):
            if run:
                text = (f"Voltage with the engine running stayed {'low' if low else 'too high'}, around "
                        f"{statistics.median(v for _, v, _ in run):.1f} V, from {run[0][0]:.1f} to {run[-1][0]:.1f} s.")
                add("warning" if low else "fault", text + (" Some cars with smart charging do this on purpose."
                                                           if low else ""),
                    f"{'Below' if low else 'Above'} {CHARGING_LOW_V if low else CHARGING_HIGH_V} V for at least "
                    f"{SUSTAINED_S} s above {RUNNING_RPM} rpm", "Control module voltage", [n for _, _, n in run], "V",
                    plain(0x42))
        for bank, short, long in (("1", 0x06, 0x07), ("2", 0x08, 0x09)):
            total = [(t, v + lt, line) for t, v, line in o.series.get(short, [])
                     if (lt := _last(o.series.get(long, []), t)) is not None and (_last(rpm, t) or 0) > RUNNING_RPM]
            for lean, run in ((True, _longest_run(total, lambda v: v > TRIM_WARNING)),
                              (False, _longest_run(total, lambda v: v < -TRIM_WARNING))):
                if run:
                    middle = statistics.median(v for _, v, _ in run)
                    add("fault" if abs(middle) > TRIM_FAULT else "warning",
                        f"Fuel trim of bank {bank} stayed around {middle:+.0f} % from {run[0][0]:.1f} to "
                        f"{run[-1][0]:.1f} s: the engine was correcting a {'lean' if lean else 'rich'} mixture.",
                        f"Short + long term beyond {TRIM_WARNING} % for at least {SUSTAINED_S} s, engine running "
                        f"(fault: beyond {TRIM_FAULT} %)", f"Short + long term fuel trim, bank {bank}",
                        [n for _, _, n in run], "%", [(t, v) for t, v, _ in total])
        if self.errors:
            add("warning", f"{len(self.errors)} CAN error frame(s): wiring, termination, bit rate or a faulty node.",
                "Error frames in the log", "Error frames", [r.line for r in self.errors])
        for m in self.timing():
            label = f"{m['id']} {m['name']}".strip()
            if m["interruptions"]:
                lines = [n for gap in m["interruptions"] for n in gap["lines"]]
                longest = max(g["to_s"] - g["from_s"] for g in m["interruptions"])
                add("warning", f"Message {label} was interrupted {len(m['interruptions'])} time(s), longest "
                    f"{longest:.2f} s, while the rest of the bus kept talking.",
                    f"Cyclic message (every {m['period_ms']:.0f} ms) missing for over 5 periods and 0.2 s",
                    f"Frames around the interruptions of {label}", sorted(set(lines)))
            if m["stopped"]:
                key = next(k for k, rows in self.by_id.items() if rows[0].frame.id_text == m["id"])
                add("warning", f"Message {label} stopped at {m['last_s']:.1f} s and never came back.",
                    "Cyclic message absent until the end of the log", f"Last frames of {label}",
                    [r.line for r in self.by_id[key][-3:]])
        gaps = self.capture_gaps()
        if gaps:
            add("info", f"The whole bus was silent {len(gaps)} time(s), longest "
                f"{max(b.t - a.t for a, b in gaps):.1f} s: ignition off, unplugged or the recorder stalled.",
                "No frame of any ID for over 0.5 s", "Frames around the silence",
                [n for a, b in gaps for n in (a.line, b.line)])
        order = {"fault": 0, "warning": 1, "info": 2}
        found.sort(key=lambda f: order[f.severity])
        for n, f in enumerate(found, 1):
            f.id = f"F{n}"
        return found, items

    def _at(self, line: int) -> Row:
        return self.rows[bisect.bisect_left(self._lines, line)]

    def frames(self, ident: str | None = None, start: float = 0.0, end: float | None = None,
               limit: int = 100) -> tuple[list[Row], int]:
        """Rows of one ID (or all) between two times, and how many there are in total."""
        rows = self.rows
        if ident:
            wanted = ident.upper().removeprefix("0X")
            key = (int(wanted, 16), len(wanted) > 3)
            rows = self.by_id.get(key, [])
        rows = [r for r in rows if r.t >= start and (end is None or r.t <= end)]
        return rows[:limit], len(rows)

    def trip(self) -> dict:
        """Metrics from the GPS / IMU file recorded next to the log, without positions."""
        from .sensors import SensorHub
        from .trip import analyze_trip

        side = self.path.with_name(self.path.stem + ".sensors.jsonl")
        if not side.is_file() or not side.stat().st_size:
            return {}
        hub = SensorHub()
        hub.load(side)
        report = analyze_trip(list(hub.gps), list(hub.imu), [r.frame for r in self.rows])
        return {"metrics": report.metrics, "findings": [asdict(f) for f in report.findings],
                "events": [{"t_s": round(e.t - self.start, 2), "kind": e.kind, "g": round(e.value, 2),
                            **({"lat": e.lat, "lon": e.lon} if self.private else {})} for e in report.events]}


def _last(series: list[tuple[float, float, int]], t: float) -> float | None:
    """The newest value at time t."""
    i = bisect.bisect_right(series, t, key=lambda p: p[0])
    return series[i - 1][1] if i else None


def _longest_run(series: list[tuple[float, float, int]], test) -> list[tuple[float, float, int]]:
    """The longest unbroken stretch where `test(value)` holds, if it lasts SUSTAINED_S and has 3 samples."""
    runs = [list(group) for bad, group in itertools.groupby(series, key=lambda p: test(p[1])) if bad]
    best = max(runs, key=lambda r: r[-1][0] - r[0][0], default=[])
    return best if len(best) >= 3 and best[-1][0] - best[0][0] >= SUSTAINED_S else []


def _summary(series: list[tuple[float, float]]) -> dict:
    values = [v for _, v in series]
    low, high = min(series, key=lambda p: p[1]), max(series, key=lambda p: p[1])
    return {"samples": len(values), "first": _n(values[0]), "last": _n(values[-1]), "min": _n(low[1]),
            "min_at_s": round(low[0], 3), "max": _n(high[1]), "max_at_s": round(high[0], 3),
            "mean": _n(statistics.fmean(values))}


def _n(value: float) -> float:
    return float(f"{value:.6g}")


# -- pack --------------------------------------------------------------------------------------------
README = """canscope evidence pack

report.html     open this: what was found, and the frames behind it
evidence.json   the same for programs
messages.csv    every CAN ID with its timing
signals.csv     every decoded value with its range
frames/         log lines behind each finding (E1.log is evidence E1), in candump format
manifest.json   checksums of these files and of the original log

Check it with:  canscope verify PACK.zip --log ORIGINAL.log
The checksums show that nothing changed since the pack was made. They do not prove who made it.
The findings are hints for a diagnosis, not a verdict on the car.
"""


def write_pack(log: LogAnalysis, target: str | Path) -> Path:
    """Writes the zip. The same log, database and options always give the same bytes."""
    target = Path(target)
    if target.exists():
        raise FileExistsError(f"{target} already exists")
    findings, items = log.findings()
    overview, obd, trip = log.overview(), log.obd_summary(), log.trip()
    timing, signals = log.timing(), log.signals()
    document = {"format": FORMAT, "canscope": __version__, "overview": overview, "obd": obd, "trip": trip,
                "findings": [asdict(f) for f in findings], "evidence": [asdict(e) for e in items]}
    files = {"README.txt": README.encode(), "evidence.json": _json(document),
             "report.html": _report(log, overview, obd, trip, findings, items).encode(),
             "messages.csv": _csv([{**m, "interruptions": len(m["interruptions"])} for m in timing]),
             "signals.csv": _csv([{"id": "", **v} for v in obd["values"]] + signals)}
    for e in items:
        files[f"frames/{e.id}.log"] = "".join(log.text(log._at(n)) + "\n" for n in e.lines).encode()
    if log.private:
        files["original/" + log.path.name] = log.path.read_bytes()
    manifest = {"format": FORMAT, "canscope": __version__, "private_data_included": log.private,
                "log": {"name": log.path.name, "sha256": log.sha256, "bytes": log.path.stat().st_size},
                "databases": [{"name": p.name, "sha256": sha256_file(p)} for p in log.db_paths],
                "assumed_bitrate": log.bitrate,
                "files": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())}}
    files["manifest.json"] = _json(manifest)
    with zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED) as z:
        for name, data in sorted(files.items()):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type, info.create_system = zipfile.ZIP_DEFLATED, 3
            z.writestr(info, data)
    return target


def verify_pack(pack: str | Path, log: str | Path | None = None) -> list[str]:
    """Problems found; an empty list means that the pack (and the log, if given) match the manifest."""
    problems = []
    try:
        with zipfile.ZipFile(pack) as z:
            manifest = json.loads(z.read("manifest.json"))
            listed, names = manifest["files"], z.namelist()
            for name, digest in listed.items():
                if name not in names:
                    problems.append(f"missing: {name}")
                elif hashlib.sha256(z.read(name)).hexdigest() != digest:
                    problems.append(f"changed: {name}")
            problems += [f"not in the manifest: {n}" for n in names if n not in listed and n != "manifest.json"]
            problems += [f"duplicated: {n}" for n in sorted({n for n in names if names.count(n) > 1})]
    except (zipfile.BadZipFile, KeyError, ValueError, TypeError, AttributeError) as exc:
        return [f"not a readable evidence pack: {exc}"]
    if log is not None and sha256_file(log) != manifest["log"]["sha256"]:
        problems.append(f"{Path(log).name} is not the log this pack was made from")
    return problems


def _json(value) -> bytes:
    return (json.dumps(value, indent=1, ensure_ascii=False) + "\n").encode()


def _csv(rows: list[dict]) -> bytes:
    if not rows:
        return b""
    out = io.StringIO()
    names = list(dict.fromkeys(k for r in rows for k in r))
    writer = csv.DictWriter(out, names, lineterminator="\n")
    writer.writeheader()
    for row in rows:  # a database is outside text: keep spreadsheets from running it as a formula
        writer.writerow({k: "'" + v if isinstance(v, str) and v[:1] in "=+-@" and v else v for k, v in row.items()})
    return out.getvalue().encode()


CSS = """body{font:16px/1.5 system-ui,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem;color:#1b1f24}
h1{margin-bottom:0}.sub{color:#57606a;margin-top:.2rem}table{border-collapse:collapse;margin:.5rem 0 1rem}
td,th{border:1px solid #d0d7de;padding:.25rem .6rem;text-align:left}pre{background:#f6f8fa;padding:.6rem;overflow:auto}
section{border-left:5px solid #8c959f;padding:.2rem 1rem;margin:1rem 0}section.fault{border-color:#b42318}
section.warning{border-color:#a15c00}.tag{font-weight:600;text-transform:uppercase;font-size:.8rem}
svg{width:100%;height:auto;background:#fff;border:1px solid #d0d7de}h3{margin:.2rem 0}"""


def _plot(e: Evidence) -> str:
    if len(e.series) < 2:
        return ""
    xs, ys = [p[0] for p in e.series], [p[1] for p in e.series]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    w, h = (x1 - x0) or 1, (y1 - y0) or 1
    points = " ".join(f"{60 + (x - x0) / w * 720:.1f},{170 - (y - y0) / h * 150:.1f}" for x, y in e.series)
    unit = html.escape(e.unit)
    return (f'<svg viewBox="0 0 800 200" role="img" aria-label="{html.escape(e.title)}">'
            f'<polyline points="{points}" fill="none" stroke="#1f6feb" stroke-width="2"/>'
            f'<g font-size="13" fill="#1b1f24"><text x="4" y="25">{y1:.4g} {unit}</text>'
            f'<text x="4" y="172">{y0:.4g} {unit}</text><text x="60" y="193">{x0:.1f} s</text>'
            f'<text x="780" y="193" text-anchor="end">{x1:.1f} s</text></g></svg>')


def _report(log: LogAnalysis, overview: dict, obd: dict, trip: dict, findings: list[LogFinding],
            items: list[Evidence]) -> str:
    esc = html.escape
    by_id = {e.id: e for e in items}

    def table(rows: list[tuple]) -> str:
        return "<table>" + "".join("<tr>" + "".join(f"<td>{esc(str(c))}</td>" for c in r) + "</tr>"
                                   for r in rows) + "</table>"

    name = esc(log.path.name)
    parts = [f"<!DOCTYPE html><html lang=en><meta charset=utf-8><title>{name}</title><style>{CSS}</style>",
             f"<h1>Evidence: {name}</h1><p class=sub>canscope {__version__}. Hints for a diagnosis, not a verdict."
             " Times are seconds from the first frame.</p>"]
    count = {s: sum(f.severity == s for f in findings) for s in ("fault", "warning", "info")}
    parts.append(f"<h2>Findings</h2><p>{count['fault']} fault(s), {count['warning']} warning(s), {count['info']} "
                 "note(s).</p>")
    if not findings:
        parts.append("<p>None of the checks triggered. That is not proof that the car is fine: see "
                     "What this log cannot tell.</p>")
    for f in findings:
        parts.append(f"<section class={f.severity}><span class=tag>{f.id} {f.severity}</span><h3>{esc(f.text)}</h3>"
                     f"<p>Rule: {esc(f.rule)}</p>")
        for e in (by_id[i] for i in f.evidence):
            more = f" (first {len(e.excerpt)} of {len(e.lines)})" if len(e.lines) > len(e.excerpt) else ""
            frames = "\n".join(f"line {n:>7}  {t}" for n, t in zip(e.lines, e.excerpt, strict=False))
            parts.append(f"<p><b>{e.id}</b> {esc(e.title)}, {e.t_start:.2f} to {e.t_end:.2f} s{more}</p>{_plot(e)}"
                         f"<pre>{esc(frames)}</pre>")
        parts.append("</section>")
    parts.append("<h2>What this log cannot tell</h2><ul>" + "".join(f"<li>{esc(x)}</li>" for x in
                                                                  overview["limitations"]) + "</ul>")
    parts.append("<h2>Recording</h2>" + table([(k.replace("_", " "), ", ".join(v) if isinstance(v, list) else v)
                                              for k, v in overview.items() if k != "limitations"]))
    if obd["ecus"]:
        parts.append("<h2>OBD-II</h2>" + table([("VIN", obd["vin"] or "not read"), ("ECUs", ", ".join(obd["ecus"]))]))
        parts.append(table([("Value", "Unit", "Samples", "Min", "Max", "Last")] + [
            (v["name"], v["unit"], v["samples"], v["min"], v["max"], v["last"]) for v in obd["values"]]))
    if trip:
        parts.append("<h2>Trip</h2>" + table(list(trip["metrics"].items())))
    return "\n".join(parts) + "</html>\n"
