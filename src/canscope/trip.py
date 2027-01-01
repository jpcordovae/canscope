"""Trip analysis: combines GPS / IMU samples with OBD-II data captured in the measurement.

Gives distance, speeds, acceleration and braking (from GPS speed), harsh events with their location, idling,
fuel used (OBD fuel rate, or estimated from mass air flow), and simple findings. Thresholds are deliberately
conservative; they flag things to look at, not verdicts.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field

from .frame import CanFrame
from .obd import PIDS, Finding, PidSignal
from .sensors import GpsFix, ImuSample

G = 9.80665
HARSH_ACCEL_G = 0.35
HARSH_BRAKE_G = -0.40
PETROL_DENSITY_G_PER_L = 745.0
STOICHIOMETRIC_AFR = 14.7


def haversine_m(a: GpsFix, b: GpsFix) -> float:
    r = 6_371_000.0
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dp, dl = p2 - p1, math.radians(b.lon - a.lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(h)))


@dataclass
class Event:
    t: float
    kind: str
    value: float
    lat: float | None = None
    lon: float | None = None


@dataclass
class TripReport:
    metrics: dict[str, str] = field(default_factory=dict)
    events: list[Event] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)


def pid_series(frames: Iterable[CanFrame], pid: int) -> list[tuple[float, float]]:
    sig = PidSignal(PIDS[pid])
    out = []
    for frame in frames:
        value = sig.decode(frame)
        if value is not None:
            out.append((frame.timestamp, value))
    return out


def _integrate(series: list[tuple[float, float]], max_gap: float = 5.0) -> float:
    total = 0.0
    for (t0, v0), (t1, v1) in zip(series, series[1:], strict=False):
        dt = t1 - t0
        if 0 < dt <= max_gap:
            total += (v0 + v1) / 2 * dt
    return total


def gps_accelerations(fixes: list[GpsFix], min_dt: float = 0.5) -> list[tuple[float, float, GpsFix]]:
    """Longitudinal acceleration in g from consecutive GPS speeds: [(t, g, fix)]."""
    out = []
    prev = None
    for fix in fixes:
        if fix.speed is None:
            continue
        if prev is not None and fix.t - prev.t >= min_dt:
            if fix.t - prev.t <= 3.0:
                out.append((fix.t, (fix.speed - prev.speed) / (fix.t - prev.t) / G, fix))
            prev = fix
        elif prev is None:
            prev = fix
    return out


def analyze_trip(gps: list[GpsFix], imu: list[ImuSample], frames: list[CanFrame]) -> TripReport:
    report = TripReport()
    m = report.metrics
    distance_km = None
    good = [f for f in gps if f.accuracy is None or f.accuracy <= 30]
    if len(good) >= 2:
        distance = sum(haversine_m(a, b) for a, b in zip(good, good[1:], strict=False)
                       if b.t - a.t <= 10 and haversine_m(a, b) < 100 * max(1.0, b.t - a.t))
        duration = good[-1].t - good[0].t
        speeds = [f.speed * 3.6 for f in good if f.speed is not None]
        moving = [s for s in speeds if s > 3]
        distance_km = distance / 1000
        m["Distance"] = f"{distance_km:.2f} km"
        m["Duration"] = f"{duration / 60:.1f} min"
        if speeds:
            m["Max speed (GPS)"] = f"{max(speeds):.0f} km/h"
        if moving:
            m["Average moving speed"] = f"{sum(moving) / len(moving):.0f} km/h"
        accels = gps_accelerations(good)
        if accels:
            m["Max acceleration"] = f"{max(a for _, a, _ in accels):.2f} g"
            m["Max braking"] = f"{-min(a for _, a, _ in accels):.2f} g"
            last_event = -1e9
            for t, a, fix in accels:
                if (a >= HARSH_ACCEL_G or a <= HARSH_BRAKE_G) and t - last_event > 3:
                    report.events.append(Event(t, "harsh acceleration" if a > 0 else "harsh braking", a,
                                               fix.lat, fix.lon))
                    last_event = t
    elif gps:
        m["GPS"] = "not enough fixes"
    accel = [s for s in imu if s.kind == "accel"]
    if accel:
        peak = max(math.sqrt(s.x ** 2 + s.y ** 2 + s.z ** 2) for s in accel) / G
        m["Peak acceleration (phone)"] = f"{peak:.2f} g"
    # OBD-based
    rpm = pid_series(frames, 0x0C)
    speed = pid_series(frames, 0x0D)
    fuel_rate = pid_series(frames, 0x5E)
    maf = pid_series(frames, 0x10)
    litres = None
    if fuel_rate:
        litres = _integrate([(t, v / 3600) for t, v in fuel_rate])
        m["Fuel used (OBD fuel rate)"] = f"{litres:.2f} L"
    elif maf:  # petrol estimate: stoichiometric mixture
        litres = _integrate([(t, v / STOICHIOMETRIC_AFR / PETROL_DENSITY_G_PER_L) for t, v in maf])
        m["Fuel used (estimated from MAF)"] = f"{litres:.2f} L"
    if litres is not None:
        km = distance_km if distance_km is not None else _integrate([(t, v / 3600) for t, v in speed])
        if km > 0.5:
            m["Consumption"] = f"{litres / km * 100:.1f} L/100 km"
    if rpm and speed:
        speed_at = dict(speed)
        idle = 0.0
        for (t0, r0), (t1, _) in zip(rpm, rpm[1:], strict=False):
            s = speed_at.get(t0)
            near = s if s is not None else min(speed, key=lambda p: abs(p[0] - t0))[1]
            if r0 > 400 and near < 1 and t1 - t0 <= 5:
                idle += t1 - t0
        m["Idling"] = f"{idle / 60:.1f} min"
    if rpm:
        m["Max engine speed"] = f"{max(v for _, v in rpm):.0f} rpm"
    # findings
    braking = [e for e in report.events if e.kind == "harsh braking"]
    accelerating = [e for e in report.events if e.kind == "harsh acceleration"]
    if braking:
        report.findings.append(Finding("warning", f"{len(braking)} harsh braking event(s): anticipate traffic, "
                                                  "check brakes if unexpected"))
    if accelerating:
        report.findings.append(Finding("info", f"{len(accelerating)} hard acceleration(s): smoother throttle "
                                               "saves fuel"))
    if rpm and max(v for _, v in rpm) > 5500:
        report.findings.append(Finding("info", "Engine above 5500 rpm: shifting earlier saves fuel"))
    if "Idling" in m and float(m["Idling"].split()[0]) > 5:
        report.findings.append(Finding("info", f"Idling {m['Idling']}: turning the engine off saves fuel"))
    if speed and good:
        obd_max = max(v for _, v in speed)
        gps_max = max((f.speed or 0) * 3.6 for f in good)
        if gps_max > 30 and abs(obd_max - gps_max) / gps_max > 0.08:
            report.findings.append(Finding("warning", f"Speedometer differs from GPS by "
                                                      f"{(obd_max - gps_max) / gps_max * 100:+.0f} %: "
                                                      "tyre size or speed sensor"))
    if not report.findings and m:
        report.findings.append(Finding("info", "Nothing unusual in this trip"))
    return report
