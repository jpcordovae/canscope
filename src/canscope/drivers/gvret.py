"""GVRET binary protocol (SavvyCAN's native device protocol) over a serial port.

Used by Macchina M2 (M2RET), ESP32RET and other ESP32 / Teensy / Arduino Due CAN boards. Two buses are
supported by most firmwares: choose with ?bus=0 or ?bus=1.

URI:  gvret://COM7?bitrate=500000            gvret:///dev/ttyACM0?bitrate=250000&bus=1&listen_only=1

Frames from the device:  F1 00 <timestamp u32 LE, us> <id u32 LE, bit31 = extended> <bus<<4 | len> <data> <0>
Frames to the device:    F1 00 <id u32 LE, bit31 = extended> <bus> <len> <data> <0>
Bus setup:               F1 05 <bus0 u32> <bus1 u32>   (speed | 0x80000000 set | 0x40000000 enabled
                                                        | 0x20000000 listen only)
"""

from __future__ import annotations

import struct
import time

import serial

from ..frame import CanFrame
from .base import CanDriver, Capability, ChannelConfig, DriverError

ENABLE_BINARY = bytes([0xE7, 0xE7])
CMD = 0xF1
BUILD_CAN_FRAME, TIME_SYNC, SETUP_CANBUS, GET_CANBUS_PARAMS, GET_DEVICE_INFO = 0x00, 0x01, 0x05, 0x06, 0x07
KEEPALIVE, GET_NUM_BUSES = 0x09, 0x0C
FLAG_SET, FLAG_ENABLED, FLAG_LISTEN_ONLY = 0x80000000, 0x40000000, 0x20000000
EXTENDED_BIT = 0x80000000
# reply sizes after F1 <cmd> (bytes), for commands whose replies we skip
_REPLY_LEN = {TIME_SYNC: 4, GET_CANBUS_PARAMS: 10, GET_DEVICE_INFO: 6, KEEPALIVE: 2, GET_NUM_BUSES: 1,
              0x02: 2, 0x03: 0, 0x04: 0, 0x08: 0, 0x0D: 0}


def encode_frame(frame: CanFrame, bus: int = 0) -> bytes:
    ident = frame.arbitration_id | (EXTENDED_BIT if frame.is_extended else 0)
    header = bytes([CMD, BUILD_CAN_FRAME]) + struct.pack("<I", ident) + bytes([bus, len(frame.data)])
    return header + frame.data + b"\x00"


def setup_command(bus: int, bitrate: int, listen_only: bool) -> bytes:
    word = bitrate | FLAG_SET | FLAG_ENABLED | (FLAG_LISTEN_ONLY if listen_only else 0)
    other = 0  # leave the other bus unchanged (no "set" flag)
    return bytes([CMD, SETUP_CANBUS]) + struct.pack("<II", *((word, other) if bus == 0 else (other, word)))


class GvretParser:
    """Incremental parser for the device -> host byte stream."""

    def __init__(self) -> None:
        self.buffer = bytearray()

    def feed(self, data: bytes) -> list[tuple[int, CanFrame]]:
        """-> [(bus, frame)]"""
        self.buffer.extend(data)
        out: list[tuple[int, CanFrame]] = []
        buf = self.buffer
        while buf:
            if buf[0] != CMD:
                del buf[0]  # text output or noise
                continue
            if len(buf) < 2:
                break
            cmd = buf[1]
            if cmd == BUILD_CAN_FRAME:
                if len(buf) < 11:
                    break
                length = buf[10] & 0x0F
                total = 11 + length + 1
                if length > 8:
                    del buf[0]
                    continue
                if len(buf) < total:
                    break
                ident = struct.unpack_from("<I", buf, 6)[0]
                bus = buf[10] >> 4
                extended = bool(ident & EXTENDED_BIT)
                ident &= 0x1FFFFFFF if extended else 0x7FF
                out.append((bus, CanFrame(ident, bytes(buf[11:11 + length]), is_extended=extended,
                                          timestamp=time.time())))
                del buf[:total]
            elif cmd in _REPLY_LEN:
                total = 2 + _REPLY_LEN[cmd]
                if len(buf) < total:
                    break
                del buf[:total]
            else:
                del buf[0]
        return out


class GvretDriver(CanDriver):
    name = "gvret"
    description = "GVRET / SavvyCAN protocol: Macchina M2, ESP32RET and other ESP32 / Due / Teensy boards"
    capabilities = Capability.SET_BITRATE | Capability.LISTEN_ONLY

    def __init__(self, channel: str, config: ChannelConfig | None = None, **options) -> None:
        super().__init__(channel, config, **options)
        self.bus_index = int(options.get("bus", 0))
        self._opener = options.get("_opener") or serial.serial_for_url
        self._port = None
        self._parser = GvretParser()
        self._ready: list[CanFrame] = []

    def _open_impl(self) -> None:
        try:
            self._port = self._opener(self.channel, baudrate=int(self.options.get("ttybaudrate", 1_000_000)),
                                      timeout=0.05)
        except (serial.SerialException, ValueError, OSError) as exc:
            raise DriverError(f"cannot open {self.channel}: {exc}") from exc
        self._port.write(ENABLE_BINARY)
        self._port.write(setup_command(self.bus_index, self.config.bitrate, self.config.listen_only))
        self._parser = GvretParser()

    def _close_impl(self) -> None:
        if self._port is not None:
            self._port.close()
            self._port = None

    def _send_impl(self, frame: CanFrame) -> None:
        if frame.is_remote:
            raise DriverError("GVRET cannot send remote frames")
        self._port.write(encode_frame(frame, self.bus_index))

    def _recv_impl(self, timeout: float | None) -> CanFrame | None:
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            while self._ready:
                return self._ready.pop(0)
            chunk = self._port.read(self._port.in_waiting or 1)
            if chunk:
                self._ready.extend(f for bus, f in self._parser.feed(chunk) if bus == self.bus_index)
                if self._ready:
                    continue
            if deadline is not None and time.monotonic() >= deadline:
                return None
