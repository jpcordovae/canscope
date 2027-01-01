"""ELM327 / STN11xx OBD adapters (USB, or Bluetooth through a serial COM port).

These are the most common OBD dongles. They are not real CAN interfaces: they monitor the bus as text and send
one frame at a time, so they suit diagnostics (OBD-II, UDS requests) and light monitoring; at high bus load the
dongle's buffer overflows ("BUFFER FULL"). For full-rate capture use a CANable or similar.

URI:  elm327://COM6?bitrate=500000            elm327:///dev/rfcomm0?bitrate=250000&extended=1
Receive = monitor all (ATMA); send = stop monitoring, set the header (ATSH), send the data, collect the replies,
then monitor again.
"""

from __future__ import annotations

import re
import time

import serial

from ..frame import CanFrame
from .base import CanDriver, Capability, ChannelConfig, DriverError

PROTOCOLS = {(500_000, False): "6", (500_000, True): "7", (250_000, False): "8", (250_000, True): "9"}
PROMPT = b">"
_LINE = re.compile(r"^([0-9A-F]{3}|[0-9A-F]{8})((?:\s*[0-9A-F]{2})*)\s*$")


def parse_line(line: str) -> CanFrame | None:
    """'7E8 03 41 0D 32' or '18DAF110 03 41 0D 32' (headers on, spaces on) -> CanFrame."""
    text = line.strip().upper()
    match = _LINE.match(text)
    if not match:
        return None
    ident = int(match[1], 16)
    data = bytes.fromhex(match[2].replace(" ", ""))
    if len(data) > 8:
        return None
    return CanFrame(ident, data, is_extended=len(match[1]) == 8, timestamp=time.time())


class Elm327Driver(CanDriver):
    name = "elm327"
    description = "ELM327 / STN11xx OBD dongles (USB or Bluetooth COM port): diagnostics and light monitoring"
    capabilities = Capability.LISTEN_ONLY

    def __init__(self, channel: str, config: ChannelConfig | None = None, **options) -> None:
        super().__init__(channel, config, **options)
        self.extended = options.get("extended", "0") in ("1", "true", "yes")
        self._opener = options.get("_opener") or serial.serial_for_url
        self._port = None
        self._buffer = bytearray()
        self._ready: list[CanFrame] = []
        self._monitoring = False
        self._header = None

    # -- low level ---------------------------------------------------------------------------------
    def _command(self, text: str, timeout: float = 2.0) -> list[str]:
        """Sends a command and returns the reply lines up to the '>' prompt."""
        self._port.write(text.encode("ascii") + b"\r")
        deadline = time.monotonic() + timeout
        data = bytearray()
        while time.monotonic() < deadline:
            chunk = self._port.read(self._port.in_waiting or 1)
            if chunk:
                data.extend(chunk)
                if PROMPT in data:
                    break
        text_out = data.split(PROMPT)[0].decode("ascii", errors="ignore")
        return [ln.strip() for ln in re.split(r"[\r\n]+", text_out) if ln.strip() and ln.strip() != text]

    def _start_monitor(self) -> None:
        self._port.write(b"ATMA\r")
        self._monitoring = True

    def _stop_monitor(self) -> None:
        if not self._monitoring:
            return
        self._port.write(b"\r")  # any character stops ATMA; the dongle answers with STOPPED and a prompt
        deadline = time.monotonic() + 1.0
        data = bytearray()
        while time.monotonic() < deadline and PROMPT not in data:
            chunk = self._port.read(self._port.in_waiting or 1)
            if chunk:
                data.extend(chunk)
        self._collect(data.split(PROMPT)[0])
        self._monitoring = False

    def _collect(self, raw: bytes) -> None:
        for line in re.split(rb"[\r\n]+", bytes(raw)):
            frame = parse_line(line.decode("ascii", errors="ignore"))
            if frame is not None:
                self._ready.append(frame)

    # -- driver ------------------------------------------------------------------------------------
    def _open_impl(self) -> None:
        key = (self.config.bitrate, self.extended)
        if key not in PROTOCOLS:
            raise DriverError("ELM327 supports 250000 or 500000 bit/s (OBD-II CAN protocols 6-9)")
        try:
            self._port = self._opener(self.channel, baudrate=int(self.options.get("ttybaudrate", 38400)), timeout=0.05)
        except (serial.SerialException, ValueError, OSError) as exc:
            raise DriverError(f"cannot open {self.channel}: {exc}") from exc
        reply = self._command("ATZ", timeout=3.0)
        if not any("ELM" in r or "STN" in r for r in reply):
            reply = self._command("ATI")
            if not any("ELM" in r or "STN" in r for r in reply):
                self._port.close()
                raise DriverError(f"no ELM327 answer on {self.channel} (got {reply!r})")
        for cmd in ("ATE0", "ATL0", "ATS1", "ATH1", "ATCAF0", f"ATSP{PROTOCOLS[key]}"):
            self._command(cmd)
        self._start_monitor()

    def _close_impl(self) -> None:
        if self._port is not None:
            try:
                self._stop_monitor()
            finally:
                self._port.close()
                self._port = None

    def _send_impl(self, frame: CanFrame) -> None:
        if frame.is_extended != self.extended:
            raise DriverError("ELM327: frame ID type does not match the protocol (use ?extended=1 for 29-bit)")
        if frame.is_remote or not frame.data:
            raise DriverError("ELM327 sends data frames only")
        self._stop_monitor()
        header = frame.id_text
        if header != self._header:
            self._command(f"ATSH{header}")
            self._header = header
        replies = self._command(frame.data.hex().upper(), timeout=1.0)
        self._collect("\r".join(replies).encode())
        self._start_monitor()

    def _recv_impl(self, timeout: float | None) -> CanFrame | None:
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if self._ready:
                return self._ready.pop(0)
            chunk = self._port.read(self._port.in_waiting or 1)
            if chunk:
                self._buffer.extend(chunk)
                *lines, rest = re.split(rb"[\r\n]+", bytes(self._buffer))
                self._buffer = bytearray(rest)
                for line in lines:
                    text = line.decode("ascii", errors="ignore").strip(">").strip()
                    if "BUFFER FULL" in text:  # monitoring stopped by the dongle: restart it
                        self._start_monitor()
                    frame = parse_line(text)
                    if frame is not None:
                        self._ready.append(frame)
                continue
            if deadline is not None and time.monotonic() >= deadline:
                return None
