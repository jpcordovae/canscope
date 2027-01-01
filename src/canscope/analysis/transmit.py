"""Transmit list: manual and cyclic frames (the 'interactive generator' of the analyzer)."""

from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field

from ..frame import CanFrame

_ids = itertools.count(1)


@dataclass
class TxEntry:
    arbitration_id: int
    data: bytes = b""
    is_extended: bool = False
    is_fd: bool = False
    cycle_ms: float = 0.0          # 0 = manual only
    enabled: bool = False          # cyclic sending active
    name: str = ""
    sent: int = 0
    uid: int = field(default_factory=lambda: next(_ids))
    _next_due: float = 0.0

    def frame(self) -> CanFrame:
        return CanFrame(self.arbitration_id, self.data, is_extended=self.is_extended, is_fd=self.is_fd)


class TransmitList:
    def __init__(self) -> None:
        self.entries: list[TxEntry] = []

    def add(self, entry: TxEntry) -> TxEntry:
        entry.frame()  # validates id/data
        self.entries.append(entry)
        return entry

    def remove(self, uid: int) -> None:
        self.entries = [e for e in self.entries if e.uid != uid]

    def get(self, uid: int) -> TxEntry | None:
        return next((e for e in self.entries if e.uid == uid), None)

    def due(self, now: float | None = None) -> list[TxEntry]:
        """Cyclic entries whose period elapsed; schedules their next transmission."""
        now = time.monotonic() if now is None else now
        ready = []
        for e in self.entries:
            if not e.enabled or e.cycle_ms <= 0:
                continue
            if e._next_due == 0.0 or now >= e._next_due:
                ready.append(e)
                period = e.cycle_ms / 1000.0
                # keep a fixed cadence; if we fell far behind, resynchronise instead of bursting
                e._next_due = now + period if e._next_due == 0.0 or now - e._next_due > period else e._next_due + period
        return ready
