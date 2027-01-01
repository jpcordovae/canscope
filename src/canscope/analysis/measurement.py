"""The measurement: one source (hardware online, or a log file offline) feeding history, statistics,
logging and the views. GUI-independent, so it can be tested and scripted.

Data flow (matches the UI spec):  source -> [history, statistics, logging]   views apply the frame filter.
A reader thread pulls frames from the driver into a queue; ``poll()`` is called from the UI loop.
"""

from __future__ import annotations

import queue
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

from ..drivers import DriverError, open_bus
from ..drivers.base import CanDriver
from ..frame import CanFrame, Direction
from ..logfile import format_frame, read_log
from ..stats import BusStatistics
from .filters import FrameFilter
from .transmit import TransmitList, TxEntry


def compose_uri(base: str, bitrate: int | None = None, listen_only: bool | None = None) -> str:
    """Adds/overrides the bit rate and listen-only options of a device URI."""
    head, _, query_text = base.strip().partition("?")
    query = dict(parse_qsl(query_text))
    if bitrate is not None:
        query["bitrate"] = str(bitrate)
    if listen_only is not None:
        if listen_only:
            query["listen_only"] = "1"
        else:
            query.pop("listen_only", None)
    return f"{head}?{urlencode(query)}" if query else head


class Measurement:
    def __init__(self, history: int = 200_000) -> None:
        self.bus: CanDriver | None = None
        self.uri = ""
        self.offline_source: str | None = None
        self.history: deque[CanFrame] = deque(maxlen=history)
        self.appended = 0  # total frames ever added (lets views find new frames)
        self.stats = BusStatistics()
        self.filter = FrameFilter()
        self.transmit = TransmitList()
        self.console: deque[tuple[float, str, str]] = deque(maxlen=2000)  # (time, level, text)
        self.start_time: float | None = None
        self.dropped = 0
        self.log_path: Path | None = None
        self.logged = 0
        self._log = None
        self._queue: queue.Queue[CanFrame] = queue.Queue(maxsize=200_000)
        self._stop = threading.Event()
        self._reader: threading.Thread | None = None
        self._listeners: list[Callable[[list[CanFrame]], None]] = []

    # -- console --------------------------------------------------------------------------------
    def info(self, text: str) -> None:
        self.console.append((time.time(), "info", text))

    def error(self, text: str) -> None:
        self.console.append((time.time(), "error", text))

    def subscribe(self, callback: Callable[[list[CanFrame]], None]) -> None:
        """`callback(frames)` is called from ``poll()`` with every new batch."""
        self._listeners.append(callback)

    # -- online ----------------------------------------------------------------------------------
    @property
    def online(self) -> bool:
        return self.bus is not None and self.bus.is_open

    def connect(self, uri: str) -> bool:
        self.disconnect()
        try:
            bus = open_bus(uri)
        except (DriverError, ValueError) as exc:
            self.error(f"connect {uri}: {exc}")
            return False
        self.clear()
        self.bus, self.uri, self.offline_source = bus, uri, None
        self.stats.bitrate = bus.config.bitrate
        self.start_time = time.time()
        self._stop.clear()
        self._reader = threading.Thread(target=self._read_loop, name="canscope-reader", daemon=True)
        self._reader.start()
        mode = " (listen-only)" if bus.config.listen_only else ""
        self.info(f"measurement started on {uri}{mode}")
        return True

    def disconnect(self) -> None:
        if self.bus is None:
            return
        self._stop.set()
        if self._reader is not None:
            self._reader.join(timeout=1.0)
        self.poll()  # drain what the reader already queued
        try:
            self.bus.close()
        except Exception as exc:  # noqa: BLE001
            self.error(f"close: {exc}")
        self.info(f"measurement stopped ({self.stats.total_frames} frames)")
        self.bus = None
        for entry in self.transmit.entries:
            entry.enabled = False

    def _read_loop(self) -> None:
        bus = self.bus
        while not self._stop.is_set() and bus is not None:
            try:
                frame = bus.recv(timeout=0.05)
            except DriverError as exc:
                self.error(f"receive: {exc}")
                return
            except Exception as exc:  # noqa: BLE001 - hardware went away, port closed, ...
                self.error(f"receive failed: {exc}")
                return
            if frame is None:
                continue
            try:
                self._queue.put_nowait(frame)
            except queue.Full:
                self.dropped += 1

    # -- offline -------------------------------------------------------------------------------
    def load_log(self, path: str | Path) -> int:
        """Offline analysis: replaces the measurement with the frames of a candump log."""
        self.disconnect()
        try:
            frames = list(read_log(path))
        except (OSError, ValueError) as exc:
            self.error(f"open {path}: {exc}")
            return 0
        self.clear()
        self.offline_source = str(path)
        self.start_time = frames[0].timestamp if frames else time.time()
        self._add(frames)
        self.info(f"offline: loaded {len(frames)} frames from {path}")
        return len(frames)

    # -- per UI frame ---------------------------------------------------------------------------
    def poll(self, max_frames: int = 20_000) -> int:
        """Moves received frames into the measurement and services cyclic transmissions."""
        batch: list[CanFrame] = []
        try:
            while len(batch) < max_frames:
                batch.append(self._queue.get_nowait())
        except queue.Empty:
            pass
        if self.online:
            for entry in self.transmit.due():
                tx = self._transmit(entry)
                if tx is not None:
                    batch.append(tx)
        if batch:
            self._add(batch)
        return len(batch)

    def _add(self, frames: list[CanFrame]) -> None:
        self.history.extend(frames)
        self.appended += len(frames)
        for frame in frames:
            self.stats.add(frame)
        if self._log is not None:
            self._log.writelines(format_frame(f) + "\n" for f in frames)
            self.logged += len(frames)
        for callback in self._listeners:
            callback(frames)

    def send_frame(self, frame: CanFrame) -> bool:
        """Transmits one frame (diagnostics, flow control) and records it in the measurement as Tx."""
        if not self.online:
            self.error("not connected")
            return False
        try:
            self.bus.send(frame)
        except (DriverError, ValueError) as exc:
            self.error(f"send 0x{frame.arbitration_id:X}: {exc}")
            return False
        self._add([replace(frame, timestamp=time.time(), channel=self.bus.channel, direction=Direction.TX)])
        return True

    def send(self, entry: TxEntry) -> bool:
        tx = self._transmit(entry)
        if tx is not None:
            self._add([tx])
        return tx is not None

    def _transmit(self, entry: TxEntry) -> CanFrame | None:
        if not self.online:
            self.error("not connected")
            return None
        try:
            frame = entry.frame()
            self.bus.send(frame)
        except (DriverError, ValueError) as exc:
            entry.enabled = False
            self.error(f"send 0x{entry.arbitration_id:X}: {exc}")
            return None
        entry.sent += 1
        return replace(frame, timestamp=time.time(), channel=self.bus.channel, direction=Direction.TX)

    # -- logging --------------------------------------------------------------------------------
    def start_logging(self, path: str | Path) -> bool:
        self.stop_logging()
        try:
            self._log = open(path, "w", encoding="ascii")
        except OSError as exc:
            self.error(f"logging: {exc}")
            return False
        self.log_path, self.logged = Path(path), 0
        self.info(f"logging to {path}")
        return True

    def stop_logging(self) -> None:
        if self._log is not None:
            self._log.close()
            self._log = None
            self.info(f"logging stopped: {self.logged} frames in {self.log_path}")

    # -- misc -----------------------------------------------------------------------------------
    def clear(self) -> None:
        self.history.clear()
        self.stats.reset()
        self.dropped = 0
        if self.online:
            self.start_time = time.time()
        for callback in self._listeners:
            callback([])

    def elapsed(self) -> float:
        if self.start_time is None:
            return 0.0
        if self.offline_source and self.history:
            return self.history[-1].timestamp - self.start_time
        return time.time() - self.start_time

    def close(self) -> None:
        self.disconnect()
        self.stop_logging()
