"""Hardware-independent CAN / CAN FD frame."""

from __future__ import annotations

import enum
import time
from dataclasses import dataclass, field

CAN_FD_LENGTHS: tuple[int, ...] = (0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64)


class Direction(enum.Enum):
    RX = "Rx"
    TX = "Tx"


def len_to_dlc(length: int) -> int:
    """Smallest DLC code (0..15) whose payload length is >= `length`."""
    for dlc, size in enumerate(CAN_FD_LENGTHS):
        if size >= length:
            return dlc
    raise ValueError(f"CAN FD payload too long: {length} bytes")


def dlc_to_len(dlc: int) -> int:
    if not 0 <= dlc <= 15:
        raise ValueError(f"DLC out of range: {dlc}")
    return CAN_FD_LENGTHS[dlc]


@dataclass(frozen=True)
class CanFrame:
    arbitration_id: int
    data: bytes = b""
    is_extended: bool = False
    is_remote: bool = False
    is_error: bool = False
    is_fd: bool = False
    bitrate_switch: bool = False
    dlc: int | None = None  # for remote frames (no data) and classic DLC > 8 cases; defaults to len(data)
    timestamp: float = field(default_factory=time.time, compare=False)
    channel: str = field(default="", compare=False)
    direction: Direction = field(default=Direction.RX, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "data", bytes(self.data))
        limit = 0x1FFFFFFF if self.is_extended else 0x7FF
        if not 0 <= self.arbitration_id <= limit:
            raise ValueError(f"arbitration id 0x{self.arbitration_id:X} out of range for "
                             f"{'extended' if self.is_extended else 'standard'} frame")
        if self.is_fd:
            if self.is_remote:
                raise ValueError("CAN FD has no remote frames")
            if len(self.data) not in CAN_FD_LENGTHS:
                raise ValueError(f"CAN FD payload must be one of {CAN_FD_LENGTHS}, got {len(self.data)}")
        else:
            if self.bitrate_switch:
                raise ValueError("bitrate switch only applies to CAN FD frames")
            if len(self.data) > 8:
                raise ValueError("classic CAN payload is at most 8 bytes")
            if self.is_remote and self.data:
                raise ValueError("remote frames carry no data")
        if self.dlc is None:
            object.__setattr__(self, "dlc", len_to_dlc(len(self.data)) if self.is_fd else len(self.data))

    @property
    def length(self) -> int:
        return len(self.data) if not self.is_remote else 0

    @property
    def id_text(self) -> str:
        return f"{self.arbitration_id:08X}" if self.is_extended else f"{self.arbitration_id:03X}"

    def __str__(self) -> str:
        kind = "FD " if self.is_fd else ""
        payload = "remote request" if self.is_remote else " ".join(f"{b:02X}" for b in self.data)
        return f"{self.id_text}  {kind}[{self.dlc}]  {payload}"
