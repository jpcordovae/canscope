import time

import pytest

dpg = pytest.importorskip("dearpygui.dearpygui")

from canscope import gui  # noqa: E402
from canscope.analysis import ByteSignal, TxEntry  # noqa: E402
from canscope.frame import CanFrame, Direction  # noqa: E402


def test_formatting_helpers():
    f = CanFrame(0x123, b"AB\x00", direction=Direction.TX)
    assert gui.format_data(f) == "41 42 00" and gui.format_data(f, hex_mode=False) == " 65  66   0"
    assert gui.format_ascii(f) == "AB."
    assert gui.frame_type(CanFrame(0, is_error=True)) == "ERR" and gui.frame_type(f) == "CAN"
    assert gui.format_time(10.5, "Relative", 10.0, None) == "0.500000"
    assert gui.format_time(10.5, "Delta", 0.0, 10.25) == "0.250000"
    assert gui.matches_search(f, "0x123") and gui.matches_search(f, "41 42") and not gui.matches_search(f, "7E8")
    assert gui.frame_color(f) == gui.COLOR_TX


def test_id_list_copy_format_round_trip():
    keys = [(0x0C0, False), (0x18FEF100, True), (0x7FF, False), (0x5, True)]
    text = gui.format_id_list(keys)
    assert text == "0C0, 18FEF100, 7FF, 00000005"
    assert gui.parse_id_list(text) == keys
    assert gui.parse_id_list("0x123;0x7e8\n18feF100 123") == [(0x123, False), (0x7E8, False), (0x18FEF100, True)]
    assert gui.parse_id_list("") == []
    with pytest.raises(ValueError):
        gui.parse_id_list("hello")
    with pytest.raises(ValueError):
        gui.parse_id_list("3FFFFFFF")


def test_build_and_run_headless(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # Record writes its log into the working directory
    dpg.create_context()
    app = gui.AnalyzerApp()
    try:
        app.build()
        app.start_demo()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and len(app.m.stats.by_id) < 5:
            app.frame(force=True)
            time.sleep(0.02)
        assert app.m.online
        assert dpg.is_item_shown(app._chrono_rows[0][0])
        app.set_trace_mode("Fixed")
        app.frame(force=True)
        assert len(app._fixed_rows) >= 5
        assert app._fixed_keys == sorted(app._fixed_keys)
        # IDs tab: select two IDs, copy, paste into Graphics, plot their bytes
        assert len(app._id_rows) >= 5 and app._id_keys == sorted(app._id_keys)
        app.select_ids(True, [(0x0C0, False), (0x0CF00400, True)])
        assert app.copy_ids() == [(0x0C0, False), (0x0CF00400, True)]
        assert app.paste_ids() == [(0x0C0, False), (0x0CF00400, True)]
        assert dpg.get_value("sig_id") == "C0" and not dpg.get_value("sig_ext")
        app._on_pasted_id_selected(None, "0CF00400")
        assert dpg.get_value("sig_id") == "CF00400" and dpg.get_value("sig_ext")
        assert app.plot_bytes(app.pasted_ids) == 16  # 'one plot per ID' is on by default
        assert len(app._plots) == 2
        assert {e["plot"] for n, e in app._signals.items() if n.startswith("0C0.")} == {0}
        assert {e["plot"] for n, e in app._signals.items() if n.startswith("0CF00400.")} == {1}
        assert "0CF00400.b3" in app._signals and app.plot_bytes(app.pasted_ids) == 0
        app.frame(force=True)  # follow mode sets the view
        # more plots, then remove one: its signals move up and keep their data
        assert app.add_plot() == 3 and app.remove_plot() == 2 and app.remove_plot() == 1
        assert {e["plot"] for e in app._signals.values()} == {0}
        assert all(len(e["xs"]) > 0 for e in app._signals.values())
        # zoom/pan must not be overridden: follow off releases the axes, fit works, cursors stop follow
        app.set_follow(False)
        assert not app.is_live() and dpg.get_item_label("btn_live") == "Resume live"
        app.fit_plots()
        app.set_follow(True)
        dpg.set_value("cursors", True)
        app._on_cursors(None, True)
        assert not app.follow
        app._on_cursor_moved(app._plots[0]["cursors"][1], None, 1)
        dpg.set_value("cursors", False)
        app._on_cursors(None, False)
        app.remove_all_signals()
        assert not app._signals
        app.add_signal(ByteSignal("rpm", 0x0C0, 0, 2))
        app.add_tx(TxEntry(0x321, b"\x01\x02", name="probe"))
        app._tx_send(app.m.transmit.entries[0].uid)
        time.sleep(0.05)
        app.frame(force=True)
        assert len(app._signals["rpm"]["xs"]) > 0
        assert app.m.transmit.entries[0].sent == 1
        app.clear()
        app.frame(force=True)
        assert all(r["count"] <= 5 for r in app._fixed_rows.values())  # restarted (demo keeps sending)
        app.toggle_logging()
        app.toggle_logging()
        app.disconnect()
        assert not app.m.online and app.demo is None
    finally:
        app.shutdown()
        dpg.destroy_context()


def test_signals_diagnostics_and_y_scale(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    dpg.create_context()
    app = gui.AnalyzerApp()
    try:
        app.build()
        app.start_demo()

        def pump(cond, seconds=3.0):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                app.frame(force=True)
                if cond():
                    return True
                time.sleep(0.02)
            return False

        assert pump(lambda: len(app.m.stats.by_id) >= 5)
        # vehicle selector -> demo DBC -> signals with live values -> plot selected
        sp = app.signals_panel
        dpg.set_value("veh_make", "canscope")
        sp._on_make(None, "canscope")
        sp.load_selected_vehicle()
        assert len(sp.rows) == 13
        assert pump(lambda: dpg.get_value(sp.rows[0]["value"]) != "")
        sp.select(True, ["EngineData.EngineSpeed", "EngineData.CoolantTemp"])
        assert sp.plot_selected() == 2
        assert dpg.get_value("centre_tabs") in ("tab_graphics", dpg.get_alias_id("tab_graphics"))
        rpm = app._signals["EngineData.EngineSpeed"]
        assert pump(lambda: rpm["min"] is not None and rpm["max"] > rpm["min"])
        # Y scale: hold (default) uses captured min/max; freeze -> manual; reset
        assert app._ymode(rpm["plot"], rpm["axis"])["mode"] == "Hold min/max"
        assert app.captured_range(rpm["plot"], rpm["axis"])[0] >= 500
        dpg.set_value("sig_plot", str(rpm["plot"] + 1))
        dpg.set_value("sig_axis", str(rpm["axis"]))
        app.freeze_yscale()
        cfg = app._ymode(rpm["plot"], rpm["axis"])
        assert cfg["mode"] == "Manual" and cfg["min"] == rpm["min"]
        app.set_yscale(rpm["plot"], rpm["axis"], "Auto")
        app.reset_minmax()
        assert rpm["min"] == rpm["max"]
        app.frame(force=True)
        # move a signal, copy/paste signals, plot IDs directly from the IDs tab
        app.move_signal("EngineData.CoolantTemp", plot=1, axis=2)
        assert app._signals["EngineData.CoolantTemp"]["plot"] == 0
        assert app._signals["EngineData.CoolantTemp"]["axis"] == 2
        sp.select(False)
        sp.select(True, ["WheelSpeeds.WheelSpeedFL"])
        sp.copy_selected()
        assert app.paste() == 1 and "WheelSpeeds.WheelSpeedFL" in app._signals
        app.select_ids(True, [(0x2F0, False)])
        assert app.plot_selected_ids() == 4
        # OBD-II through the GUI
        diag = app.diag
        diag.obd.read_dtcs()
        diag.obd.read_vin()
        dpg.set_value(diag.rows[0x0C]["sel"], True)
        assert diag.plot_selected() == 1
        assert pump(lambda: diag.obd.state.vin and diag.obd.state.dtcs.get("stored") and 0x0C in diag.obd.state.values)
        app.frame(force=True)
        assert "OBD.Engine speed" in app._signals
        assert dpg.get_item_children("obd_dtcs", 1)
        app.values_panel.refresh()
        assert len(app.values_panel._cells) == len(app._signals)
        # an unlisted car: rank databases against the capture, load the best, save it as my vehicle
        monkeypatch.setenv("APPDATA", str(tmp_path))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        matches = sp.find_matching()
        assert matches and matches[0].path.endswith("demo.dbc")
        sp.load_path(matches[0].path)
        assert sp.current_paths == [matches[0].path] and len(sp.rows) == 13
        for tag, value in (("sv_make", "Toyota"), ("sv_model", "Yaris Sport"), ("sv_from", 2012), ("sv_to", 2012)):
            dpg.set_value(tag, value)
        sp._save_vehicle()
        assert sp.catalog.find("Toyota", "Yaris Sport", 2012) is not None
        sp._on_vehicle_search(None, "yaris sport 2012")
        assert any("Yaris Sport" in label for label in sp._hits)
        # Drive tab: phone receiver, live GPS track, record next to the CAN log, trip analysis
        from canscope.sensors import GpsFix

        dpg.set_value("phone_port", 0)
        app.drive.toggle_phone()
        assert app.drive.phone is not None and app.drive.phone.running and "URL" in dpg.get_value("phone_url")
        app.toggle_logging()
        now = time.time()
        for i in range(30):
            app.drive.hub.add(GpsFix(now + i, -33.0, -71.6 + i * 0.0002, speed=15.0 + i, accuracy=5.0))
        app.toggle_logging()
        assert (tmp_path / app.m.log_path.name.replace(".log", ".sensors.jsonl")).stat().st_size > 0
        app.drive.refresh()
        assert dpg.get_value("track_series")[0]
        report = app.drive.analyze()
        assert "Distance" in report.metrics
        app.drive.toggle_phone()
        assert app.drive.phone is None
    finally:
        app.shutdown()
        dpg.destroy_context()


def test_settings_survive_a_restart(isolated_config):
    from canscope.settings import load_settings

    dpg.create_context()
    app = gui.AnalyzerApp()
    try:
        app.build()
        dpg.set_value("uri", "slcan://COM10")
        dpg.set_value("bitrate", "250000")
        dpg.set_value("listen_only", True)
        app.show_panel("bottom", False)
        app.show_setup(False)
        assert not dpg.is_item_shown("graph_setup") and dpg.get_item_label("btn_setup") == "Show setup"
        assert app.signals_panel.select_vehicle("canscope", "Demo vehicle", 2024)
    finally:
        app.shutdown()
        dpg.destroy_context()
    saved = load_settings()
    assert saved["uri"] == "slcan://COM10" and saved["bitrate"] == 250000
    assert saved["vehicle"] == ["canscope", "Demo vehicle", 2024]
    dpg.create_context()
    app = gui.AnalyzerApp()
    try:
        app.build()
        assert dpg.get_value("uri") == "slcan://COM10" and dpg.get_value("bitrate") == "250000"
        assert not dpg.is_item_shown("bottom") and dpg.is_item_shown("right")
        assert dpg.get_value("veh_model") == "Demo vehicle" and len(app.signals_panel.rows) == 13
        assert app.current_uri() == "slcan://COM10?bitrate=250000&listen_only=1"
    finally:
        app.shutdown()
        dpg.destroy_context()


def test_plotting_many_signals_is_capped_and_fast():
    dpg.create_context()
    app = gui.AnalyzerApp()
    try:
        app.build()
        now = time.time()
        app.m.start_time = now
        app.m._add([CanFrame(0x100 + i % 10, bytes(8), timestamp=now + i * 0.001) for i in range(100_000)])
        signals = [ByteSignal(f"s{i}", 0x100 + i % 10, i % 8, 1) for i in range(100)]
        start = time.perf_counter()
        assert app.plot_items(signals) == gui.MAX_SIGNALS
        assert time.perf_counter() - start < 10
        assert all(len(e["xs"]) > 0 for e in app._signals.values())
        assert "limit" in app.m.console[-1][2]
        with pytest.raises(ValueError):
            app.add_signal(ByteSignal("extra", 0x100, 0, 1))
    finally:
        app.shutdown()
        dpg.destroy_context()


def test_resume_live_and_zoom_section():
    dpg.create_context()
    app = gui.AnalyzerApp()
    try:
        app.build()
        now = time.time()
        app.m.start_time = now

        def feed(first, last):  # 10 ms cycle, value = tenths of a second
            app.m._add([CanFrame(0x100, bytes([i // 10 % 256]), timestamp=now + i * 0.01) for i in range(first, last)])
            app.frame(force=True)

        feed(0, 1001)
        app.add_signal(ByteSignal("v", 0x100, 0, 1))
        app.add_plot()
        app.frame(force=True)
        # whatever stopped the view, one action resumes it
        app.set_paused(True)
        app.set_follow(False)
        assert dpg.get_item_label("btn_live") == "Resume live"
        app.toggle_live()
        assert app.is_live() and not dpg.get_value("pause") and dpg.get_item_label("btn_live") == "LIVE"
        # the zoom plot holds only the section (plus one sample on each side); the main plots stay live
        sec = app.section
        sec.enable(True)
        sec.set_range(4.0, 2.0)
        assert (sec.lo, sec.hi) == (2.0, 4.0) and app.is_live()
        xs = dpg.get_value(sec._series["v"])[0]
        assert 1.98 <= xs[0] <= 2.0 and 4.0 <= xs[-1] <= 4.021
        assert len(app._signals["v"]["xs"]) == 1001
        # dragging the shaded window on any main plot moves the section and all the windows
        dpg.set_value(app._plots[1]["window"], (5.0, 0.0, 6.0, 1.0))
        sec._on_window_moved(app._plots[1]["window"])
        assert (sec.lo, sec.hi) == (5.0, 6.0)
        assert list(dpg.get_value(app._plots[0]["window"]))[0] == 5.0
        app._on_plot_interaction()
        assert app.is_live()
        sec.dragging = False
        # fixed by default; with 'Move with live' it keeps its distance from the newest sample
        feed(1001, 1101)
        assert (sec.lo, sec.hi) == (5.0, 6.0)
        dpg.set_value("sec_live", True)
        sec._remember_distance()
        feed(1101, 1201)
        assert sec.lo == pytest.approx(6.0, abs=1e-3) and sec.hi == pytest.approx(7.0, abs=1e-3)
        # typed range, plots added or removed, a signal moved elsewhere, and clearing while it is open
        dpg.set_value("sec_from", 1.0)
        dpg.set_value("sec_len", 0.5)
        sec._on_typed()
        assert sec.hi == pytest.approx(1.5)
        app.add_plot()
        app.move_signal("v", plot=3, axis=2)
        app.frame(force=True)
        assert not sec._series
        dpg.set_value("sec_plot", "3")
        sec.refresh_data()
        assert list(sec._series) == ["v"]
        app.remove_plot()
        app.frame(force=True)
        assert dpg.get_value("sec_plot") == "2" and list(sec._series) == ["v"]
        sec.go_to()
        assert not app.is_live()
        app.clear()
        app.remove_all_signals()
        app.frame(force=True)
        sec.enable(False)
        assert not dpg.is_item_shown("sec_view")
    finally:
        app.shutdown()
        dpg.destroy_context()


def test_trace_shows_message_names_and_signals():
    from pathlib import Path

    from canscope.dbc import load_dbc

    dpg.create_context()
    app = gui.AnalyzerApp()
    try:
        app.build()
        now = time.time()
        app.m.start_time = now
        ids = [0x0C0, 0x2F0, 0x555]
        app.m._add([CanFrame(ids[i % 3], bytes(8), timestamp=now + i * 0.001) for i in range(600)])
        name_cell, detail, values = 1 + gui.CHRONO_NAME, -2, -1
        rows = app._chrono_rows

        def row_of(frame_id):
            return next(i for i, f in enumerate(app._chrono_frames) if f.arbitration_id == frame_id)

        app.frame(force=True)
        assert dpg.get_item_label(rows[0][name_cell]) == ""  # no database yet
        app.signals_panel.set_database(load_dbc(Path(gui.__file__).parent / "data" / "demo.dbc"), "demo")
        app.frame(force=True)
        i, unknown = row_of(0x0C0) + 30, row_of(0x555)  # IDs repeat every 3 rows
        assert dpg.get_item_label(rows[i][name_cell]) == "+ EngineData"
        assert dpg.get_item_label(rows[unknown][name_cell]) == ""
        # click one row: only that frame opens, and it stays open while rows scroll
        frame = app._chrono_frames[i]
        app._on_trace_row(rows[i][name_cell], True, i)
        app.frame(force=True)
        assert dpg.is_item_shown(rows[i][detail]) and "EngineSpeed" in dpg.get_value(rows[i][detail])
        assert dpg.get_value(rows[i][values]).startswith("0 rpm")
        assert sum(dpg.is_item_shown(r[detail]) for r in rows) == 1
        app.m._add([CanFrame(0x555, b"", timestamp=now + 1)] * 3)
        app.frame(force=True)
        assert app._chrono_frames[i - 3] is frame and dpg.is_item_shown(rows[i - 3][detail])
        # paused: opening a row or searching must not jump to newer frames
        app.set_paused(True)
        app.frame(force=True)
        shown = list(app._chrono_frames)
        app.m._add([CanFrame(0x555, b"", timestamp=now + 2)] * 900)
        app.toggle_row(shown[40])
        app.frame(force=True)
        assert all(a is b for a, b in zip(app._chrono_frames, shown, strict=True))
        app.toggle_row(shown[40])
        app.set_paused(False)
        app.m._add([CanFrame(ids[i % 3], bytes(8), timestamp=now + 3 + i * 0.001) for i in range(390)] + [frame])
        # every row, then close one of them
        app.show_signals(True)
        app.toggle_row(frame)
        app.frame(force=True)
        known = sum(f.arbitration_id != 0x555 for f in app._chrono_frames)
        assert sum(dpg.is_item_shown(r[detail]) for r in rows) == known - 1
        # search by message or signal name
        app._set("search", "coolant")
        app.frame(force=True)
        assert {f.arbitration_id for f in app._chrono_frames} == {0x0C0}
        app._set("search", "")
        # Fixed view: same behaviour, and display options apply without new frames
        app.set_trace_mode("Fixed")
        app.frame(force=True)
        fixed = app._fixed_rows[(0x0C0, False)]
        assert dpg.is_item_shown(fixed["details"][0]) and dpg.get_item_label(fixed["name"]) == "- EngineData"
        app._on_trace_row(fixed["name"], True, (0x0C0, False))
        app._set("hex_mode", False)
        app.frame(force=True)
        assert not dpg.is_item_shown(fixed["details"][0])
        assert dpg.get_value(fixed["cells"][gui.FIXED_DATA]).split() == ["0"] * 8
        # clearing or opening a log while paused shows the new content
        app.set_trace_mode("Chronological")
        app.set_paused(True)
        app.clear()
        app.m._add([CanFrame(0x0C0, bytes(8), timestamp=now)] * 5)
        app.dirty = True
        app.frame(force=True)
        assert len(app._chrono_frames) == 5
        app.clear()
        app.frame(force=True)
    finally:
        app.shutdown()
        dpg.destroy_context()
