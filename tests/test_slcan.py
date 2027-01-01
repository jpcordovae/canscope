import serial

from canscope.drivers.base import ChannelConfig
from canscope.drivers.slcan import SlcanDriver, decode_frame, encode_frame
from canscope.frame import CanFrame


def test_encode_classic_and_extended():
    assert encode_frame(CanFrame(0x123, b"\x11\x22")) == "t12321122"
    assert encode_frame(CanFrame(0x1ABCDEF0, b"\x01", is_extended=True)) == "T1ABCDEF0101"
    assert encode_frame(CanFrame(0x7FF, is_remote=True, dlc=8)) == "r7FF8"
    assert encode_frame(CanFrame(0x12345678, is_extended=True, is_remote=True, dlc=0)) == "R123456780"


def test_encode_fd_uses_dlc_codes():
    frame = CanFrame(0x100, bytes(12), is_fd=True, bitrate_switch=True)
    assert encode_frame(frame) == "b1009" + "00" * 12
    assert encode_frame(CanFrame(0x100, bytes(8), is_fd=True)).startswith("d1008")


def test_decode_round_trip():
    for frame in [
        CanFrame(0x123, b"\xaa\xbb\xcc"),
        CanFrame(0x1FFFFFFF, bytes(8), is_extended=True),
        CanFrame(0x001, is_remote=True, dlc=2),
        CanFrame(0x7A0, bytes(range(32)), is_fd=True),
        CanFrame(0x7A0, bytes(range(64)), is_fd=True, is_extended=False, bitrate_switch=True),
    ]:
        assert decode_frame(encode_frame(frame)) == frame


def test_decode_ignores_acks_and_junk():
    for line in ["", "z", "Z", "V1013", "S6", "t12", "tXYZ0", "t1232AA"]:
        assert decode_frame(line) is None


def test_decode_with_timestamp():
    frame = decode_frame("t1231AA1F40", timestamps=True)  # 0x1F40 = 8000 ms
    assert frame is not None and frame.data == b"\xaa"
    assert abs((frame.timestamp % 60) - 8.0) < 1e-6


class _LoopOpener:
    """pyserial loop:// echoes what we write, so every frame we send comes back as received."""

    def __init__(self):
        self.port = None

    def __call__(self, url, **kwargs):
        self.port = serial.serial_for_url("loop://", **kwargs)
        return self.port


def test_driver_over_loopback_skips_command_echo():
    opener = _LoopOpener()
    bus = SlcanDriver("loop", ChannelConfig(bitrate=250_000), _opener=opener)
    bus.open()
    try:
        # simulate the adapter: an OK ack, an error bell, a junk line, then a real frame
        opener.port.write(b"\r\a garbage\rt12320102\r")
        frame = bus.recv(timeout=1.0)
        assert frame == CanFrame(0x123, b"\x01\x02")
        sent = CanFrame(0x18FEF100, bytes(range(8)), is_extended=True)
        bus.send(sent)
        assert bus.recv(timeout=1.0) == sent
        assert bus.recv(timeout=0.05) is None
    finally:
        bus.close()
    assert not bus.is_open


def test_driver_rejects_unsupported_bitrate():
    import pytest

    from canscope.drivers.base import DriverError

    with pytest.raises(DriverError):
        SlcanDriver("loop", ChannelConfig(bitrate=333_333), _opener=_LoopOpener()).open()
