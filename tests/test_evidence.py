import json
import zipfile

import pytest

from canscope.__main__ import main
from canscope.evidence import VIN_MASK, LogAnalysis, verify_pack, write_pack
from canscope.frame import CanFrame
from canscope.logfile import format_frame, parse_line
from canscope.vehicles import demo_dbc_path

T0 = 1_700_000_000.0
VIN = "JTDKW923905123456"


def reply(t, *payload):
    return CanFrame(0x7E8, bytes([len(payload), *payload]).ljust(8, b"\0"), timestamp=T0 + t)


def isotp(t, payload):
    frames = [CanFrame(0x7E8, bytes([0x10, len(payload)]) + payload[:6], timestamp=T0 + t)]
    for n, i in enumerate(range(6, len(payload), 7), 1):
        frames.append(CanFrame(0x7E8, bytes([0x20 | n]) + payload[i:i + 7].ljust(7, b"\0"), timestamp=T0 + t + n / 100))
    return frames


def healthy(seconds=20.0, step=0.01):
    """Two cyclic messages, engine at 2000 rpm, 90 °C, 14.2 V, no trims."""
    frames = []
    for i in range(int(seconds / step)):
        t = i * step
        frames.append(CanFrame(0x100, bytes([i & 0xFF, 1]), timestamp=T0 + t))
        frames.append(CanFrame(0x200, bytes([i & 0xFF]), timestamp=T0 + t + 0.001))
        if i % 100 == 0:
            frames += [reply(t + 0.002, 0x41, 0x0C, 0x1F, 0x40), reply(t + 0.003, 0x41, 0x05, 130),
                       reply(t + 0.004, 0x41, 0x42, 0x37, 0x78)]
    return frames


def save(path, frames):
    path.write_text("".join(format_frame(f, "can0") + "\n" for f in sorted(frames, key=lambda f: f.timestamp)))
    return path


def texts(log):
    return [f.text for f in log.findings()[0]]


def test_healthy_log_has_no_findings_but_says_what_is_unknown(tmp_path):
    log = LogAnalysis(save(tmp_path / "a.log", healthy()))
    assert texts(log) == []
    assert any("not read during this recording" in x for x in log.limitations())


def test_every_injected_fault_is_found_and_points_to_its_lines(tmp_path):
    frames = [f for f in healthy() if not (f.arbitration_id == 0x100 and T0 + 8 <= f.timestamp < T0 + 9)
              and not (f.arbitration_id == 0x200 and f.timestamp > T0 + 15)]
    frames += [reply(5.5, 0x41, 0x01, 0x81, 0, 0, 0), reply(5.6, 0x43, 1, 0x03, 0x01), reply(12.5, 0x41, 0x05, 152)]
    frames += [reply(t + 0.5, 0x41, 0x06, 0xA8) for t in range(3, 12)]
    frames += [reply(t + 0.4, 0x41, 0x07, 0x90) for t in range(3, 12)]
    frames.append(CanFrame(0x80, bytes(8), is_error=True, timestamp=T0 + 7.0))
    log = LogAnalysis(save(tmp_path / "a.log", frames))
    found, items = log.findings()
    evidence = {e.id: e for e in items}
    lines = log.path.read_text().splitlines()

    def excerpt(part):
        finding = next(f for f in found if part in f.text)
        e = evidence[finding.evidence[0]]
        assert e.excerpt == [lines[n - 1] for n in e.lines[:len(e.excerpt)]]
        return e

    assert "7E8#0641018100000000" in excerpt("check-engine light").excerpt[0]
    assert "7E8#0443010301000000" in excerpt("P0301").excerpt[0]
    assert excerpt("112 °C").t_start == pytest.approx(12.5)
    assert "20000080#" in excerpt("error frame").excerpt[0]
    assert excerpt("Fuel trim of bank 1 stayed around +44 %").unit == "%"
    gap = excerpt("100 was interrupted 1 time(s)")
    assert (gap.t_start, gap.t_end) == (pytest.approx(7.99), pytest.approx(9.0))
    assert "stopped at 15.0 s" in next(t for t in texts(log) if "200" in t)
    assert len(found) == 7
    assert [f.severity for f in found] == sorted((f.severity for f in found), key=["fault", "warning", "info"].index)


def test_low_voltage_counts_only_with_the_engine_running(tmp_path):
    def volts(rpm):
        return [f for i in range(8) for f in (reply(i, 0x41, 0x0C, rpm >> 6, (rpm * 4) & 0xFF),
                                              reply(i + 0.1, 0x41, 0x42, 0x2F, 0x44))]
    assert any("12.1 V" in t for t in texts(LogAnalysis(save(tmp_path / "on.log", volts(800)))))
    assert not texts(LogAnalysis(save(tmp_path / "off.log", volts(0))))


def test_a_late_charging_failure_is_found_and_only_the_low_samples_are_cited(tmp_path):
    frames = [f for f in healthy(60) if not (f.arbitration_id == 0x7E8 and f.data[2] == 0x42)]
    frames += [reply(i + 0.5, 0x41, 0x42, *((0x37, 0x78) if i < 45 else (0x2E, 0x7C))) for i in range(60)]
    frames += [reply(20.6, 0x41, 0x42, 0x2E, 0x7C)]  # one short dip is not a finding
    found, items = LogAnalysis(save(tmp_path / "a.log", frames)).findings()
    assert len(found) == 1 and "stayed low, around 11.9 V, from 45.5 to 59.5 s" in found[0].text
    assert items[0].t_start == 45.5 and len(items[0].lines) == 15
    assert all("0441422E7C" in line for line in items[0].excerpt)


def test_silence_of_the_whole_bus_is_not_blamed_on_one_message(tmp_path):
    frames = [f for f in healthy() if not T0 + 5 <= f.timestamp < T0 + 8]
    found = texts(LogAnalysis(save(tmp_path / "a.log", frames)))
    assert len(found) == 1 and found[0].startswith("The whole bus was silent 1 time(s), longest 3.0 s")


def test_codes_across_several_frames(tmp_path):
    payload = bytes([0x43, 4, 0x03, 0x01, 0x01, 0x71, 0x04, 0x20, 0xC1, 0x00])
    log = LogAnalysis(save(tmp_path / "a.log", isotp(1, payload)))
    assert [c["code"] for c in log.obd_summary()["codes"]] == ["P0171", "P0301", "P0420", "U0100"]


@pytest.mark.parametrize("head", [b"\x49\x02\x01", b"\x62\xf1\x90"])
def test_vin_is_hidden_unless_asked(tmp_path, head):
    path = save(tmp_path / "a.log", healthy(2) + isotp(1.005, head + VIN.encode()))
    pack = write_pack(LogAnalysis(path), tmp_path / "p.zip")
    secret = VIN[4:11].encode()
    with zipfile.ZipFile(pack) as z:
        for name in z.namelist():
            assert secret not in z.read(name) and secret.hex().upper().encode() not in z.read(name)
        assert not any(n.startswith("original/") for n in z.namelist())
    log = LogAnalysis(path)
    assert sum(VIN_MASK in log.text(r) for r in log.rows) == 3
    open_log = LogAnalysis(path, private=True)
    assert not any(VIN_MASK in open_log.text(r) for r in open_log.rows)
    if head[0] == 0x49:
        assert log.vin == "JTD" + "*" * 14 and open_log.vin == VIN


def test_pack_is_reproducible_and_changes_are_detected(tmp_path):
    path = save(tmp_path / "a.log", healthy() + [reply(3.5, 0x41, 0x05, 160)])
    a = write_pack(LogAnalysis(path, [demo_dbc_path()]), tmp_path / "a.zip")
    b = write_pack(LogAnalysis(path, [demo_dbc_path()]), tmp_path / "b.zip")
    assert a.read_bytes() == b.read_bytes()
    assert verify_pack(a, path) == []
    with pytest.raises(FileExistsError):
        write_pack(LogAnalysis(path), a)
    with zipfile.ZipFile(a) as src, zipfile.ZipFile(tmp_path / "c.zip", "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name != "signals.csv":
                dst.writestr(name, data.replace(b"120", b"100") if name == "report.html" else data)
        dst.writestr("extra.txt", b"x")
        assert json.loads(src.read("evidence.json"))["findings"][0]["severity"] == "fault"
    assert sorted(verify_pack(tmp_path / "c.zip")) == ["changed: report.html", "missing: signals.csv",
                                                       "not in the manifest: extra.txt"]
    other = save(tmp_path / "other.log", healthy(1))
    assert verify_pack(a, other) == ["other.log is not the log this pack was made from"]
    assert verify_pack(path)[0].startswith("not a readable evidence pack")


def test_text_from_files_cannot_become_html_or_formulas(tmp_path):
    dbc = tmp_path / "evil.dbc"
    dbc.write_text('BO_ 256 Msg: 2 ECU\n SG_ Speed : 0|8@1+ (1,0) [0|255] "=<b>x" ECU\n')
    path = save(tmp_path / "<img src=x>.log" if __import__("os").name != "nt" else tmp_path / "a&b.log", healthy(2))
    pack = write_pack(LogAnalysis(path, [dbc]), tmp_path / "p.zip")
    with zipfile.ZipFile(pack) as z:
        assert "'=<b>x" in z.read("signals.csv").decode()
        assert path.name not in z.read("report.html").decode()


def test_bad_lines_are_counted_and_empty_logs_refused(tmp_path):
    path = save(tmp_path / "a.log", healthy(1))
    path.write_text("garbage\n(1.0) can0 123#ABC\n" + path.read_text())
    log = LogAnalysis(path)
    assert log.unreadable == [1, 2] and log.rows[0].line == 3
    (tmp_path / "e.log").write_text("nothing here\n")
    with pytest.raises(ValueError, match="no CAN frames"):
        LogAnalysis(tmp_path / "e.log")


def test_error_frames_survive_a_log():
    for ident in (0, 0x80, 0x1234):
        frame = CanFrame(ident, bytes(8), is_error=True, is_extended=ident > 0x7FF, timestamp=1.0)
        assert parse_line(format_frame(frame)) == frame


def test_command_line(tmp_path, capsys):
    path = save(tmp_path / "a.log", healthy() + [reply(3.5, 0x41, 0x05, 160)])
    assert main(["evidence", str(path)]) == 0
    assert "Coolant reached 120 °C" in capsys.readouterr().out
    assert main(["evidence", str(path)]) == 1  # never overwrites
    assert main(["verify", str(tmp_path / "a-evidence.zip"), "--log", str(path)]) == 0
    assert main(["verify", str(tmp_path / "missing.zip")]) == 1
