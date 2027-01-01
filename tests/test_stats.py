import pytest

from canscope.frame import CanFrame
from canscope.stats import BusStatistics, frame_bits


def test_frame_bits():
    assert frame_bits(CanFrame(0x1, bytes(8))) == int((47 + 64) * 1.2)
    assert frame_bits(CanFrame(0x1, bytes(8), is_extended=True)) == int((67 + 64) * 1.2)


def test_per_id_period_and_changes():
    stats = BusStatistics()
    for i in range(5):
        stats.add(CanFrame(0x100, bytes([i, 7]), timestamp=1.0 + i * 0.1))
    entry = stats.by_id[(0x100, False)]
    assert entry.count == 5
    assert entry.period_ms == pytest.approx(100.0, rel=1e-6)
    assert entry.changed_bytes == 0b01  # only byte 0 changes


def test_bus_load_and_rate():
    stats = BusStatistics(bitrate=125_000, window_s=1.0)
    for i in range(100):
        stats.add(CanFrame(0x200, bytes(8), timestamp=10.0 + i * 0.01))
    now = 10.0 + 99 * 0.01
    assert stats.frames_per_second(now) == pytest.approx(100, abs=1)
    expected = 100 * frame_bits(CanFrame(0x200, bytes(8))) / 125_000
    assert stats.bus_load(now) == pytest.approx(expected, rel=0.02)


def test_error_frames_counted_separately():
    stats = BusStatistics()
    stats.add(CanFrame(0x0, b"", is_error=True))
    assert stats.error_frames == 1 and not stats.by_id
