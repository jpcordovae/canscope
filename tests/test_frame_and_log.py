import io

import pytest

from canscope.frame import CanFrame, dlc_to_len, len_to_dlc
from canscope.logfile import format_frame, parse_line, read_log, write_log


def test_frame_defaults_dlc_and_validates():
    f = CanFrame(0x123, b"\x01\x02")
    assert f.dlc == 2 and not f.is_extended
    with pytest.raises(ValueError):
        CanFrame(0x800, b"")  # standard id too large
    with pytest.raises(ValueError):
        CanFrame(0x1, bytes(9))
    with pytest.raises(ValueError):
        CanFrame(0x1, b"\x01", is_remote=True)
    with pytest.raises(ValueError):
        CanFrame(0x1, bytes(9), is_fd=True)  # 9 is not a valid FD length


def test_fd_dlc_mapping():
    assert len_to_dlc(12) == 9 and dlc_to_len(15) == 64
    f = CanFrame(0x10, bytes(64), is_fd=True)
    assert f.dlc == 15


@pytest.mark.parametrize(
    "frame",
    [
        CanFrame(0x123, b"\xde\xad\xbe\xef", timestamp=1.5, channel="can0"),
        CanFrame(0x12345678, b"\x01\x02", is_extended=True, timestamp=2.0, channel="can1"),
        CanFrame(0x7FF, is_remote=True, dlc=4, timestamp=3.25, channel="can0"),
        CanFrame(0x100, bytes(range(12)), is_fd=True, bitrate_switch=True, timestamp=4.0, channel="can0"),
        CanFrame(0x101, b"", timestamp=5.0, channel="vcan0"),
    ],
)
def test_candump_log_round_trip(frame):
    parsed = parse_line(format_frame(frame))
    assert parsed == frame
    assert parsed.timestamp == pytest.approx(frame.timestamp)
    assert parsed.channel == frame.channel


def test_read_and_write_log_streams():
    frames = [CanFrame(i, bytes([i]), timestamp=float(i), channel="can0") for i in range(1, 6)]
    buf = io.StringIO()
    assert write_log(frames, buf) == 5
    buf.seek(0)
    assert list(read_log(buf)) == frames


def test_parse_ignores_garbage():
    assert parse_line("hello") is None
    assert parse_line("(1.0) can0 ZZZ#00") is None
