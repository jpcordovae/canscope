"""Native gs_usb driver: candleLight firmware devices over USB, on Windows, Linux and macOS.

Covers CANable / CANable 2.0 with candleLight firmware, candleLight, CANtact Pro and other gs_usb devices
(VID:PID 1D50:606F). On Linux the kernel gs_usb driver already exposes them as SocketCAN (use socketcan://can0);
this driver is for Windows and macOS, or when the kernel driver is not wanted.

Needs:  pip install "canscope[gs_usb]"   (pyusb + a bundled libusb). On Windows, candleLight firmware enumerates
with WinUSB automatically; older firmware may need the WinUSB driver installed once (Zadig).

URI:  gs_usb://0            first device, channel 0
      gs_usb://0:1          first device, channel 1 (multi-channel adapters)
      gs_usb://<serial>     device with that USB serial number
Protocol as implemented by the Linux gs_usb driver and the candleLight firmware.
"""

from __future__ import annotations

import importlib.util
import struct
import time
from dataclasses import dataclass

from ..frame import CanFrame, Direction
from .base import CanDriver, Capability, ChannelConfig, DeviceInfo, DriverError

GS_USB_IDS = {(0x1D50, 0x606F): "candleLight / CANable (gs_usb)", (0x1209, 0x2323): "CANtact Pro (gs_usb)",
              (0x1CD2, 0x606F): "Geschwister Schneider USB/CAN", (0x16D0, 0x10B8): "candleLight (gs_usb)"}

# control requests
BREQ_HOST_FORMAT, BREQ_BITTIMING, BREQ_MODE, BREQ_BERR, BREQ_BT_CONST, BREQ_DEVICE_CONFIG = range(6)
BREQ_TIMESTAMP, BREQ_IDENTIFY = 6, 7
REQ_OUT, REQ_IN = 0x41, 0xC1  # vendor request to interface
MODE_RESET, MODE_START = 0, 1
FLAG_LISTEN_ONLY, FLAG_LOOP_BACK, FLAG_TRIPLE_SAMPLE, FLAG_ONE_SHOT, FLAG_HW_TIMESTAMP = 1, 2, 4, 8, 16
FEATURE_LISTEN_ONLY, FEATURE_HW_TIMESTAMP = 1, 16
EP_IN, EP_OUT = 0x81, 0x02
ECHO_RX = 0xFFFFFFFF
CAN_EFF_FLAG, CAN_RTR_FLAG, CAN_ERR_FLAG = 0x80000000, 0x40000000, 0x20000000
_FRAME = struct.Struct("<IIBBBB8s")      # echo_id, can_id, dlc, channel, flags, reserved, data
_FRAME_TS = struct.Struct("<IIBBBB8sI")  # ... + timestamp_us
_BT_CONST = struct.Struct("<10I")


@dataclass(frozen=True)
class BitTimingConst:
    feature: int
    fclk: int
    tseg1_min: int
    tseg1_max: int
    tseg2_min: int
    tseg2_max: int
    sjw_max: int
    brp_min: int
    brp_max: int
    brp_inc: int

    @classmethod
    def unpack(cls, raw: bytes) -> BitTimingConst:
        return cls(*_BT_CONST.unpack(bytes(raw)[:40]))


def calc_bittiming(bitrate: int, c: BitTimingConst, sample_point: float = 0.875) -> tuple[int, int, int, int]:
    """(brp, tseg1, tseg2, sjw) giving exactly `bitrate` with the sample point closest to `sample_point`."""
    best = None
    for brp in range(c.brp_min, c.brp_max + 1, max(1, c.brp_inc)):
        tq, rest = divmod(c.fclk, brp * bitrate)
        if rest or tq < 1 + c.tseg1_min + c.tseg2_min or tq > 1 + c.tseg1_max + c.tseg2_max:
            continue
        tseg1 = min(c.tseg1_max, max(c.tseg1_min, round(tq * sample_point) - 1))
        tseg2 = tq - 1 - tseg1
        if not c.tseg2_min <= tseg2 <= c.tseg2_max:
            continue
        error = abs((1 + tseg1) / tq - sample_point)
        if best is None or error < best[0] - 1e-9:
            best = (error, brp, tseg1, tseg2)
    if best is None:
        raise DriverError(f"no bit timing for {bitrate} bit/s with a {c.fclk} Hz CAN clock")
    _, brp, tseg1, tseg2 = best
    return brp, tseg1, tseg2, min(c.sjw_max, tseg2)


def pack_frame(frame: CanFrame, channel: int, echo_id: int) -> bytes:
    can_id = frame.arbitration_id
    can_id |= (CAN_EFF_FLAG if frame.is_extended else 0) | (CAN_RTR_FLAG if frame.is_remote else 0)
    dlc = frame.dlc if frame.is_remote else len(frame.data)
    return _FRAME.pack(echo_id, can_id, dlc, channel, 0, 0, frame.data.ljust(8, b"\x00"))


def unpack_frame(raw: bytes, channel_name: str = "", hw_timestamps: bool = False) -> tuple[int, int, CanFrame]:
    """-> (echo_id, channel, frame)."""
    if hw_timestamps and len(raw) >= _FRAME_TS.size:
        echo_id, can_id, dlc, channel, _flags, _res, data, _ts_us = _FRAME_TS.unpack(bytes(raw[:_FRAME_TS.size]))
    else:
        echo_id, can_id, dlc, channel, _flags, _res, data = _FRAME.unpack(bytes(raw[:_FRAME.size]))
    error = bool(can_id & CAN_ERR_FLAG)
    extended = bool(can_id & CAN_EFF_FLAG)
    remote = bool(can_id & CAN_RTR_FLAG)
    ident = can_id & (0x1FFFFFFF if extended else 0x7FF)
    if error:
        ident = 0
    length = min(dlc, 8)
    frame = CanFrame(ident, b"" if remote or error else bytes(data[:length]), is_extended=extended and not error,
                     is_remote=remote and not error, is_error=error, dlc=length if remote else None,
                     channel=channel_name, timestamp=time.time(),
                     direction=Direction.RX if echo_id == ECHO_RX else Direction.TX)
    return echo_id, channel, frame


def _backend():
    try:
        import libusb_package  # bundled libusb-1.0 (Windows, macOS)

        return libusb_package.get_libusb1_backend()
    except ImportError:
        return None  # pyusb finds a system libusb


class GsUsbDriver(CanDriver):
    name = "gs_usb"
    description = "candleLight / CANable (candleLight fw) / CANtact Pro over USB, native (Windows, Linux, macOS)"
    capabilities = Capability.SET_BITRATE | Capability.LISTEN_ONLY | Capability.HW_TIMESTAMPS | Capability.LOOPBACK

    def __init__(self, channel: str = "0", config: ChannelConfig | None = None, **options) -> None:
        super().__init__(channel or "0", config, **options)
        device_part, _, chan = self.channel.partition(":")
        self.device_selector = device_part or "0"
        self.can_channel = int(chan or 0)
        self._dev = options.get("_device")  # tests inject a fake USB device
        self._echo = 0
        self._hw_ts = False
        self._pending: list[CanFrame] = []

    @classmethod
    def is_available(cls) -> tuple[bool, str]:
        if importlib.util.find_spec("usb") is None:
            return False, 'pip install "canscope[gs_usb]"'
        return True, ""

    @classmethod
    def _find_all(cls) -> list:
        import usb.core

        devices = []
        for (vid, pid) in GS_USB_IDS:
            devices.extend(usb.core.find(find_all=True, idVendor=vid, idProduct=pid, backend=_backend()) or [])
        return devices

    @classmethod
    def detect(cls) -> list[DeviceInfo]:
        if not cls.is_available()[0]:
            return []
        found = []
        try:
            for i, dev in enumerate(cls._find_all()):
                found.append(DeviceInfo(cls.name, str(i), GS_USB_IDS.get((dev.idVendor, dev.idProduct), "gs_usb")))
        except Exception:  # noqa: BLE001 - no libusb backend, permissions, ...
            return []
        return found

    def _ctrl_in(self, request: int, value: int, length: int) -> bytes:
        return bytes(self._dev.ctrl_transfer(REQ_IN, request, value, 0, length, timeout=1000))

    def _ctrl_out(self, request: int, value: int, data: bytes) -> None:
        self._dev.ctrl_transfer(REQ_OUT, request, value, 0, data, timeout=1000)

    def _open_impl(self) -> None:
        if self._dev is None:
            ok, reason = self.is_available()
            if not ok:
                raise DriverError(reason)
            try:
                devices = self._find_all()
            except Exception as exc:  # noqa: BLE001
                raise DriverError(f"USB backend unavailable: {exc}") from exc
            if self.device_selector.isdigit() and len(self.device_selector) < 4:
                index = int(self.device_selector)
                if index >= len(devices):
                    raise DriverError(f"gs_usb device #{index} not found ({len(devices)} connected)")
                self._dev = devices[index]
            else:
                self._dev = next((d for d in devices if getattr(d, "serial_number", None) == self.device_selector),
                                 None)
                if self._dev is None:
                    raise DriverError(f"gs_usb device with serial {self.device_selector} not found")
            try:
                self._dev.set_configuration()
            except Exception:  # noqa: BLE001 - already configured
                pass
        try:
            self._ctrl_out(BREQ_HOST_FORMAT, 1, struct.pack("<I", 0x0000BEEF))
            config = self._ctrl_in(BREQ_DEVICE_CONFIG, 1, 12)
            channels = config[3] + 1
            if self.can_channel >= channels:
                raise DriverError(f"device has {channels} channel(s)")
            const = BitTimingConst.unpack(self._ctrl_in(BREQ_BT_CONST, self.can_channel, 40))
            brp, tseg1, tseg2, sjw = calc_bittiming(self.config.bitrate, const)
            self._ctrl_out(BREQ_MODE, self.can_channel, struct.pack("<II", MODE_RESET, 0))
            self._ctrl_out(BREQ_BITTIMING, self.can_channel, struct.pack("<5I", 1, tseg1 - 1, tseg2, sjw, brp))
            flags = 0
            if self.config.listen_only:
                if not const.feature & FEATURE_LISTEN_ONLY:
                    raise DriverError("this device does not support listen-only mode")
                flags |= FLAG_LISTEN_ONLY
            self._hw_ts = bool(const.feature & FEATURE_HW_TIMESTAMP) and self.options.get("hw_timestamps", "0") == "1"
            if self._hw_ts:
                flags |= FLAG_HW_TIMESTAMP
            self._ctrl_out(BREQ_MODE, self.can_channel, struct.pack("<II", MODE_START, flags))
        except DriverError:
            raise
        except Exception as exc:  # noqa: BLE001 - usb.core.USBError and friends
            raise DriverError(f"gs_usb setup failed: {exc}") from exc

    def _close_impl(self) -> None:
        if self._dev is None:
            return
        try:
            self._ctrl_out(BREQ_MODE, self.can_channel, struct.pack("<II", MODE_RESET, 0))
        except Exception:  # noqa: BLE001 - device unplugged
            pass
        try:
            import usb.util

            usb.util.dispose_resources(self._dev)
        except Exception:  # noqa: BLE001
            pass
        if "_device" not in self.options:
            self._dev = None

    def _send_impl(self, frame: CanFrame) -> None:
        self._echo = (self._echo + 1) % 64
        try:
            self._dev.write(EP_OUT, pack_frame(frame, self.can_channel, self._echo), timeout=1000)
        except Exception as exc:  # noqa: BLE001
            raise DriverError(f"gs_usb write failed: {exc}") from exc

    def _recv_impl(self, timeout: float | None) -> CanFrame | None:
        ms = 0 if timeout == 0 else (int(timeout * 1000) if timeout is not None else 0)
        while True:
            try:
                raw = self._dev.read(EP_IN, 64, timeout=max(1, ms) if timeout is not None else 0)
            except Exception as exc:  # noqa: BLE001
                if "timeout" in str(exc).lower() or getattr(exc, "errno", None) in (110, 10060):
                    return None
                raise DriverError(f"gs_usb read failed: {exc}") from exc
            if not raw:
                return None
            echo_id, channel, frame = unpack_frame(bytes(raw), self.channel, self._hw_ts)
            if channel != self.can_channel:
                continue
            if echo_id != ECHO_RX and not self.config.receive_own_messages:
                continue  # TX confirmation
            return frame
