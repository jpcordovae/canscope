"""Bridge to python-can, so canscope works with any interface python-can supports.

That includes gs_usb (candleLight/CANable on Windows and macOS), PEAK PCAN, Kvaser, Vector, IXXAT, NI-XNET,
and more. Install with `pip install canscope[python-can]`.

URI examples:  python-can://gs_usb?index=0   python-can://pcan:PCAN_USBBUS1   python-can://kvaser:0
(the part before ':' is the python-can interface name, the part after it is its channel)
"""

from __future__ import annotations

import importlib.util

from ..frame import CanFrame, Direction
from .base import CanDriver, Capability, DriverError


class PythonCanDriver(CanDriver):
    name = "python-can"
    description = "Any python-can interface: gs_usb (candleLight), PCAN, Kvaser, Vector, IXXAT, ..."
    capabilities = Capability.CAN_FD | Capability.LISTEN_ONLY | Capability.SET_BITRATE | Capability.HW_TIMESTAMPS

    def __init__(self, channel: str, config=None, **options: str) -> None:
        super().__init__(channel, config, **options)
        interface, _, sub = channel.partition(":")
        self.interface = interface
        self.sub_channel = sub or None
        self._bus = None

    @classmethod
    def is_available(cls) -> tuple[bool, str]:
        if importlib.util.find_spec("can") is None:
            return False, "pip install canscope[python-can]"
        return True, ""

    def _open_impl(self) -> None:
        ok, reason = self.is_available()
        if not ok:
            raise DriverError(reason)
        import can

        kwargs: dict = {"interface": self.interface, "bitrate": self.config.bitrate,
                        "receive_own_messages": self.config.receive_own_messages}
        if self.sub_channel is not None:
            kwargs["channel"] = self.sub_channel
        if self.config.fd:
            kwargs["fd"] = True
            if self.config.data_bitrate:
                kwargs["data_bitrate"] = self.config.data_bitrate
        if self.config.listen_only:
            kwargs["state"] = can.BusState.PASSIVE
        extra = {k: v for k, v in self.options.items() if not k.startswith("_")}
        for key, value in extra.items():
            kwargs[key] = int(value) if value.isdigit() else value
        try:
            self._bus = can.Bus(**kwargs)
        except Exception as exc:  # noqa: BLE001 - python-can backends raise many exception types
            raise DriverError(f"python-can {self.interface}: {exc}") from exc

    def _close_impl(self) -> None:
        if self._bus is not None:
            self._bus.shutdown()
            self._bus = None

    def _send_impl(self, frame: CanFrame) -> None:
        import can

        msg = can.Message(
            arbitration_id=frame.arbitration_id, data=frame.data, is_extended_id=frame.is_extended,
            is_remote_frame=frame.is_remote, is_fd=frame.is_fd, bitrate_switch=frame.bitrate_switch,
            dlc=frame.dlc if frame.is_remote else None,
        )
        try:
            self._bus.send(msg)
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"send failed: {exc}") from exc

    def _recv_impl(self, timeout: float | None) -> CanFrame | None:
        msg = self._bus.recv(timeout)
        if msg is None:
            return None
        return CanFrame(
            arbitration_id=msg.arbitration_id, data=b"" if msg.is_remote_frame else bytes(msg.data),
            is_extended=msg.is_extended_id, is_remote=msg.is_remote_frame, is_error=msg.is_error_frame,
            is_fd=msg.is_fd, bitrate_switch=msg.bitrate_switch,
            dlc=msg.dlc if msg.is_remote_frame else None, timestamp=msg.timestamp, channel=self.channel,
            direction=Direction.RX if msg.is_rx else Direction.TX,
        )
