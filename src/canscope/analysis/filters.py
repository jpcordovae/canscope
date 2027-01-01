"""Pass/stop filters for the measurement data flow."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..frame import CanFrame, Direction


def parse_id_ranges(text: str) -> list[tuple[int, int]]:
    """'100-1FF, 7DF, 18FEF100' -> [(0x100, 0x1FF), (0x7DF, 0x7DF), (0x18FEF100, 0x18FEF100)] (hex)."""
    ranges: list[tuple[int, int]] = []
    for part in text.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        low, sep, high = part.partition("-")
        lo = int(low.strip(), 16)
        hi = int(high.strip(), 16) if sep else lo
        if hi < lo:
            raise ValueError(f"range {part!r} is reversed")
        ranges.append((lo, hi))
    return ranges


@dataclass
class FrameFilter:
    """mode='pass': only listed IDs go through (empty list = everything). mode='stop': listed IDs are dropped."""

    mode: str = "pass"
    ranges: list[tuple[int, int]] = field(default_factory=list)
    show_rx: bool = True
    show_tx: bool = True
    show_errors: bool = True

    def matches(self, frame: CanFrame) -> bool:
        if frame.is_error:
            return self.show_errors
        if frame.direction is Direction.RX and not self.show_rx:
            return False
        if frame.direction is Direction.TX and not self.show_tx:
            return False
        if not self.ranges:
            return True
        hit = any(lo <= frame.arbitration_id <= hi for lo, hi in self.ranges)
        return hit if self.mode == "pass" else not hit
