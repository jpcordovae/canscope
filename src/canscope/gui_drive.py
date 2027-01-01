"""Drive tab: GPS / IMU from an Android phone (Sensor Logger) or an NMEA GPS, live track, speed and acceleration,
recording next to the CAN log, and trip analysis combined with the OBD-II data of the measurement."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

import dearpygui.dearpygui as dpg

from .gui_style import button, caption, divider
from .obd import PIDS, PidSignal
from .sensors import NmeaSource, PhoneReceiver, SensorHub, local_addresses
from .trip import TripReport, analyze_trip

if TYPE_CHECKING:
    from .gui import AnalyzerApp

COLOR_DIM = (150, 150, 150, 255)
COLOR_OK = (120, 220, 120, 255)
SEVERITY_COLORS = {"fault": (255, 95, 95, 255), "warning": (255, 210, 80, 255), "info": (120, 220, 120, 255)}
G = 9.80665
HOWTO = (
    "1. Phone and computer on the same Wi-Fi (or the computer on the phone's hotspot).\n"
    "2. Install Sensor Logger on Android. In its settings open Data Streaming, enable HTTP Push and set the URL "
    "shown above.\n"
    "3. Enable Location, Accelerometer and Gyroscope, then start recording in the app.\n"
    "4. Mount the phone firmly. Press Record here to save CAN + GPS + IMU together. Analyze trip works on the "
    "current measurement, or on an opened log that has its .sensors.jsonl file next to it.\n"
    "Windows may ask to allow Python through the firewall the first time the receiver starts."
)


def _limits(axis: str, values: list[float]) -> None:
    """Overview plots: show all the data (padded); recomputed on every refresh."""
    if not values:
        return
    lo, hi = min(values), max(values)
    pad = (hi - lo) * 0.05 or 1e-4
    dpg.set_axis_limits(axis, lo - pad, hi + pad)


def sidecar_path(log_path) -> Path:
    p = Path(log_path)
    return p.with_name(p.stem + ".sensors.jsonl")


class DrivePanel:
    IMU_WINDOW_S = 120.0

    def __init__(self, app: AnalyzerApp) -> None:
        self.app = app
        self.hub = SensorHub()
        self.phone: PhoneReceiver | None = None
        self.nmea: NmeaSource | None = None

    def build(self) -> None:
        with dpg.group(horizontal=True):
            caption("Phone (Sensor Logger)")
            dpg.add_input_int(tag="phone_port", default_value=8000, width=90, step=0, label="port")
            dpg.add_button(label="Start receiver", tag="btn_phone", callback=self.toggle_phone)
            dpg.add_text("", tag="phone_url", color=COLOR_DIM)
        with dpg.group(horizontal=True):
            caption("GPS (NMEA)           ")
            dpg.add_input_text(tag="nmea_url", width=280, hint="tcp://192.168.1.20:50000, udp://:10110 or COM8")
            dpg.add_button(label="Connect GPS", tag="btn_nmea", callback=self.toggle_nmea)
            divider()
            button("Analyze trip", self.analyze, "primary")
        dpg.add_text("", tag="drive_status", wrap=0)
        with dpg.collapsing_header(label="How to connect an Android phone", default_open=False):
            dpg.add_text(HOWTO, wrap=0, color=COLOR_DIM)
        with dpg.group(horizontal=True):
            with dpg.plot(label="Track", width=420, height=330, equal_aspects=True, tag="track_plot"):
                dpg.add_plot_axis(dpg.mvXAxis, label="longitude", tag="track_x")
                with dpg.plot_axis(dpg.mvYAxis, label="latitude", tag="track_y"):
                    dpg.add_line_series([], [], label="route", tag="track_series")
                    dpg.add_scatter_series([], [], label="now", tag="track_now")
                    dpg.add_scatter_series([], [], label="events", tag="track_events")
            with dpg.group():
                with dpg.plot(label="Speed", width=-1, height=160, tag="speed_plot"):
                    dpg.add_plot_legend()
                    dpg.add_plot_axis(dpg.mvXAxis, label="time (s)", tag="speed_x")
                    with dpg.plot_axis(dpg.mvYAxis, label="km/h", tag="speed_y"):
                        dpg.add_line_series([], [], label="GPS", tag="speed_gps")
                        dpg.add_line_series([], [], label="OBD", tag="speed_obd")
                with dpg.plot(label="Acceleration (phone, without gravity)", width=-1, height=165, tag="acc_plot"):
                    dpg.add_plot_axis(dpg.mvXAxis, label="time (s)", tag="acc_x")
                    with dpg.plot_axis(dpg.mvYAxis, label="g", tag="acc_y"):
                        dpg.add_line_series([], [], label="|a|", tag="acc_series")
        with dpg.group(horizontal=True):
            with dpg.table(tag="trip_table", header_row=True, row_background=True, borders_innerV=True,
                           policy=dpg.mvTable_SizingFixedFit, width=420, height=-1, scrollY=True):
                dpg.add_table_column(label="Trip", width_fixed=True, init_width_or_weight=210)
                dpg.add_table_column(label="Value", width_stretch=True)
            with dpg.child_window(border=False):
                caption("Findings and events")
                dpg.add_group(tag="trip_findings")

    # -- sources --------------------------------------------------------------------------------
    def toggle_phone(self) -> None:
        if self.phone is not None and self.phone.running:
            self.phone.stop()
            self.phone = None
            dpg.configure_item("btn_phone", label="Start receiver")
            dpg.set_value("phone_url", "")
            return
        self.phone = PhoneReceiver(self.hub, int(dpg.get_value("phone_port")))
        try:
            self.phone.start()
        except OSError as exc:
            self.app.m.error(f"phone receiver: {exc}")
            self.phone = None
            return
        urls = [f"http://{ip}:{self.phone.port}/data" for ip in local_addresses()] or \
            [f"http://<this computer>:{self.phone.port}/data"]
        dpg.set_value("phone_url", "URL for Sensor Logger: " + "  or  ".join(urls))
        dpg.configure_item("btn_phone", label="Stop receiver")
        self.app.m.info(f"phone receiver listening on port {self.phone.port}")

    def toggle_nmea(self) -> None:
        if self.nmea is not None and self.nmea.running:
            self.nmea.stop()
            self.nmea = None
            dpg.configure_item("btn_nmea", label="Connect GPS")
            return
        url = (dpg.get_value("nmea_url") or "").strip()
        if not url:
            self.app.m.error("GPS: enter tcp://host:port, udp://:port or a serial port")
            return
        self.nmea = NmeaSource(self.hub, url)
        self.nmea.start()
        dpg.configure_item("btn_nmea", label="Disconnect GPS")
        self.app.m.info(f"GPS: reading NMEA from {url}")

    # -- recording / offline -------------------------------------------------------------------
    def on_logging(self, started: bool, log_path) -> None:
        if started and log_path is not None:
            path = sidecar_path(log_path)
            self.hub.start_recording(path)
            self.app.m.info(f"GPS/IMU logged to {path.name}")
        else:
            self.hub.stop_recording()

    def load_sidecar(self, log_path) -> None:
        path = sidecar_path(log_path)
        self.hub.clear()
        if path.is_file():
            n = self.hub.load(path)
            self.app.m.info(f"offline: {n} GPS/IMU samples from {path.name}")

    def shutdown(self) -> None:
        if self.phone is not None:
            self.phone.stop()
        if self.nmea is not None:
            self.nmea.stop()
        self.hub.stop_recording()

    # -- display --------------------------------------------------------------------------------
    def _t0(self) -> float:
        if self.app.m.start_time is not None:
            return self.app.m.start_time
        if self.hub.gps:
            return self.hub.gps[0].t
        return self.hub.imu[0].t if self.hub.imu else 0.0

    def refresh(self) -> None:
        hub, t0 = self.hub, self._t0()
        fix = hub.last_fix()
        if fix is not None:
            age = time.time() - fix.t
            speed = f"{fix.speed * 3.6:.0f} km/h" if fix.speed is not None else "-"
            acc = f" ±{fix.accuracy:.0f} m" if fix.accuracy is not None else ""
            status = [f"GPS {fix.lat:.5f}, {fix.lon:.5f}{acc}  {speed}" + (f" ({age:.0f} s ago)" if age > 3 else "")]
        else:
            status = ["GPS: no fix yet"]
        status.append(f"IMU {hub.imu_rate():.0f} Hz")
        if hub.errors:
            status.append(hub.errors[-1])
        dpg.set_value("drive_status", "   ".join(status))
        gps = list(hub.gps)
        if gps:
            dpg.set_value("track_series", [[f.lon for f in gps], [f.lat for f in gps]])
            dpg.set_value("track_now", [[gps[-1].lon], [gps[-1].lat]])
            moving = [f for f in gps if f.speed is not None]
            dpg.set_value("speed_gps", [[f.t - t0 for f in moving], [f.speed * 3.6 for f in moving]])
            _limits("track_x", [f.lon for f in gps])
            _limits("track_y", [f.lat for f in gps])
        speed_sig = PidSignal(PIDS[0x0D])
        obd = [(fr.timestamp - t0, v) for fr in self.app.m.history if (v := speed_sig.decode(fr)) is not None]
        if obd:
            dpg.set_value("speed_obd", [[t for t, _ in obd], [v for _, v in obd]])
        times = [f.t - t0 for f in gps if f.speed is not None] + [t for t, _ in obd]
        speeds = [f.speed * 3.6 for f in gps if f.speed is not None] + [v for _, v in obd]
        _limits("speed_x", times)
        _limits("speed_y", speeds + [0.0])
        if hub.imu:
            end = hub.imu[-1].t
            acc = [s for s in hub.imu if s.kind == "accel" and end - s.t <= self.IMU_WINDOW_S]
            if acc:
                xs = [s.t - t0 for s in acc]
                ys = [(s.x * s.x + s.y * s.y + s.z * s.z) ** 0.5 / G for s in acc]
                dpg.set_value("acc_series", [xs, ys])
                _limits("acc_x", xs)
                _limits("acc_y", ys + [0.0])

    def analyze(self) -> TripReport:
        report = analyze_trip(list(self.hub.gps), list(self.hub.imu), list(self.app.m.history))
        dpg.delete_item("trip_table", children_only=True, slot=1)
        for key, value in report.metrics.items():
            with dpg.table_row(parent="trip_table"):
                dpg.add_text(key, color=COLOR_DIM)
                dpg.add_text(value)
        dpg.delete_item("trip_findings", children_only=True)
        for f in report.findings:
            dpg.add_text(f"[{f.severity}] {f.text}", parent="trip_findings", color=SEVERITY_COLORS[f.severity],
                         wrap=0)
        t0 = self._t0()
        for e in report.events:
            where = f" at {e.lat:.5f}, {e.lon:.5f}" if e.lat is not None else ""
            dpg.add_text(f"{e.t - t0:8.1f} s  {e.kind} {e.value:+.2f} g{where}", parent="trip_findings",
                         color=SEVERITY_COLORS["warning"])
        located = [e for e in report.events if e.lat is not None]
        dpg.set_value("track_events", [[e.lon for e in located], [e.lat for e in located]])
        if not report.metrics:
            dpg.add_text("No GPS or OBD data yet: start the phone receiver or a GPS, or poll OBD speed and rpm.",
                         parent="trip_findings", color=COLOR_DIM, wrap=0)
        return report
