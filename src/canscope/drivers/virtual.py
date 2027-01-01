"""In-process virtual CAN bus: several drivers opened on the same channel name see each other's frames.

Useful for tests, demos and simulating ECUs without hardware.
"""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import replace

from ..frame import CanFrame, Direction
from .base import CanDriver, Capability

_buses: dict[str, list[VirtualDriver]] = {}
_lock = threading.Lock()


class VirtualDriver(CanDriver):
    name = "virtual"
    description = "In-process virtual bus (no hardware)"
    capabilities = Capability.CAN_FD | Capability.LISTEN_ONLY | Capability.SET_BITRATE | Capability.LOOPBACK

    def __init__(self, channel: str = "default", config=None, **options: str) -> None:
        super().__init__(channel or "default", config, **options)
        self._rx: queue.Queue[CanFrame] = queue.Queue()

    def _open_impl(self) -> None:
        with _lock:
            _buses.setdefault(self.channel, []).append(self)

    def _close_impl(self) -> None:
        with _lock:
            nodes = _buses.get(self.channel, [])
            if self in nodes:
                nodes.remove(self)

    def _send_impl(self, frame: CanFrame) -> None:
        stamped = replace(frame, timestamp=time.time(), channel=self.channel)
        with _lock:
            nodes = list(_buses.get(self.channel, []))
        for node in nodes:
            if node is self:
                if self.config.receive_own_messages:
                    node._rx.put(replace(stamped, direction=Direction.TX))
            else:
                node._rx.put(replace(stamped, direction=Direction.RX))

    def _recv_impl(self, timeout: float | None) -> CanFrame | None:
        try:
            if timeout == 0:
                return self._rx.get_nowait()
            return self._rx.get(timeout=timeout)
        except queue.Empty:
            return None
