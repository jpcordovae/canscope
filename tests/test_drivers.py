import os
import sys

import pytest

from canscope.drivers import (
    ChannelConfig,
    DriverError,
    detect_devices,
    drivers,
    get_driver,
    open_bus,
    parse_uri,
    register_driver,
)
from canscope.drivers.base import CanDriver, Capability
from canscope.drivers.socketcan import SocketCanDriver, pack_frame, unpack_frame
from canscope.frame import CanFrame, Direction


def test_builtin_drivers_registered():
    assert {"slcan", "socketcan", "python-can", "virtual"} <= set(drivers())


def test_parse_uri():
    cls, channel, config, options = parse_uri("slcan://COM5?bitrate=250000&listen_only=1&ttybaudrate=921600")
    assert cls.name == "slcan" and channel == "COM5"
    assert config == ChannelConfig(bitrate=250_000, listen_only=True)
    assert options == {"ttybaudrate": "921600"}
    _, channel, _, _ = parse_uri("slcan:///dev/ttyACM0")
    assert channel == "/dev/ttyACM0"
    _, channel, config, _ = parse_uri("python-can://pcan:PCAN_USBBUS1?fd=1&data_bitrate=2000000")
    assert channel == "pcan:PCAN_USBBUS1" and config.fd and config.data_bitrate == 2_000_000


def test_unknown_driver_and_missing_scheme():
    with pytest.raises(DriverError):
        parse_uri("nope://x")
    with pytest.raises(DriverError):
        parse_uri("COM5")


def test_virtual_bus_delivers_between_nodes():
    a = open_bus("virtual://t1")
    b = open_bus("virtual://t1?receive_own_messages=1")
    try:
        frame = CanFrame(0x100, b"\x01")
        a.send(frame)
        got = b.recv(timeout=1)
        assert got == frame and got.direction is Direction.RX
        assert a.recv(timeout=0) is None  # no echo unless receive_own_messages
        b.send(CanFrame(0x200))
        assert b.recv(timeout=1).direction is Direction.TX
        assert a.recv(timeout=1) == CanFrame(0x200)
    finally:
        a.close()
        b.close()


def test_listen_only_blocks_transmit():
    bus = open_bus("virtual://t2?listen_only=1")
    try:
        with pytest.raises(DriverError):
            bus.send(CanFrame(0x1))
    finally:
        bus.close()


def test_send_when_closed_raises():
    bus = get_driver("virtual")("t3")
    with pytest.raises(DriverError):
        bus.send(CanFrame(0x1))


def test_capability_checks_on_open():
    class Minimal(CanDriver):
        name = "minimal-test"
        capabilities = Capability.NONE

        def _open_impl(self): ...
        def _close_impl(self): ...
        def _send_impl(self, frame): ...
        def _recv_impl(self, timeout): return None

    register_driver(Minimal)
    with pytest.raises(DriverError):
        open_bus("minimal-test://x?fd=1")
    with pytest.raises(DriverError):
        open_bus("minimal-test://x?listen_only=1")
    open_bus("minimal-test://x").close()


@pytest.mark.parametrize(
    "frame",
    [
        CanFrame(0x123, b"\x01\x02\x03"),
        CanFrame(0x1ABCDEF0, bytes(8), is_extended=True),
        CanFrame(0x7FF, is_remote=True, dlc=3),
        CanFrame(0x55, bytes(range(48)), is_fd=True, bitrate_switch=True),
    ],
)
def test_socketcan_struct_round_trip(frame):
    assert unpack_frame(pack_frame(frame)) == frame


def test_detect_devices_never_raises():
    assert isinstance(detect_devices(), list)


@pytest.mark.skipif(sys.platform != "linux" or not os.environ.get("CANSCOPE_VCAN"),
                    reason="set CANSCOPE_VCAN=vcan0 on Linux to run")
def test_socketcan_over_vcan():
    iface = os.environ["CANSCOPE_VCAN"]
    a = SocketCanDriver(iface)
    b = SocketCanDriver(iface)
    a.open()
    b.open()
    try:
        frame = CanFrame(0x321, b"\xca\xfe")
        a.send(frame)
        assert b.recv(timeout=1) == frame
    finally:
        a.close()
        b.close()


def test_python_can_bridge_with_its_virtual_interface():
    pytest.importorskip("can")
    a = open_bus("python-can://virtual:bridge-test")
    b = open_bus("python-can://virtual:bridge-test")
    try:
        frame = CanFrame(0x18FEF100, bytes(range(8)), is_extended=True)
        a.send(frame)
        got = b.recv(timeout=1)
        assert got == frame
    finally:
        a.close()
        b.close()
