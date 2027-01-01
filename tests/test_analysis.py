import time

import pytest

from canscope.analysis import ByteSignal, FrameFilter, Measurement, TxEntry, compose_uri, parse_id_ranges
from canscope.analysis.demo import DemoNetwork
from canscope.analysis.transmit import TransmitList
from canscope.frame import CanFrame, Direction
from canscope.logfile import write_log


def test_parse_id_ranges():
    assert parse_id_ranges("100-1FF, 7e8;18FEF100") == [(0x100, 0x1FF), (0x7E8, 0x7E8), (0x18FEF100, 0x18FEF100)]
    assert parse_id_ranges("  ") == []
    with pytest.raises(ValueError):
        parse_id_ranges("200-100")
    with pytest.raises(ValueError):
        parse_id_ranges("xyz")


def test_filter_pass_stop_and_directions():
    rx = CanFrame(0x150, b"\x01")
    tx = CanFrame(0x300, b"\x01", direction=Direction.TX)
    err = CanFrame(0, is_error=True)
    f = FrameFilter(mode="pass", ranges=[(0x100, 0x1FF)])
    assert f.matches(rx) and not f.matches(tx) and f.matches(err)
    f = FrameFilter(mode="stop", ranges=[(0x100, 0x1FF)], show_errors=False)
    assert not f.matches(rx) and f.matches(tx) and not f.matches(err)
    assert not FrameFilter(show_tx=False).matches(tx)


def test_byte_signal_decoding():
    frame = CanFrame(0x0CF00400, bytes([0, 0, 0, 0x40, 0x38, 0, 0, 0]), is_extended=True)
    rpm = ByteSignal("rpm", 0x0CF00400, start_byte=3, length=2, byte_order="little", scale=0.125, is_extended=True)
    assert rpm.decode(frame) == pytest.approx(0x3840 * 0.125)
    assert ByteSignal("s", 0x0CF00400 & 0x7FF, 0, 1).decode(frame) is None  # standard vs extended
    temp = ByteSignal("t", 0x10, 0, 1, signed=True, offset=-1)
    assert temp.decode(CanFrame(0x10, b"\xff")) == -2
    assert ByteSignal("x", 0x10, 6, 2).decode(CanFrame(0x10, b"\x00")) is None  # frame too short
    with pytest.raises(ValueError):
        ByteSignal("bad", 0x10, length=3)


def test_transmit_list_cadence():
    tl = TransmitList()
    e = tl.add(TxEntry(0x100, b"\x01", cycle_ms=100, enabled=True))
    tl.add(TxEntry(0x200, b"\x02"))  # manual only
    assert tl.due(10.0) == [e]
    assert tl.due(10.05) == []
    assert tl.due(10.1) == [e]
    assert tl.due(15.0) == [e]  # fell far behind: resync, no burst
    assert tl.due(15.01) == []
    tl.remove(e.uid)
    assert tl.get(e.uid) is None
    with pytest.raises(ValueError):
        tl.add(TxEntry(0x900, b""))  # invalid standard id


def test_compose_uri():
    assert compose_uri("slcan://COM5", 250000, True) == "slcan://COM5?bitrate=250000&listen_only=1"
    assert compose_uri("slcan://COM5?bitrate=125000&ttybaudrate=9600", 500000, False) == (
        "slcan://COM5?bitrate=500000&ttybaudrate=9600")
    assert compose_uri("slcan:///dev/ttyACM0", 500000) == "slcan:///dev/ttyACM0?bitrate=500000"


def _wait_for(m: Measurement, predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        m.poll()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_measurement_online_with_demo_network(tmp_path):
    demo = DemoNetwork("pytest-demo")
    demo.start()
    m = Measurement()
    try:
        assert m.connect("virtual://pytest-demo?bitrate=500000")
        assert m.start_logging(tmp_path / "trace.log")
        assert _wait_for(m, lambda: len(m.stats.by_id) >= 5)
        assert 0 < m.stats.bus_load(time.time()) < 1
        ids = {key[0] for key in m.stats.by_id}
        assert {0x0C0, 0x1A0, 0x0CF00400} <= ids
        entry = TxEntry(0x555, b"\xaa", cycle_ms=10, enabled=True)
        m.transmit.add(entry)
        assert _wait_for(m, lambda: entry.sent >= 3)
        assert any(f.arbitration_id == 0x555 and f.direction is Direction.TX for f in m.history)
        assert m.send(TxEntry(0x556, b"\x01"))
    finally:
        m.close()
        demo.stop()
    assert not m.online and not entry.enabled
    assert m.logged > 0 and (tmp_path / "trace.log").stat().st_size > 0


def test_measurement_offline_log(tmp_path):
    path = tmp_path / "in.log"
    frames = [CanFrame(0x100 + (i % 3), bytes([i % 256]), timestamp=100.0 + i * 0.01, channel="can0")
              for i in range(300)]
    write_log(frames, path)
    m = Measurement()
    batches = []
    m.subscribe(batches.append)
    assert m.load_log(path) == 300
    assert m.offline_source == str(path) and len(m.history) == 300
    assert m.stats.by_id[(0x100, False)].period_ms == pytest.approx(30.0, rel=1e-3)
    assert m.stats.peak_load > 0
    assert m.elapsed() == pytest.approx(2.99)
    assert sum(len(b) for b in batches) == 300
    m.clear()
    assert not m.history and m.stats.total_frames == 0


def test_measurement_connect_failure_is_reported():
    m = Measurement()
    assert not m.connect("nope://x")
    assert m.console[-1][1] == "error"
    assert not m.send(TxEntry(0x1))
