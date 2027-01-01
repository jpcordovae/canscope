"""SLCAN (Lawicel ASCII protocol) over a serial port.

Works with CANable (slcan firmware), CANtact, USBtin, Lawicel CANUSB and the many ESP32 / Arduino / STM32
"slcan" sketches. CAN FD frames use the CANable 2.0 extensions ('d', 'D', 'b', 'B').

    t iii l dd..   standard data frame        T iiiiiiii l dd..   extended data frame
    r iii l        standard remote frame      R iiiiiiii l        extended remote frame
    d/b iii l dd.. FD standard (b = with BRS) D/B iiiiiiii l dd.. FD extended (B = with BRS)

Each line ends with CR. With timestamps enabled ('Z1'), 4 hex digits of milliseconds (0..59999) follow.
"""

from __future__ import annotations

import time

import serial

from ..frame import CanFrame, dlc_to_len, len_to_dlc
from .base import CanDriver, Capability, ChannelConfig, DeviceInfo, DriverError

BITRATE_CODES: dict[int, str] = {
    10_000: "S0", 20_000: "S1", 50_000: "S2", 100_000: "S3", 125_000: "S4",
    250_000: "S5", 500_000: "S6", 800_000: "S7", 1_000_000: "S8",
}
# CANable 2.0 slcan firmware data-phase rates
DATA_BITRATE_CODES: dict[int, str] = {2_000_000: "Y2", 5_000_000: "Y5"}

# USB VID:PID of adapters that ship with (or commonly run) SLCAN firmware
KNOWN_SLCAN_USB_IDS: dict[tuple[int, int], str] = {
    (0x16D0, 0x117E): "CANable (slcan firmware)",
    (0xAD50, 0x60C4): "CANtact",
    (0x04D8, 0x000A): "USBtin",
    (0x0403, 0xFFA8): "Lawicel CANUSB",
}

_CR = b"\r"
_BELL = b"\a"


def encode_frame(frame: CanFrame) -> str:
    """CanFrame -> SLCAN command (without the trailing CR)."""
    if frame.is_fd:
        kind = ("B" if frame.bitrate_switch else "D") if frame.is_extended else ("b" if frame.bitrate_switch else "d")
    elif frame.is_remote:
        kind = "R" if frame.is_extended else "r"
    else:
        kind = "T" if frame.is_extended else "t"
    ident = f"{frame.arbitration_id:08X}" if frame.is_extended else f"{frame.arbitration_id:03X}"
    dlc = len_to_dlc(len(frame.data)) if frame.is_fd else (frame.dlc if frame.is_remote else len(frame.data))
    return f"{kind}{ident}{dlc:X}{frame.data.hex().upper()}"


def decode_frame(line: str, channel: str = "", timestamps: bool = False) -> CanFrame | None:
    """SLCAN line -> CanFrame; returns None for anything that is not a frame (acks, status, junk)."""
    line = line.strip()
    if not line or line[0] not in "tTrRdDbB":
        return None
    kind = line[0]
    extended = kind in "TRDB"
    id_len = 8 if extended else 3
    try:
        ident = int(line[1:1 + id_len], 16)
        dlc = int(line[1 + id_len], 16)
        rest = line[2 + id_len:]
        is_fd = kind in "dDbB"
        is_remote = kind in "rR"
        length = dlc_to_len(dlc) if is_fd else min(dlc, 8)
        data = b"" if is_remote else bytes.fromhex(rest[: 2 * length])
        if len(data) != (0 if is_remote else length):
            return None
        tail = rest[2 * length:] if not is_remote else rest
        stamp = time.time()
        if timestamps and len(tail) >= 4:
            ms = int(tail[:4], 16)
            stamp = int(time.time() / 60) * 60 + ms / 1000.0  # device counter wraps every 60 s
        return CanFrame(
            arbitration_id=ident, data=data, is_extended=extended, is_remote=is_remote, is_fd=is_fd,
            bitrate_switch=kind in "bB", dlc=dlc if is_remote else None, timestamp=stamp, channel=channel,
        )
    except (ValueError, IndexError):
        return None


class SlcanDriver(CanDriver):
    name = "slcan"
    description = "SLCAN/Lawicel serial adapters: CANable (slcan fw), CANtact, USBtin, CANUSB, ESP32/Arduino sketches"
    capabilities = Capability.SET_BITRATE | Capability.LISTEN_ONLY | Capability.CAN_FD | Capability.HW_TIMESTAMPS

    def __init__(self, channel: str, config: ChannelConfig | None = None, **options: str) -> None:
        super().__init__(channel, config, **options)
        self.serial_baudrate = int(options.get("ttybaudrate", 115200))  # ignored by USB CDC adapters
        self.timestamps = options.get("timestamps", "0") in ("1", "true", "yes")
        self._port = None
        self._buffer = bytearray()
        self._opener = options.get("_opener") or serial.serial_for_url

    @classmethod
    def detect(cls) -> list[DeviceInfo]:
        from serial.tools import list_ports

        found = []
        for port in list_ports.comports():
            if port.vid is not None and (port.vid, port.pid) in KNOWN_SLCAN_USB_IDS:
                found.append(DeviceInfo(cls.name, port.device, KNOWN_SLCAN_USB_IDS[(port.vid, port.pid)]))
        return found

    def _command(self, text: str) -> None:
        self._port.write(text.encode("ascii") + _CR)

    def _open_impl(self) -> None:
        if self.config.bitrate not in BITRATE_CODES:
            raise DriverError(f"SLCAN supports bit rates {sorted(BITRATE_CODES)}; got {self.config.bitrate}")
        if self.config.fd and self.config.data_bitrate and self.config.data_bitrate not in DATA_BITRATE_CODES:
            raise DriverError(f"SLCAN FD data bit rates: {sorted(DATA_BITRATE_CODES)}")
        try:
            self._port = self._opener(self.channel, baudrate=self.serial_baudrate, timeout=0.05)
        except (serial.SerialException, ValueError, OSError) as exc:
            raise DriverError(f"cannot open {self.channel}: {exc}") from exc
        # Close any channel left open by a previous session, then configure and open.
        self._command("C")
        self._command(BITRATE_CODES[self.config.bitrate])
        if self.config.fd and self.config.data_bitrate:
            self._command(DATA_BITRATE_CODES[self.config.data_bitrate])
        self._command("Z1" if self.timestamps else "Z0")
        self._command("L" if self.config.listen_only else "O")
        self._port.reset_input_buffer() if hasattr(self._port, "reset_input_buffer") else None
        self._buffer.clear()

    def _close_impl(self) -> None:
        if self._port is not None:
            try:
                self._command("C")
            finally:
                self._port.close()
                self._port = None

    def _send_impl(self, frame: CanFrame) -> None:
        self._command(encode_frame(frame))

    def _recv_impl(self, timeout: float | None) -> CanFrame | None:
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            frame = self._pop_line()
            if frame is not None:
                return frame
            chunk = self._port.read(self._port.in_waiting or 1)
            if chunk:
                self._buffer.extend(chunk)
                continue
            if deadline is not None and time.monotonic() >= deadline:
                return None

    def _pop_line(self) -> CanFrame | None:
        while True:
            # BEL (error) and CR both terminate a response; only CR-terminated lines can be frames
            idx = min((i for i in (self._buffer.find(_CR), self._buffer.find(_BELL)) if i >= 0), default=-1)
            if idx < 0:
                return None
            line = self._buffer[:idx].decode("ascii", errors="ignore")
            del self._buffer[: idx + 1]
            frame = decode_frame(line, self.channel, self.timestamps)
            if frame is not None:
                return frame
