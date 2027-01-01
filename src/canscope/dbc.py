"""A small, dependency-free reader for DBC signal databases.

Supports what analysis needs: messages (standard and extended IDs), signals with Intel (little-endian) and
Motorola (big-endian) layouts, signed values, factor/offset, min/max, units, simple multiplexing, value tables
(VAL_) and comments (CM_). Writing DBC files and environment variables are out of scope.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .frame import CanFrame

_MSG = re.compile(r"^BO_\s+(\d+)\s+(\w+)\s*:\s*(\d+)\s+(\S+)")
_SIG = re.compile(
    r"^SG_\s+(\w+)\s*(M|m\d*M?)?\s*:\s*(\d+)\|(\d+)@([01])([+-])\s*"
    r"\(\s*([^,]+?)\s*,\s*([^)]+?)\s*\)\s*\[\s*([^|]*?)\s*\|\s*([^\]]*?)\s*\]\s*\"([^\"]*)\"\s*(.*)$"
)
_VAL = re.compile(r"VAL_\s+(\d+)\s+(\w+)\s+((?:-?\d+\s+\"[^\"]*\"\s*)+);")
_VAL_ITEM = re.compile(r"(-?\d+)\s+\"([^\"]*)\"")
_CM_SG = re.compile(r"CM_\s+SG_\s+(\d+)\s+(\w+)\s+\"((?:[^\"\\]|\\.)*)\"\s*;", re.S)
_CM_BO = re.compile(r"CM_\s+BO_\s+(\d+)\s+\"((?:[^\"\\]|\\.)*)\"\s*;", re.S)

EXTENDED_FLAG = 0x80000000
INDEPENDENT_SIGNALS_ID = 0xC0000000  # pseudo message some tools use for unassigned signals


def _number(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return 0.0


@dataclass
class DbcSignal:
    name: str
    start: int
    length: int
    little_endian: bool
    signed: bool = False
    factor: float = 1.0
    offset: float = 0.0
    minimum: float = 0.0
    maximum: float = 0.0
    unit: str = ""
    receivers: list[str] = field(default_factory=list)
    multiplexer: bool = False          # this signal selects the multiplexed group
    multiplex_id: int | None = None    # only valid when the multiplexer equals this value
    choices: dict[int, str] = field(default_factory=dict)
    comment: str = ""

    def raw(self, data: bytes) -> int | None:
        """Raw integer from the payload, or None if the signal lies outside it."""
        if self.length <= 0:
            return None
        total = len(data) * 8
        mask = (1 << self.length) - 1
        if self.little_endian:
            if self.start + self.length > total:
                return None
            value = (int.from_bytes(data, "little") >> self.start) & mask
        else:
            # Motorola: `start` is the MSB in DBC "sawtooth" numbering (bit 7 of byte 0 is the first bit sent)
            msb = (self.start // 8) * 8 + (7 - self.start % 8)
            lsb = msb + self.length - 1
            if lsb >= total:
                return None
            value = (int.from_bytes(data, "big") >> (total - 1 - lsb)) & mask
        if self.signed and value & (1 << (self.length - 1)):
            value -= 1 << self.length
        return value

    def physical(self, raw: int) -> float:
        return raw * self.factor + self.offset

    def text(self, raw: int) -> str | None:
        return self.choices.get(raw)


@dataclass
class DbcMessage:
    frame_id: int
    name: str
    length: int
    sender: str = ""
    is_extended: bool = False
    signals: list[DbcSignal] = field(default_factory=list)
    comment: str = ""

    @property
    def id_text(self) -> str:
        return f"{self.frame_id:08X}" if self.is_extended else f"{self.frame_id:03X}"

    def multiplexer(self) -> DbcSignal | None:
        return next((s for s in self.signals if s.multiplexer), None)

    def decode(self, data: bytes) -> dict[str, float]:
        """Physical values of every signal present in `data` (respecting multiplexing)."""
        mux = self.multiplexer()
        mux_value = mux.raw(data) if mux else None
        out: dict[str, float] = {}
        for sig in self.signals:
            if sig.multiplex_id is not None and sig.multiplex_id != mux_value:
                continue
            raw = sig.raw(data)
            if raw is not None:
                out[sig.name] = sig.physical(raw)
        return out

    def describe(self, data: bytes) -> list[tuple[str, str]]:
        """(signal name, readable value with unit or value-table text) of every signal present in `data`."""
        out = []
        for name, value in self.decode(data).items():
            sig = next(s for s in self.signals if s.name == name)
            raw = sig.raw(data)
            label = sig.text(raw) if raw is not None else None
            out.append((name, f"{value:.6g}" + (f" ({label})" if label else f" {sig.unit}" if sig.unit else "")))
        return out

    def matches(self, frame: CanFrame) -> bool:
        return (frame.arbitration_id == self.frame_id and frame.is_extended == self.is_extended
                and not frame.is_error and not frame.is_remote)


@dataclass
class Database:
    messages: list[DbcMessage] = field(default_factory=list)
    source: str = ""

    def __post_init__(self) -> None:
        self._by_id = {(m.frame_id, m.is_extended): m for m in self.messages}

    def get(self, frame_id: int, is_extended: bool) -> DbcMessage | None:
        return self._by_id.get((frame_id, is_extended))

    def message_for(self, frame: CanFrame) -> DbcMessage | None:
        return None if frame.is_error else self._by_id.get((frame.arbitration_id, frame.is_extended))

    def signal_count(self) -> int:
        return sum(len(m.signals) for m in self.messages)

    def merge(self, other: Database) -> Database:
        merged = {(m.frame_id, m.is_extended): m for m in self.messages}
        merged.update({(m.frame_id, m.is_extended): m for m in other.messages})
        return Database(list(merged.values()), ", ".join(s for s in (self.source, other.source) if s))


def parse_dbc(text: str, source: str = "") -> Database:
    messages: list[DbcMessage] = []
    current: DbcMessage | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("BO_ "):
            current = None
            match = _MSG.match(line)
            if match:
                raw_id = int(match[1])
                if raw_id == INDEPENDENT_SIGNALS_ID:
                    continue
                extended = bool(raw_id & EXTENDED_FLAG)
                current = DbcMessage(raw_id & 0x1FFFFFFF, match[2], int(match[3]), match[4], extended)
                messages.append(current)
        elif line.startswith("SG_ ") and current is not None:
            match = _SIG.match(line)
            if not match:
                continue
            mux = match[2] or ""
            current.signals.append(DbcSignal(
                name=match[1], start=int(match[3]), length=int(match[4]), little_endian=match[5] == "1",
                signed=match[6] == "-", factor=_number(match[7]), offset=_number(match[8]),
                minimum=_number(match[9]), maximum=_number(match[10]), unit=match[11],
                receivers=[r for r in re.split(r"[,\s]+", match[12]) if r],
                multiplexer=mux.endswith("M"),
                multiplex_id=int(mux[1:].rstrip("M")) if mux.startswith("m") and mux[1:].rstrip("M") else None,
            ))
        elif line and not line.startswith("SG_"):
            current = None  # any other keyword ends the message block (blank lines do not)
    db = Database(messages, source)
    for match in _VAL.finditer(text):
        msg = _lookup(db, int(match[1]))
        sig = _signal(msg, match[2])
        if sig is not None:
            sig.choices = {int(v): t for v, t in _VAL_ITEM.findall(match[3])}
    for match in _CM_SG.finditer(text):
        sig = _signal(_lookup(db, int(match[1])), match[2])
        if sig is not None:
            sig.comment = match[3].replace('\\"', '"').strip()
    for match in _CM_BO.finditer(text):
        msg = _lookup(db, int(match[1]))
        if msg is not None:
            msg.comment = match[2].replace('\\"', '"').strip()
    return db


def _lookup(db: Database, raw_id: int) -> DbcMessage | None:
    return db.get(raw_id & 0x1FFFFFFF, bool(raw_id & EXTENDED_FLAG))


def _signal(msg: DbcMessage | None, name: str) -> DbcSignal | None:
    return None if msg is None else next((s for s in msg.signals if s.name == name), None)


def load_dbc(path: str | Path) -> Database:
    raw = Path(path).read_bytes()
    for encoding in ("utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    return parse_dbc(text, str(path))


@dataclass(frozen=True)
class MessageSignal:
    """One DBC signal as a plottable item (same interface as ByteSignal: name, unit, decode)."""

    message: DbcMessage
    signal: DbcSignal

    @property
    def name(self) -> str:
        return f"{self.message.name}.{self.signal.name}"

    @property
    def unit(self) -> str:
        return self.signal.unit

    def matches(self, frame: CanFrame) -> bool:
        return self.message.matches(frame)

    def decode(self, frame: CanFrame) -> float | None:
        if not self.message.matches(frame):
            return None
        if self.signal.multiplex_id is not None:
            mux = self.message.multiplexer()
            if mux is None or mux.raw(frame.data) != self.signal.multiplex_id:
                return None
        raw = self.signal.raw(frame.data)
        return None if raw is None else self.signal.physical(raw)

    def __hash__(self) -> int:
        return hash((self.message.frame_id, self.message.is_extended, self.signal.name))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, MessageSignal) and hash(self) == hash(other)
