"""Driver registry and URI-based opening.

    open_bus("slcan://COM5?bitrate=500000")          # CANable (slcan firmware), USBtin, ...
    open_bus("gs_usb://0?bitrate=500000")            # CANable / candleLight (candleLight firmware)
    open_bus("gvret://COM7?bitrate=500000")          # Macchina M2, ESP32RET
    open_bus("elm327://COM6?bitrate=500000")         # ELM327 / STN OBD dongles
    open_bus("socketcan://can0")
    open_bus("python-can://pcan:PCAN_USBBUS1?bitrate=250000")
    open_bus("virtual://demo")

Third-party packages can add drivers through the ``canscope.drivers`` entry-point group, pointing to a
CanDriver subclass.
"""

from __future__ import annotations

import logging
from importlib.metadata import entry_points
from urllib.parse import parse_qsl, unquote, urlsplit

from .base import CanDriver, Capability, ChannelConfig, DeviceInfo, DriverError
from .elm327 import Elm327Driver
from .gs_usb import GsUsbDriver
from .gvret import GvretDriver
from .python_can import PythonCanDriver
from .slcan import SlcanDriver
from .socketcan import SocketCanDriver
from .virtual import VirtualDriver

log = logging.getLogger(__name__)

_registry: dict[str, type[CanDriver]] = {}

__all__ = [
    "CanDriver", "Capability", "ChannelConfig", "DeviceInfo", "DriverError",
    "register_driver", "drivers", "get_driver", "open_bus", "parse_uri", "detect_devices",
]


def register_driver(cls: type[CanDriver]) -> type[CanDriver]:
    """Adds a backend (usable as a class decorator)."""
    if not getattr(cls, "name", None):
        raise ValueError("driver class needs a `name`")
    _registry[cls.name] = cls
    return cls


for _builtin in (SlcanDriver, GsUsbDriver, GvretDriver, Elm327Driver, SocketCanDriver, PythonCanDriver, VirtualDriver):
    register_driver(_builtin)


def _load_plugins() -> None:
    try:
        for ep in entry_points(group="canscope.drivers"):
            try:
                register_driver(ep.load())
            except Exception as exc:  # noqa: BLE001 - a broken plugin must not break the app
                log.warning("driver plugin %s failed to load: %s", ep.name, exc)
    except Exception:  # noqa: BLE001
        pass


_load_plugins()


def drivers() -> dict[str, type[CanDriver]]:
    return dict(_registry)


def get_driver(name: str) -> type[CanDriver]:
    try:
        return _registry[name]
    except KeyError:
        raise DriverError(f"unknown driver {name!r}; available: {', '.join(sorted(_registry))}") from None


_CONFIG_KEYS = {"bitrate", "data_bitrate", "fd", "listen_only", "receive_own_messages"}


def parse_uri(uri: str) -> tuple[type[CanDriver], str, ChannelConfig, dict[str, str]]:
    """'driver://channel?bitrate=500000&fd=1&listen_only=1&other=x' -> (driver class, channel, config, options)."""
    parts = urlsplit(uri)
    if not parts.scheme:
        raise DriverError(f"missing driver in {uri!r} (expected e.g. slcan://COM5)")
    driver = get_driver(parts.scheme)
    channel = unquote(parts.netloc + parts.path)
    query = dict(parse_qsl(parts.query))
    truthy = ("1", "true", "yes", "on")
    config = ChannelConfig(
        bitrate=int(query.get("bitrate", 500_000)),
        data_bitrate=int(query["data_bitrate"]) if "data_bitrate" in query else None,
        fd=query.get("fd", "0").lower() in truthy,
        listen_only=query.get("listen_only", "0").lower() in truthy,
        receive_own_messages=query.get("receive_own_messages", "0").lower() in truthy,
    )
    options = {k: v for k, v in query.items() if k not in _CONFIG_KEYS}
    return driver, channel, config, options


def open_bus(uri: str) -> CanDriver:
    """Creates and opens a driver from a URI."""
    driver_cls, channel, config, options = parse_uri(uri)
    bus = driver_cls(channel, config, **options)
    bus.open()
    return bus


def detect_devices() -> list[DeviceInfo]:
    """Asks every available driver which hardware it can see right now."""
    found: list[DeviceInfo] = []
    for cls in _registry.values():
        if not cls.is_available()[0]:
            continue
        try:
            found.extend(cls.detect())
        except Exception as exc:  # noqa: BLE001
            log.debug("detect failed for %s: %s", cls.name, exc)
    return found
