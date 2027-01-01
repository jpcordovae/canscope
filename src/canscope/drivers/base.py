"""The driver interface every CAN hardware backend implements."""

from __future__ import annotations

import abc
import enum
from collections.abc import Iterator
from dataclasses import dataclass
from typing import ClassVar

from ..frame import CanFrame


class Capability(enum.Flag):
    NONE = 0
    CAN_FD = enum.auto()          # can send/receive CAN FD frames
    LISTEN_ONLY = enum.auto()     # silent mode: no ACKs, no transmission (safe on a live vehicle bus)
    SET_BITRATE = enum.auto()     # bit rate can be set from software
    HW_TIMESTAMPS = enum.auto()   # timestamps come from the adapter, not the host
    ERROR_FRAMES = enum.auto()    # reports bus errors as error frames
    LOOPBACK = enum.auto()        # can echo own transmitted frames


@dataclass(frozen=True)
class ChannelConfig:
    bitrate: int = 500_000
    data_bitrate: int | None = None  # CAN FD data phase
    fd: bool = False
    listen_only: bool = False
    receive_own_messages: bool = False


@dataclass(frozen=True)
class DeviceInfo:
    """A detected (or detectable) piece of hardware and the URI that opens it."""

    driver: str
    channel: str
    description: str = ""

    @property
    def uri(self) -> str:
        return f"{self.driver}://{self.channel}"


class DriverError(Exception):
    """Raised for hardware/driver problems (cannot open, rejected command, ...)."""


class CanDriver(abc.ABC):
    """Base class for all backends.

    Lifecycle: ``open()`` -> ``send()`` / ``recv()`` -> ``close()`` (also usable as a context manager).
    Implementations must be safe to ``close()`` more than once, and ``recv()`` must honour `timeout`
    (``None`` = block, ``0`` = poll) so a GUI or CLI can stay responsive.
    """

    name: ClassVar[str]
    description: ClassVar[str] = ""
    capabilities: ClassVar[Capability] = Capability.NONE

    def __init__(self, channel: str, config: ChannelConfig | None = None, **options: str) -> None:
        self.channel = channel
        self.config = config or ChannelConfig()
        self.options = options
        self._open = False

    # -- availability / discovery -------------------------------------------------------------
    @classmethod
    def is_available(cls) -> tuple[bool, str]:
        """Whether this backend can run here (OS, optional packages). Returns (ok, reason)."""
        return True, ""

    @classmethod
    def detect(cls) -> list[DeviceInfo]:
        """Hardware of this kind currently connected. Backends that cannot enumerate return []."""
        return []

    # -- lifecycle -------------------------------------------------------------------------------
    def open(self) -> None:
        self._check_config()
        self._open_impl()
        self._open = True

    def close(self) -> None:
        if self._open:
            self._open = False
            self._close_impl()

    @property
    def is_open(self) -> bool:
        return self._open

    def send(self, frame: CanFrame) -> None:
        if not self._open:
            raise DriverError(f"{self.name}://{self.channel} is not open")
        if self.config.listen_only:
            raise DriverError("channel is in listen-only mode")
        if frame.is_fd and Capability.CAN_FD not in self.capabilities:
            raise DriverError(f"{self.name} does not support CAN FD")
        self._send_impl(frame)

    def recv(self, timeout: float | None = None) -> CanFrame | None:
        if not self._open:
            raise DriverError(f"{self.name}://{self.channel} is not open")
        return self._recv_impl(timeout)

    def __iter__(self) -> Iterator[CanFrame]:
        while self._open:
            frame = self.recv(timeout=0.1)
            if frame is not None:
                yield frame

    def __enter__(self) -> CanDriver:
        self.open()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _check_config(self) -> None:
        if self.config.fd and Capability.CAN_FD not in self.capabilities:
            raise DriverError(f"{self.name} does not support CAN FD")
        if self.config.listen_only and Capability.LISTEN_ONLY not in self.capabilities:
            raise DriverError(f"{self.name} does not support listen-only mode")

    # -- to implement ------------------------------------------------------------------------------
    @abc.abstractmethod
    def _open_impl(self) -> None: ...

    @abc.abstractmethod
    def _close_impl(self) -> None: ...

    @abc.abstractmethod
    def _send_impl(self, frame: CanFrame) -> None: ...

    @abc.abstractmethod
    def _recv_impl(self, timeout: float | None) -> CanFrame | None: ...
