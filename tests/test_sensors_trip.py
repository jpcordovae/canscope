import json
import socket
import time
import urllib.request

import pytest

from canscope.frame import CanFrame
from canscope.sensors import (
    GpsFix,
    ImuSample,
    NmeaSource,
    PhoneReceiver,
    SensorHub,
    local_addresses,
    parse_nmea,
    parse_sensor_logger,
)
from canscope.trip import analyze_trip, gps_accelerations, haversine_m

PHONE_MESSAGE = {
    "messageId": 3, "sessionId": "s", "deviceId": "d",
    "payload": [
        {"name": "location", "time": 1_700_000_000_000_000_000,
         "values": {"latitude": -33.0245, "longitude": -71.5518, "altitude": 30.0, "speed": 13.9, "bearing": 90.0,
                    "horizontalAccuracy": 4.0}},
        {"name": "accelerometer", "time": 1_700_000_000_100_000_000, "values": {"x": 0.1, "y": -2.0, "z": 0.3}},
        {"name": "gyroscope", "time": 1_700_000_000_100_000_000, "values": {"x": 0.0, "y": 0.0, "z": 0.2}},
        {"name": "battery", "time": 1_700_000_000_100_000_000, "values": {"batteryLevel": 0.8}},
    ],
}


def test_parse_sensor_logger_message_keeps_spacing_with_host_clock():
    clock = {}
    samples = parse_sensor_logger(PHONE_MESSAGE, clock)
    assert [type(s).__name__ for s in samples] == ["GpsFix", "ImuSample", "ImuSample"]
    fix, acc = samples[0], samples[1]
    assert fix.lat == -33.0245 and fix.speed == 13.9 and fix.accuracy == 4.0
    assert acc.kind == "accel" and acc.y == -2.0
    assert acc.t - fix.t == pytest.approx(0.1, abs=1e-6)
    assert abs(fix.t - time.time()) < 5


def test_phone_receiver_over_http():
    hub = SensorHub()
    rx = PhoneReceiver(hub, port=0, host="127.0.0.1")
    rx.start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{rx.port}/data", data=json.dumps(PHONE_MESSAGE).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        assert urllib.request.urlopen(req, timeout=5).status == 200
        assert urllib.request.urlopen(f"http://127.0.0.1:{rx.port}/", timeout=5).status == 200
        assert len(hub.gps) == 1 and len(hub.imu) == 2 and hub.messages == 1
    finally:
        rx.stop()
    assert isinstance(local_addresses(), list)


def nmea(body: str) -> str:
    checksum = 0
    for ch in body:
        checksum ^= ord(ch)
    return f"${body}*{checksum:02X}"


def test_parse_nmea():
    state = {}
    assert parse_nmea(nmea("GPGGA,123519,3301.470,S,07133.108,W,1,08,0.9,30.5,M,46.9,M,,"), state) is None
    fix = parse_nmea(nmea("GPRMC,123519,A,3301.470,S,07133.108,W,027.0,090.0,301226,,"), state)
    assert fix is not None
    assert fix.lat == pytest.approx(-(33 + 1.470 / 60)) and fix.lon == pytest.approx(-(71 + 33.108 / 60))
    assert fix.speed == pytest.approx(27.0 * 0.514444) and fix.sats == 8 and fix.alt == 30.5
    assert parse_nmea(nmea("GPRMC,123519,V,,,,,,,301226,,"), state) is None  # no fix
    assert parse_nmea("$GPRMC,123519,A,3301.470,S,07133.108,W,027.0,090.0,301226,,*00", state) is None  # checksum


def test_nmea_over_udp():
    hub = SensorHub()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    src = NmeaSource(hub, f"udp://:{port}")
    src.start()
    try:
        time.sleep(0.2)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as tx:
            for _ in range(3):
                tx.sendto((nmea("GPRMC,1,A,3301.470,S,07133.108,W,10.0,0.0,301226,,") + "\r\n").encode(),
                          ("127.0.0.1", port))
                time.sleep(0.05)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not hub.gps:
            time.sleep(0.02)
        assert hub.gps and hub.gps[-1].source == "nmea"
    finally:
        src.stop()


def test_hub_record_and_load(tmp_path):
    hub = SensorHub()
    path = tmp_path / "drive.sensors.jsonl"
    hub.start_recording(path)
    hub.add(GpsFix(1.0, -33.0, -71.5, speed=10.0))
    hub.add(ImuSample(1.1, "accel", 0.0, 1.0, 0.0))
    hub.stop_recording()
    other = SensorHub()
    assert other.load(path) == 2
    assert other.gps[0].lat == -33.0 and other.imu[0].kind == "accel"


def synthetic_drive():
    """60 s: accelerate 0->100 km/h in 10 s, cruise, brake hard 100->0 in 4 s, stop; heading east at -33 deg."""
    fixes, t, lon, v = [], 1000.0, -71.6, 0.0
    profile = [(10, 100 / 3.6 / 10), (30, 0.0), (4, -100 / 3.6 / 4), (16, 0.0)]
    for duration, accel in profile:
        for _ in range(duration):
            v = max(0.0, v + accel)
            lon += v / (111_320 * 0.8387)
            t += 1.0
            fixes.append(GpsFix(t, -33.0, lon, speed=v, accuracy=5.0))
    return fixes


def obd_frame(t: float, pid: int, data: bytes) -> CanFrame:
    payload = bytes([0x41, pid]) + data
    return CanFrame(0x7E8, (bytes([len(payload)]) + payload).ljust(8, b"\x00"), timestamp=t)


def test_trip_analysis():
    fixes = synthetic_drive()
    frames = []
    for f in fixes:
        kmh = f.speed * 3.6
        frames.append(obd_frame(f.t, 0x0D, bytes([int(kmh * 1.1)])))           # speedometer reads 10 % high
        frames.append(obd_frame(f.t, 0x0C, int(800 * 4 + kmh * 100).to_bytes(2, "big")))
        frames.append(obd_frame(f.t, 0x10, int((2 + kmh / 10) * 100).to_bytes(2, "big")))  # MAF g/s
    report = analyze_trip(fixes, [ImuSample(1001.0, "accel", 0.0, 7.0, 0.0)], frames)
    m = report.metrics
    assert float(m["Distance"].split()[0]) == pytest.approx(1.0, rel=0.1)
    assert m["Max speed (GPS)"] == "100 km/h"
    assert float(m["Max braking"].split()[0]) == pytest.approx(0.71, abs=0.05)
    assert "Fuel used (estimated from MAF)" in m and "Consumption" in m and "Idling" in m
    kinds = [e.kind for e in report.events]
    assert "harsh braking" in kinds and "harsh acceleration" not in kinds  # 0.28 g is not harsh
    texts = " ".join(f.text for f in report.findings)
    assert "harsh braking" in texts and "Speedometer" in texts


def test_trip_helpers():
    a, b = GpsFix(0, -33.0, -71.0), GpsFix(1, -33.0, -70.99)
    assert haversine_m(a, b) == pytest.approx(933, rel=0.01)
    accels = gps_accelerations([GpsFix(0, 0, 0, speed=0.0), GpsFix(1, 0, 0, speed=9.80665)])
    assert accels[0][1] == pytest.approx(1.0)
    assert analyze_trip([], [], []).metrics == {}
