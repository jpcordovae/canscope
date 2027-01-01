"""canscope: hardware-independent CAN bus analysis and debugging."""

from .drivers import ChannelConfig, DriverError, detect_devices, drivers, open_bus, register_driver
from .frame import CanFrame, Direction

__version__ = "0.4.0"

__all__ = [
    "CanFrame", "Direction", "ChannelConfig", "DriverError",
    "open_bus", "drivers", "register_driver", "detect_devices", "__version__",
]
