"""Hardware drivers tested against simulated devices (no hardware needed)."""

import struct

import pytest

from canscope.drivers import ChannelConfig, DriverError, drivers, gs_usb, gvret, parse_uri
from canscope.drivers.elm327 import Elm327Driver, parse_line
from canscope.frame import CanFrame, Direction

CANDLELIGHT_CONST = gs_usb.BitTimingConst(gs_usb.FEATURE_LISTEN_ONLY | gs_usb.FEATURE_HW_TIMESTAMP, 48_000_000,
                                          1, 16, 1, 8, 4, 1, 1024, 1)


def test_new_drivers_registered_and_uri():
    assert {"gs_usb", "gvret", "elm327"} <= set(drivers())
    cls, channel, config, options = parse_uri("gvret://COM7?bitrate=250000&bus=1")
    assert cls.name == "gvret" and channel == "COM7" and options == {"bus": "1"}


# -- gs_usb -------------------------------------------------------------------------------------------
def test_gs_usb_bit_timing():
    assert gs_usb.calc_bittiming(500_000, CANDLELIGHT_CONST) == (6, 13, 2, 2)  # 16 tq, 87.5 %
    brp, tseg1, tseg2, _ = gs_usb.calc_bittiming(250_000, CANDLELIGHT_CONST)
    assert 48_000_000 // (brp * (1 + tseg1 + tseg2)) == 250_000
    brp, tseg1, tseg2, _ = gs_usb.calc_bittiming(1_000_000, CANDLELIGHT_CONST)
    assert 48_000_000 // (brp * (1 + tseg1 + tseg2)) == 1_000_000
    with pytest.raises(DriverError):
        gs_usb.calc_bittiming(333_333, CANDLELIGHT_CONST)


def test_gs_usb_frame_round_trip():
    for frame in [CanFrame(0x123, b"\x01\x02"), CanFrame(0x18DAF110, bytes(8), is_extended=True),
                  CanFrame(0x7FF, is_remote=True, dlc=4)]:
        raw = gs_usb.pack_frame(frame, 0, gs_usb.ECHO_RX)
        assert len(raw) == 20
        echo, channel, parsed = gs_usb.unpack_frame(raw)
        assert echo == gs_usb.ECHO_RX and channel == 0 and parsed == frame
    _, _, tx = gs_usb.unpack_frame(gs_usb.pack_frame(CanFrame(0x1, b"\x00"), 0, 5))
    assert tx.direction is Direction.TX


class FakeGsUsb:
    def __init__(self):
        self.ctrl = []
        self.written = []
        self.incoming = []

    def ctrl_transfer(self, request_type, request, value, index, data_or_len, timeout=None):
        if request_type == gs_usb.REQ_IN:
            if request == gs_usb.BREQ_DEVICE_CONFIG:
                return bytes([0, 0, 0, 0]) + struct.pack("<II", 2, 1)  # one channel
            if request == gs_usb.BREQ_BT_CONST:
                return struct.pack("<10I", *CANDLELIGHT_CONST.__dict__.values())
        self.ctrl.append((request, value, bytes(data_or_len)))
        return len(data_or_len)

    def write(self, endpoint, data, timeout=None):
        self.written.append(bytes(data))
        self.incoming.append(bytes(data))  # the device echoes transmitted frames

    def read(self, endpoint, size, timeout=None):
        if not self.incoming:
            raise TimeoutError("timeout")
        return self.incoming.pop(0)


def test_gs_usb_driver_with_fake_device():
    dev = FakeGsUsb()
    bus = gs_usb.GsUsbDriver("0", ChannelConfig(bitrate=500_000, listen_only=True), _device=dev)
    bus.open()
    modes = [c for c in dev.ctrl if c[0] == gs_usb.BREQ_MODE]
    assert struct.unpack("<II", modes[-1][2]) == (gs_usb.MODE_START, gs_usb.FLAG_LISTEN_ONLY)
    timing = next(c for c in dev.ctrl if c[0] == gs_usb.BREQ_BITTIMING)
    assert struct.unpack("<5I", timing[2]) == (1, 12, 2, 2, 6)
    dev.incoming.append(gs_usb.pack_frame(CanFrame(0x321, b"\xaa"), 0, gs_usb.ECHO_RX))
    assert bus.recv(timeout=0.1) == CanFrame(0x321, b"\xaa")
    assert bus.recv(timeout=0.01) is None
    bus.close()
    bus = gs_usb.GsUsbDriver("0", ChannelConfig(bitrate=500_000), _device=dev)
    bus.open()
    bus.send(CanFrame(0x100, b"\x01"))
    assert bus.recv(timeout=0.01) is None  # TX echo is not reported unless receive_own_messages
    bus.close()


# -- GVRET --------------------------------------------------------------------------------------------
def device_frame(frame: CanFrame, bus: int = 0, ts: int = 1234) -> bytes:
    ident = frame.arbitration_id | (0x80000000 if frame.is_extended else 0)
    return bytes([0xF1, 0x00]) + struct.pack("<II", ts, ident) + bytes([(bus << 4) | len(frame.data)]) + \
        frame.data + b"\x00"


def test_gvret_parser_handles_noise_replies_and_partial_input():
    p = gvret.GvretParser()
    stream = b"hello\r\n" + bytes([0xF1, 0x09, 0xDE, 0xAD]) + device_frame(CanFrame(0x123, b"\x01\x02")) + \
        device_frame(CanFrame(0x18FEF100, bytes(8), is_extended=True), bus=1)
    out = p.feed(stream[:15]) + p.feed(stream[15:])
    assert [(b, f) for b, f in out] == [(0, CanFrame(0x123, b"\x01\x02")),
                                        (1, CanFrame(0x18FEF100, bytes(8), is_extended=True))]


def test_gvret_commands():
    assert gvret.encode_frame(CanFrame(0x123, b"\xab")) == bytes([0xF1, 0, 0x23, 0x01, 0, 0, 0, 1, 0xAB, 0])
    cmd = gvret.setup_command(0, 500_000, True)
    assert cmd[:2] == bytes([0xF1, 0x05]) and struct.unpack("<II", cmd[2:]) == (500_000 | 0xE0000000, 0)


class FakeGvretSerial:
    def __init__(self):
        self.written = bytearray()
        self.out = bytearray()

    @property
    def in_waiting(self):
        return len(self.out)

    def write(self, data):
        self.written.extend(data)
        if data[:2] == bytes([0xF1, 0x00]):  # echo transmitted frames back as received (device format)
            ident = struct.unpack_from("<I", data, 2)[0]
            length = data[7]
            frame = CanFrame(ident & 0x1FFFFFFF, bytes(data[8:8 + length]), is_extended=bool(ident & 0x80000000))
            self.out.extend(device_frame(frame, bus=data[6]))

    def read(self, n):
        chunk, self.out = bytes(self.out[:n]), self.out[n:]
        return chunk

    def close(self):
        pass


def test_gvret_driver_with_fake_device():
    port = FakeGvretSerial()
    bus = gvret.GvretDriver("COM9", ChannelConfig(bitrate=250_000), bus="1", _opener=lambda *a, **k: port)
    bus.open()
    assert port.written.startswith(gvret.ENABLE_BINARY)
    port.out.extend(device_frame(CanFrame(0x7E8, b"\x03\x41\x0d\x20"), bus=0))  # other bus: ignored
    frame = CanFrame(0x7DF, b"\x02\x01\x0d")
    bus.send(frame)
    assert bus.recv(timeout=0.2) == frame
    assert bus.recv(timeout=0.01) is None
    bus.close()


# -- ELM327 -------------------------------------------------------------------------------------------
def test_elm327_parse_line():
    assert parse_line("7E8 03 41 0D 32") == CanFrame(0x7E8, bytes([3, 0x41, 0x0D, 0x32]))
    assert parse_line("18DAF110 03 41 0D 32") == CanFrame(0x18DAF110, bytes([3, 0x41, 0x0D, 0x32]),
                                                         is_extended=True)
    for junk in ("OK", "SEARCHING...", "NO DATA", "BUFFER FULL", "", "STOPPED"):
        assert parse_line(junk) is None


class FakeElm:
    def __init__(self):
        self.out = bytearray(b"")
        self.commands = []
        self.monitoring = False

    @property
    def in_waiting(self):
        return len(self.out)

    def write(self, data):
        text = data.decode().strip()
        if self.monitoring:
            self.monitoring = False
            self.out.extend(b"STOPPED\r\r>")
            if not text:
                return
        self.commands.append(text)
        if text == "ATZ":
            self.out.extend(b"\r\rELM327 v1.5\r\r>")
        elif text == "ATMA":
            self.monitoring = True
            self.out.extend(b"7E8 03 41 0D 32\r")
        elif text.startswith("AT"):
            self.out.extend(b"OK\r\r>")
        else:  # a request: answer like an ECU
            self.out.extend(b"7E8 03 41 0D 33\r\r>")

    def read(self, n):
        chunk, self.out = bytes(self.out[:n]), self.out[n:]
        return chunk

    def close(self):
        pass


def test_elm327_driver_with_fake_dongle():
    elm = FakeElm()
    bus = Elm327Driver("COM5", ChannelConfig(bitrate=500_000), _opener=lambda *a, **k: elm)
    bus.open()
    assert {"ATE0", "ATH1", "ATS1", "ATCAF0", "ATSP6"} <= set(elm.commands)
    assert bus.recv(timeout=0.5) == CanFrame(0x7E8, bytes([3, 0x41, 0x0D, 0x32]))
    bus.send(CanFrame(0x7DF, bytes([2, 1, 0x0D])))
    assert "ATSH7DF" in elm.commands and "02010D" in elm.commands
    assert bus.recv(timeout=0.5) == CanFrame(0x7E8, bytes([3, 0x41, 0x0D, 0x33]))
    with pytest.raises(DriverError):
        bus.send(CanFrame(0x18DB33F1, b"\x01", is_extended=True))
    bus.close()
    with pytest.raises(DriverError):
        Elm327Driver("COM5", ChannelConfig(bitrate=125_000), _opener=lambda *a, **k: FakeElm()).open()
