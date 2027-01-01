"""Per-ID statistics and bus load, the data behind the 'fixed' trace view and the statistics window."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .frame import CanFrame


def frame_bits(frame: CanFrame) -> int:
    """Approximate bits on the wire for a classic CAN frame, including worst-case stuffing.

    Standard: 47 overhead bits + 8*n data; extended: 67 + 8*n. Stuffing adds up to ~20 %.
    CAN FD frames are approximated with the same formula at the nominal rate (an upper bound).
    """
    overhead = 67 if frame.is_extended else 47
    raw = overhead + 8 * frame.length
    return int(raw * 1.2)


@dataclass
class IdStats:
    frame: CanFrame
    count: int = 1
    period_ms: float | None = None
    min_period_ms: float | None = None
    max_period_ms: float | None = None
    changed_bytes: int = 0  # bitmask of bytes that changed in the last update
    last_change: float = 0.0  # timestamp of the last payload change

    def update(self, frame: CanFrame) -> None:
        dt = (frame.timestamp - self.frame.timestamp) * 1000.0
        if dt > 0:
            self.period_ms = dt if self.period_ms is None else 0.8 * self.period_ms + 0.2 * dt
            self.min_period_ms = dt if self.min_period_ms is None else min(self.min_period_ms, dt)
            self.max_period_ms = dt if self.max_period_ms is None else max(self.max_period_ms, dt)
        mask = 0
        for i, (a, b) in enumerate(zip(self.frame.data, frame.data, strict=False)):
            if a != b:
                mask |= 1 << i
        self.changed_bytes = mask
        if mask or len(frame.data) != len(self.frame.data):
            self.last_change = frame.timestamp
        self.frame = frame
        self.count += 1


@dataclass
class BusStatistics:
    bitrate: int = 500_000
    window_s: float = 1.0
    total_frames: int = 0
    error_frames: int = 0
    std_data: int = 0
    ext_data: int = 0
    std_remote: int = 0
    ext_remote: int = 0
    fd_frames: int = 0
    peak_load: float = 0.0
    by_id: dict[tuple[int, bool], IdStats] = field(default_factory=dict)
    _recent: deque = field(default_factory=deque)  # (timestamp, bits)
    _bits: int = 0

    def add(self, frame: CanFrame) -> None:
        self.total_frames += 1
        if frame.is_error:
            self.error_frames += 1
            return
        if frame.is_fd:
            self.fd_frames += 1
        if frame.is_remote:
            if frame.is_extended:
                self.ext_remote += 1
            else:
                self.std_remote += 1
        elif frame.is_extended:
            self.ext_data += 1
        else:
            self.std_data += 1
        key = (frame.arbitration_id, frame.is_extended)
        entry = self.by_id.get(key)
        if entry is None:
            self.by_id[key] = IdStats(frame)
        else:
            entry.update(frame)
        bits = frame_bits(frame)
        self._recent.append((frame.timestamp, bits))
        self._bits += bits
        self._trim(frame.timestamp)
        self.peak_load = max(self.peak_load, self._load())

    def _trim(self, now: float) -> None:
        while self._recent and now - self._recent[0][0] > self.window_s:
            self._bits -= self._recent.popleft()[1]

    def _load(self) -> float:
        return min(1.0, self._bits / (self.bitrate * self.window_s))

    def frames_per_second(self, now: float) -> float:
        self._trim(now)
        return len(self._recent) / self.window_s

    def bus_load(self, now: float) -> float:
        """Fraction 0..1 of the bus capacity used over the last `window_s` seconds."""
        self._trim(now)
        return self._load()

    def reset(self) -> None:
        self.total_frames = self.error_frames = 0
        self.std_data = self.ext_data = self.std_remote = self.ext_remote = self.fd_frames = 0
        self.peak_load = 0.0
        self.by_id.clear()
        self._recent.clear()
        self._bits = 0
