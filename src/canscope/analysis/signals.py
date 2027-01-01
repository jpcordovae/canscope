"""Simple byte-aligned signal definitions for plotting before a DBC is loaded."""

from __future__ import annotations

from dataclasses import dataclass

from ..frame import CanFrame


@dataclass(frozen=True)
class ByteSignal:
    name: str
    arbitration_id: int
    start_byte: int = 0
    length: int = 1                 # bytes: 1, 2 or 4
    byte_order: str = "big"         # "big" (Motorola) or "little" (Intel)
    signed: bool = False
    scale: float = 1.0
    offset: float = 0.0
    is_extended: bool = False

    def __post_init__(self) -> None:
        if self.length not in (1, 2, 4):
            raise ValueError("length must be 1, 2 or 4 bytes")
        if self.byte_order not in ("big", "little"):
            raise ValueError("byte order must be 'big' or 'little'")
        if not 0 <= self.start_byte <= 63:
            raise ValueError("start byte out of range")

    def matches(self, frame: CanFrame) -> bool:
        return (frame.arbitration_id == self.arbitration_id and frame.is_extended == self.is_extended
                and not frame.is_error and not frame.is_remote)

    def decode(self, frame: CanFrame) -> float | None:
        if not self.matches(frame):
            return None
        raw = frame.data[self.start_byte:self.start_byte + self.length]
        if len(raw) != self.length:
            return None
        value = int.from_bytes(raw, self.byte_order, signed=self.signed)
        return value * self.scale + self.offset
