"""Linux SocketCAN (raw sockets). No extra packages needed.

Covers every adapter with a Linux kernel driver: candleLight / CANable (gs_usb firmware), PiCAN and other MCP2515
HATs, PCAN-USB (peak_usb), Kvaser (kvaser_usb), on-board CAN controllers, and virtual `vcan` interfaces.
The bit rate is configured by the OS (e.g. `ip link set can0 type can bitrate 500000`), not by this driver.
"""

from __future__ import annotations

import os
import select
import socket
import struct
import sys

from ..frame import CanFrame, Direction
from .base import CanDriver, Capability, DeviceInfo, DriverError

CAN_EFF_FLAG = 0x80000000
CAN_RTR_FLAG = 0x40000000
CAN_ERR_FLAG = 0x20000000
CAN_EFF_MASK = 0x1FFFFFFF
CANFD_BRS = 0x01
CAN_MTU = 16
CANFD_MTU = 72
_CAN_FMT = "=IB3x8s"
_CANFD_FMT = "=IBB2x64s"
SOL_CAN_RAW = 101
CAN_RAW_LOOPBACK = 3
CAN_RAW_RECV_OWN_MSGS = 4
CAN_RAW_FD_FRAMES = 5


def pack_frame(frame: CanFrame) -> bytes:
    can_id = frame.arbitration_id
    if frame.is_extended:
        can_id |= CAN_EFF_FLAG
    if frame.is_remote:
        can_id |= CAN_RTR_FLAG
    if frame.is_fd:
        flags = CANFD_BRS if frame.bitrate_switch else 0
        return struct.pack(_CANFD_FMT, can_id, len(frame.data), flags, frame.data.ljust(64, b"\x00"))
    length = frame.dlc if frame.is_remote else len(frame.data)
    return struct.pack(_CAN_FMT, can_id, length, frame.data.ljust(8, b"\x00"))


def unpack_frame(raw: bytes, channel: str = "") -> CanFrame:
    if len(raw) == CANFD_MTU:
        can_id, length, flags, data = struct.unpack(_CANFD_FMT, raw)
        is_fd, brs = True, bool(flags & CANFD_BRS)
    else:
        can_id, length, data = struct.unpack(_CAN_FMT, raw[:CAN_MTU])
        is_fd, brs = False, False
    extended = bool(can_id & CAN_EFF_FLAG)
    remote = bool(can_id & CAN_RTR_FLAG)
    error = bool(can_id & CAN_ERR_FLAG)
    ident = can_id & (CAN_EFF_MASK if extended or error else 0x7FF)
    return CanFrame(
        arbitration_id=ident & (CAN_EFF_MASK if extended else 0x7FF),
        data=b"" if remote else data[:length],
        is_extended=extended, is_remote=remote, is_error=error, is_fd=is_fd, bitrate_switch=brs,
        dlc=length if remote else None, channel=channel,
    )


class SocketCanDriver(CanDriver):
    name = "socketcan"
    description = "Linux SocketCAN: candleLight/CANable (gs_usb), PiCAN/MCP2515, PCAN, Kvaser, vcan, ..."
    capabilities = Capability.CAN_FD | Capability.ERROR_FRAMES | Capability.LOOPBACK

    def __init__(self, channel: str, config=None, **options: str) -> None:
        super().__init__(channel, config, **options)
        self._sock: socket.socket | None = None

    @classmethod
    def is_available(cls) -> tuple[bool, str]:
        if sys.platform != "linux" or not hasattr(socket, "AF_CAN"):
            return False, "SocketCAN requires Linux"
        return True, ""

    @classmethod
    def detect(cls) -> list[DeviceInfo]:
        if not cls.is_available()[0]:
            return []
        found = []
        net = "/sys/class/net"
        for iface in sorted(os.listdir(net)) if os.path.isdir(net) else []:
            try:
                with open(os.path.join(net, iface, "type")) as fh:
                    if fh.read().strip() == "280":  # ARPHRD_CAN
                        found.append(DeviceInfo(cls.name, iface, "SocketCAN interface"))
            except OSError:
                continue
        return found

    def _open_impl(self) -> None:
        ok, reason = self.is_available()
        if not ok:
            raise DriverError(reason)
        try:
            sock = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
            if self.config.fd:
                sock.setsockopt(SOL_CAN_RAW, CAN_RAW_FD_FRAMES, 1)
            if self.config.receive_own_messages:
                sock.setsockopt(SOL_CAN_RAW, CAN_RAW_RECV_OWN_MSGS, 1)
            sock.bind((self.channel,))
        except OSError as exc:
            raise DriverError(f"cannot open {self.channel}: {exc}") from exc
        self._sock = sock

    def _close_impl(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    def _send_impl(self, frame: CanFrame) -> None:
        try:
            self._sock.send(pack_frame(frame))
        except OSError as exc:
            raise DriverError(f"send failed on {self.channel}: {exc}") from exc

    def _recv_impl(self, timeout: float | None) -> CanFrame | None:
        ready, _, _ = select.select([self._sock], [], [], timeout)
        if not ready:
            return None
        raw, _flags, msg_flags, _addr = self._sock.recvmsg(CANFD_MTU)
        frame = unpack_frame(raw, self.channel)
        if msg_flags & socket.MSG_CONFIRM:  # our own frame looped back
            from dataclasses import replace

            frame = replace(frame, direction=Direction.TX)
        return frame
