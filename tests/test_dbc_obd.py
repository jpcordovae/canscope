import json
import os
import time

import pytest

from canscope.analysis import Measurement
from canscope.analysis.demo import DemoNetwork
from canscope.dbc import MessageSignal, load_dbc, parse_dbc
from canscope.frame import CanFrame
from canscope.obd import (
    PIDS,
    IsoTpReceiver,
    ObdSession,
    ObdState,
    PidSignal,
    analyze,
    decode_dtc,
    describe_dtc,
    supported_from_bitmap,
)
from canscope.vehicles import Catalog, demo_dbc_path

SAMPLE = '''
VERSION ""
BO_ 291 Engine: 8 ECU
 SG_ Speed : 7|16@0+ (0.25,0) [0|16383.75] "rpm" Vector__XXX
 SG_ Temp : 16|8@1- (1,-40) [-40|87] "degC" Vector__XXX
 SG_ Mode M : 24|4@1+ (1,0) [0|15] "" Vector__XXX
 SG_ PressA m1 : 28|4@1+ (10,0) [0|150] "kPa" Vector__XXX
 SG_ PressB m2 : 28|4@1+ (100,0) [0|1500] "kPa" Vector__XXX

BO_ 2566844672 CCVS: 8 Vector__XXX
 SG_ WheelSpeed : 8|16@1+ (0.00390625,0) [0|250.996] "km/h" Vector__XXX

CM_ SG_ 291 Temp "Coolant, with a
two-line comment";
VAL_ 291 Mode 1 "A" 2 "B" ;
'''


def test_parse_messages_and_signals():
    db = parse_dbc(SAMPLE)
    assert db.signal_count() == 6
    eng = db.get(0x123, False)
    assert eng.name == "Engine" and [s.name for s in eng.signals][:2] == ["Speed", "Temp"]
    ccvs = db.get(0x18FEF100, True)
    assert ccvs is not None and ccvs.id_text == "18FEF100"
    temp = eng.signals[1]
    assert temp.signed and temp.unit == "degC" and "two-line" in temp.comment
    assert eng.multiplexer().choices == {1: "A", 2: "B"}


def test_decode_intel_motorola_signed_and_multiplexed():
    db = parse_dbc(SAMPLE)
    eng = db.get(0x123, False)
    data = bytes([0x1F, 0x40, 0xF6, 0x21, 0, 0, 0, 0])  # speed raw 0x1F40, temp raw -10, mode 1, pressA 2
    values = eng.decode(data)
    assert values["Speed"] == 0x1F40 * 0.25
    assert values["Temp"] == -10 - 40
    assert values["PressA"] == 20 and "PressB" not in values
    sig = MessageSignal(eng, eng.signals[4])
    assert sig.decode(CanFrame(0x123, data)) is None  # PressB only when mode == 2
    assert MessageSignal(eng, eng.signals[0]).decode(CanFrame(0x124, data)) is None
    ccvs = db.get(0x18FEF100, True)
    frame = CanFrame(0x18FEF100, bytes([0xF3, 0x00, 0x3C, 0, 0, 0, 0, 0]), is_extended=True)
    assert MessageSignal(ccvs, ccvs.signals[0]).decode(frame) == pytest.approx(60.0)


def test_motorola_signal_crossing_bytes_and_too_short_payload():
    db = parse_dbc('BO_ 1 M: 8 X\n SG_ S : 3|12@0+ (1,0) [0|0] "" X\n')
    sig = db.get(1, False).signals[0]
    # MSB at byte0 bit3 -> bits byte0[3..0] then byte1[7..0]
    assert sig.raw(bytes([0b0000_1010, 0xBC])) == 0xABC
    assert sig.raw(bytes([0x0A])) is None


def test_demo_dbc_matches_demo_traffic():
    db = load_dbc(demo_dbc_path())
    assert {m.name for m in db.messages} == {"EngineData", "WheelSpeeds", "BodyStatus", "EEC1", "CCVS"}
    eng = db.get(0x0C0, False)
    v = eng.decode((2500).to_bytes(2, "big") + bytes([77, 120, 0, 0, 0, 0]))
    assert v == {"EngineSpeed": 2500, "ThrottlePosition": 77, "CoolantTemp": 80}
    eec1 = db.get(0x0CF00400, True)
    assert eec1.decode(bytes([0xF0, 0x7D, 0x7D, 0x40, 0x38, 0, 0xF0, 0x7D]))["EngineSpeed"] == 0x3840 * 0.125


def test_obd_helpers():
    assert decode_dtc(0x01, 0x71) == "P0171" and decode_dtc(0xC1, 0x00) == "U0100" and decode_dtc(0x43, 0x00) == "C0300"
    assert describe_dtc("P0302") == "Cylinder 2 misfire detected"
    assert "misfire" in describe_dtc("P0300").lower() and "manufacturer" in describe_dtc("P1234")
    assert supported_from_bitmap(0x00, bytes([0x80, 0, 0, 0x01])) == {0x01, 0x20}
    assert PIDS[0x0C].formula(bytes([0x1A, 0xF8])) == 1726.0
    assert PIDS[0x05].formula(bytes([0x7B])) == 83


def test_isotp_multi_frame_sends_flow_control():
    sent = []
    rx = IsoTpReceiver(sent.append)
    payload = bytes(range(20))
    assert rx.feed(CanFrame(0x7E8, bytes([0x10, 20]) + payload[:6])) is None
    assert sent and sent[0].arbitration_id == 0x7E0 and sent[0].data[0] == 0x30
    assert rx.feed(CanFrame(0x7E8, bytes([0x21]) + payload[6:13])) is None
    assert rx.feed(CanFrame(0x7E8, bytes([0x22]) + payload[13:20])) == payload
    assert rx.feed(CanFrame(0x7E8, bytes([0x03, 0x41, 0x0D, 0x50, 0, 0, 0, 0]))) == bytes([0x41, 0x0D, 0x50])


def test_analyze_findings():
    s = ObdState(values={0x06: 10.0, 0x07: 20.0, 0x0C: 2000, 0x42: 12.6, 0x05: 112}, mil_on=True, dtc_count=1,
                 dtcs={"stored": ["P0171"]})
    texts = " | ".join(f.text for f in analyze(s))
    assert "Check-engine" in texts and "P0171" in texts and "lean" in texts and "charging" in texts
    assert "overheating" in texts
    assert analyze(ObdState(values={0x0C: 800, 0x42: 14.1}))[0].severity == "info"


def _wait(m, cond, timeout=3.0, obd=None):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        m.poll()
        if obd:
            obd.tick()
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_obd_session_against_demo_ecu():
    demo = DemoNetwork("pytest-obd")
    demo.start()
    m = Measurement()
    try:
        assert m.connect("virtual://pytest-obd")
        obd = ObdSession(m)
        obd.scan_supported()
        assert _wait(m, lambda: {0x0C, 0x42, 0x46} <= obd.state.supported)
        obd.read_dtcs()
        assert _wait(m, lambda: "pending" in obd.state.dtcs and "stored" in obd.state.dtcs)
        assert obd.state.dtcs["stored"] == ["P0171", "P0300"] and obd.state.dtcs["pending"] == ["P0420"]
        assert obd.state.mil_on and obd.state.dtc_count == 2
        obd.read_vin()
        assert _wait(m, lambda: obd.state.vin == "1CSCOPE0DEMO12345")
        obd.poll, obd.polling = [0x0C, 0x0D, 0x05, 0x42], True
        assert _wait(m, lambda: {0x0C, 0x0D, 0x05, 0x42} <= set(obd.state.values), obd=obd)
        assert 500 < obd.state.values[0x0C] < 3100 and 13 < obd.state.values[0x42] < 15
        rpm = PidSignal(PIDS[0x0C])
        assert any(rpm.decode(f) is not None for f in m.history)
        obd.clear_dtcs()
        assert _wait(m, lambda: not obd.state.dtcs)
    finally:
        m.close()
        demo.stop()


def test_catalog(tmp_path):
    user = tmp_path / "vehicles.json"
    user.write_text(json.dumps([
        {"make": "Testmake", "model": "Roadster", "years": [2019, 2021], "dbc": ["rav4.dbc"]},
        {"make": "Bad"},
    ]), encoding="utf-8")
    cat = Catalog.load(user)
    assert cat.makes()[0] == "Generic" and "Testmake" in cat.makes()
    assert cat.years("Testmake", "Roadster") == [2021, 2020, 2019]
    v = cat.find("Testmake", "Roadster", 2020)
    assert v is not None and v.dbc[0].endswith("rav4.dbc") and v.label == "Testmake Roadster 2019-2021"
    assert cat.find("Testmake", "Roadster", 2018) is None
    assert cat.find("Generic", "OBD-II (any make)", 2005) is not None
    assert len(cat.errors) == 1


def test_project_databases_catalog():
    from canscope.vehicles import databases_dir

    if databases_dir() is None or not (databases_dir() / "catalog.json").is_file():
        pytest.skip("project databases not present")
    cat = Catalog.load()
    assert len(cat.vehicles) > 300 and {"Toyota", "Honda", "Hyundai", "Volkswagen", "Tesla"} <= set(cat.makes())
    rav4 = cat.find("Toyota", "RAV4", 2020)
    assert rav4 is not None and rav4.dbc
    db = load_dbc(rav4.dbc[0])
    assert len(db.messages) > 50 and db.signal_count() > 300
    for v in cat.vehicles:
        for path in v.dbc:
            assert __import__("os").path.isfile(path), path


def test_search_candidates_and_user_vehicle(tmp_path):
    from canscope.vehicles import Vehicle, save_user_vehicle

    cat = Catalog.load(tmp_path / "none.json")
    rav4 = cat.search("rav4 2020")
    assert rav4 and rav4[0].verified and rav4[0].covers(2020)
    assert cat.search("toyota rav4 1890") == []
    if databases_dir_has_all():
        yaris = cat.search("yaris sport 2012")  # 'Sport' is a market name no source uses: still finds the Yaris
        assert yaris and all("Yaris" in v.model for v in yaris)
        cands = cat.candidates_for(yaris[0], 2012)
        assert cands and all(os.path.isfile(p) for group in cands for p in group)
    user = tmp_path / "vehicles.json"
    save_user_vehicle(Vehicle("Toyota", "Yaris Sport", (2012, 2012), (demo_dbc_path(),), notes="matched"), user)
    cat = Catalog.load(user)
    mine = cat.find("Toyota", "Yaris Sport", 2012)
    assert mine is not None and mine.verified and mine.dbc[0].endswith("demo.dbc")


def databases_dir_has_all() -> bool:
    from canscope.vehicles import databases_dir

    root = databases_dir()
    return root is not None and (root / "all_vehicles.json").is_file()


def test_match_ranks_the_right_database_first():
    from canscope.dbc_match import rank

    observed = {(0x0C0, False): 8, (0x1A0, False): 8, (0x2F0, False): 4, (0x0CF00400, True): 8,
                (0x18FEF100, True): 8, (0x7E8, False): 8}
    results = rank(observed, limit=5)
    assert results and results[0].path.endswith("demo.dbc")
    assert results[0].matched == 5 and results[0].precision == 1.0


def test_describe_gives_units_labels_and_only_the_active_multiplex_group():
    from canscope.dbc import parse_dbc

    db = parse_dbc('''BO_ 256 Msg: 8 ECU
 SG_ Speed : 0|8@1+ (0.5,0) [0|100] "km/h" X
 SG_ Gear : 8|8@1+ (1,0) [0|5] "" X
 SG_ Page M : 16|8@1+ (1,0) [0|5] "" X
 SG_ A m0 : 24|8@1+ (1,0) [0|5] "" X
 SG_ B m1 : 24|8@1+ (1,0) [0|5] "" X

VAL_ 256 Gear 3 "Drive" ;
''')
    assert db.messages[0].describe(bytes([21, 3, 1, 9])) == [
        ("Speed", "10.5 km/h"), ("Gear", "3 (Drive)"), ("Page", "1"), ("B", "9")]
