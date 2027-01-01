"""canscope analyzer GUI (Dear ImGui through Dear PyGui).

Layout (see docs/UI_SPEC.md):
    toolbar:  device URI, bit rate, listen-only, connect, demo, record, open log, pause, clear
    left:     detected hardware, drivers, filters
    centre:   Trace (chronological / fixed per ID) and Graphics tabs
    right:    bus statistics
    bottom:   transmit list and console
    status:   measurement state, rate, history, dropped, logging
"""

from __future__ import annotations

import bisect
import faulthandler
import itertools
import os
import re
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

import dearpygui.dearpygui as dpg

from . import __version__
from .analysis import ByteSignal, Measurement, TxEntry, compose_uri, parse_id_ranges
from .analysis.demo import DemoNetwork
from .drivers import detect_devices, drivers
from .frame import CanFrame, Direction
from .gui_drive import DrivePanel
from .gui_panels import DiagnosticsPanel, SignalsPanel, ValuesPanel
from .gui_section import HOLD_FRAMES, ZoomSection
from .gui_style import CAPTION, build_themes, button, caption, divider
from .logfile import write_log
from .settings import load_settings, save_settings

TRACE_ROWS = 400
SCAN_LIMIT = 100_000
REFRESH_S = 0.1
STATS_REFRESH_S = 0.25
CHANGE_HIGHLIGHT_S = 0.5
MAX_POINTS = 50_000
MAX_PLOTS = 8
STATUS_H = 30
BOTTOM_H = 206  # bottom panel and status bar
RIGHT_W = 270
SETUP_W = 292
PANELS = {"left": "Hardware and filter", "right": "Bus statistics", "bottom": "Transmit / Values / Console"}
MAX_SIGNALS = 64  # lines in Graphics; hundreds are unreadable and slow
ID_TOKEN = re.compile(r"^(0x)?([0-9A-Fa-f]{3}|[0-9A-Fa-f]{8})$")
Y_AXIS_KINDS = (dpg.mvYAxis, dpg.mvYAxis2, dpg.mvYAxis3)
CURSOR_COLORS = ((255, 210, 80, 255), (80, 200, 255, 255))
Y_MODES = ("Hold min/max", "Auto", "Manual")
BITRATES = ["10000", "20000", "50000", "100000", "125000", "250000", "500000", "800000", "1000000"]

COLOR_TEXT = (230, 230, 230, 255)
COLOR_TX = (110, 180, 255, 255)
COLOR_ERROR = (255, 95, 95, 255)
COLOR_CHANGED = (255, 210, 80, 255)
COLOR_DIM = (150, 150, 150, 255)
COLOR_OK = (120, 220, 120, 255)

CHRONO_COLUMNS = [("Time", 85), ("Chn", 45), ("ID", 75), ("Name", 138), ("Dir", 28), ("Type", 40), ("DLC", 28),
                  ("Data", 0), ("ASCII", 70)]
# what identifies a message and its content first; the details that may not fit in a small window last
FIXED_COLUMNS = [("ID", 75), ("Name", 160), ("Data", 190), ("Cycle ms", 65), ("Min", 48), ("Max", 48), ("Count", 60),
                 ("Time", 85), ("Dir", 28), ("Type", 40), ("DLC", 0)]
IDS_COLUMNS = [("ID", 110), ("Frame", 50), ("DLC", 40), ("Count", 80), ("Cycle ms", 80), ("Dir", 36),
               ("Last data", 0)]

CHRONO_NAME = [label for label, _ in CHRONO_COLUMNS].index("Name")
FIXED_NAME = [label for label, _ in FIXED_COLUMNS].index("Name")
FIXED_DATA = [label for label, _ in FIXED_COLUMNS if label != "Name"].index("Data")

IdKey = tuple[int, bool]  # (arbitration id, is extended)


# -- formatting helpers (pure, unit-tested) ------------------------------------------------------
def format_id_list(keys: list[IdKey]) -> str:
    """[(0x0C0, False), (0x18FEF100, True)] -> '0C0, 18FEF100' (candump convention: 8 digits = extended)."""
    return ", ".join(f"{i:08X}" if ext else f"{i:03X}" for i, ext in keys)


def parse_id_list(text: str) -> list[IdKey]:
    """Inverse of format_id_list; accepts commas, spaces, semicolons, new lines and 0x prefixes."""
    keys: list[IdKey] = []
    for token in text.replace(",", " ").replace(";", " ").split():
        token = token[2:] if token.lower().startswith("0x") else token
        value = int(token, 16)
        extended = len(token) > 3 or value > 0x7FF
        if value > (0x1FFFFFFF if extended else 0x7FF):
            raise ValueError(f"ID {token} out of range")
        if (value, extended) not in keys:
            keys.append((value, extended))
    return keys



def frame_type(frame: CanFrame) -> str:
    if frame.is_error:
        return "ERR"
    if frame.is_remote:
        return "RTR"
    return "FD" if frame.is_fd else "CAN"


def format_data(frame: CanFrame, hex_mode: bool = True) -> str:
    if frame.is_error:
        return "error frame"
    if frame.is_remote:
        return "remote request"
    return " ".join(f"{b:02X}" if hex_mode else f"{b:3d}" for b in frame.data)


def format_ascii(frame: CanFrame) -> str:
    return "".join(chr(b) if 32 <= b < 127 else "." for b in frame.data)


def format_time(ts: float, mode: str, start: float, previous: float | None) -> str:
    if mode == "Absolute":
        return datetime.fromtimestamp(ts).strftime("%H:%M:%S.%f")[:-2]
    if mode == "Delta":
        return f"{0.0 if previous is None else ts - previous:.6f}"
    return f"{ts - start:.6f}"


def matches_search(frame: CanFrame, query: str) -> bool:
    if not query:
        return True
    q = query.strip().upper()
    q = q[2:] if q.startswith("0X") else q
    data = frame.data.hex().upper()
    return q in frame.id_text or q.replace(" ", "") in data or q in frame_type(frame)


def frame_color(frame: CanFrame) -> tuple[int, int, int, int]:
    if frame.is_error:
        return COLOR_ERROR
    return COLOR_TX if frame.direction is Direction.TX else COLOR_TEXT


def _find_font() -> str | None:
    candidates = [
        os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "consola.ttf"),
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/System/Library/Fonts/Menlo.ttc",
    ]
    return next((p for p in candidates if os.path.isfile(p)), None)


class AnalyzerApp:
    def __init__(self, measurement: Measurement | None = None) -> None:
        self.m = measurement or Measurement()
        self.demo: DemoNetwork | None = None
        self.paused = False
        self._paused_at: int | None = None  # frames captured when the view was paused
        self.trace_mode = "Chronological"
        self.time_mode = "Relative"
        self.hex_mode = True
        self.search = ""
        self.dirty = True
        self._last_refresh = 0.0
        self._last_stats = 0.0
        self._seen_appended = -1
        self._console_len = 0
        self._chrono_rows: list[list[int | str]] = []
        self._chrono_colors: list[tuple] = []
        self._fixed_rows: dict[tuple[int, bool], dict] = {}
        self._fixed_keys: list[tuple[int, bool]] = []
        self._signals: dict[str, dict] = {}
        self._devices: list[str] = []
        self._id_rows: dict[IdKey, dict] = {}
        self._id_keys: list[IdKey] = []
        self.id_clipboard: list[IdKey] = []
        self.pasted_ids: list[IdKey] = []
        self._plots: list[dict] = []
        self.follow = True
        self._held_x: dict[int, int] = {}  # X axis -> frames until the mouse can move it again
        self._cursor = [0.0, 0.0]
        self._yscale: dict[tuple[int, int], dict] = {}  # (plot index, axis 1..3) -> {"mode", "min", "max"}
        self.clipboard: list = []  # IDs (IdKey) and/or plottable signals
        self.database = None
        self._show_signals = False
        self._toggled: dict = {}  # rows opened (or closed, when all are open) by hand; frames are kept by id()
        self._chrono_frames: list[CanFrame] = []
        self._details: dict[int, tuple[CanFrame, tuple[str, str]]] = {}
        self._details_db = None
        self._name_hits: tuple = (None, "", frozenset())
        self.settings = load_settings()
        self.m.subscribe(self._on_frames)
        self.signals_panel = SignalsPanel(self)
        self.diag = DiagnosticsPanel(self)
        self.values_panel = ValuesPanel(self)
        self.drive = DrivePanel(self)
        self.section = ZoomSection(self)

    # ===========================================================================================
    # build
    # ===========================================================================================
    def build(self) -> None:
        font = _find_font()
        if font:
            with dpg.font_registry():
                dpg.bind_font(dpg.add_font(font, 15))
        build_themes()
        with dpg.file_dialog(directory_selector=False, show=False, callback=self._on_open_log, tag="dlg_open",
                             width=640, height=420):
            dpg.add_file_extension(".log", color=(120, 220, 120, 255))
            dpg.add_file_extension(".*")
        with dpg.file_dialog(directory_selector=False, show=False, callback=self._on_save_trace, tag="dlg_save",
                             width=640, height=420, default_filename="trace"):
            dpg.add_file_extension(".log")

        with dpg.window(tag="main", no_scrollbar=True):
            self._build_menu()
            self._build_toolbar()
            with dpg.group(horizontal=True):
                with dpg.child_window(width=250, height=-BOTTOM_H, tag="left"):
                    self._build_left()
                with dpg.child_window(width=-RIGHT_W - 8, height=-BOTTOM_H, tag="centre", border=False):
                    self._build_centre()
                with dpg.child_window(width=-1, height=-BOTTOM_H, tag="right"):
                    self._build_stats()
            with dpg.child_window(height=-STATUS_H, tag="bottom", border=False):
                with dpg.tab_bar():
                    with dpg.tab(label="Transmit"):
                        self._build_transmit()
                    with dpg.tab(label="Values"):
                        self.values_panel.build()
                    with dpg.tab(label="Console", tag="tab_console"):
                        dpg.add_child_window(tag="console", height=-1, border=False)
            dpg.add_text("", tag="status", color=COLOR_DIM)
        with dpg.handler_registry():
            dpg.add_mouse_wheel_handler(callback=self._on_plot_interaction)
            dpg.add_mouse_drag_handler(button=dpg.mvMouseButton_Left, callback=self._on_plot_interaction)
            dpg.add_mouse_drag_handler(button=dpg.mvMouseButton_Right, callback=self._on_plot_interaction)
            dpg.add_key_press_handler(dpg.mvKey_C, callback=lambda: self._on_shortcut("copy"))
            dpg.add_key_press_handler(dpg.mvKey_V, callback=lambda: self._on_shortcut("paste"))
            dpg.add_key_press_handler(dpg.mvKey_End, callback=self._on_end_key)
        self.refresh_devices()
        self.apply_settings()
        self._update_connect_button()
        self.m.info(f"canscope {__version__} - connect a device or start the demo network")



    def _build_menu(self) -> None:
        with dpg.menu_bar():
            with dpg.menu(label="File"):
                dpg.add_menu_item(label="Open log (offline analysis)...", callback=lambda: dpg.show_item("dlg_open"))
                dpg.add_menu_item(label="Save trace as...", callback=lambda: dpg.show_item("dlg_save"))
                dpg.add_separator()
                dpg.add_menu_item(label="Exit", callback=lambda: dpg.stop_dearpygui())
            with dpg.menu(label="Measurement"):
                dpg.add_menu_item(label="Connect / disconnect", callback=self.toggle_connect)
                dpg.add_menu_item(label="Start demo network", callback=self.start_demo)
                dpg.add_menu_item(label="Start / stop logging", callback=self.toggle_logging)
                dpg.add_menu_item(label="Clear", callback=self.clear)
            with dpg.menu(label="View"):
                for name, label in PANELS.items():
                    dpg.add_menu_item(label=label, tag=f"view_{name}", check=True, default_value=True, user_data=name,
                                      callback=lambda s, v, u: self.show_panel(u, v))

    def _build_toolbar(self) -> None:
        with dpg.group(horizontal=True):
            caption("Connection")
            dpg.add_input_text(tag="uri", width=230, hint="slcan://COM5, socketcan://can0, virtual://demo",
                               default_value="virtual://demo")
            dpg.add_combo(BITRATES, tag="bitrate", default_value="500000", width=95)
            with dpg.tooltip("bitrate"):
                dpg.add_text("Bit rate (bit/s)")
            dpg.add_checkbox(label="Listen only", tag="listen_only")
            button("Connect", self.toggle_connect, "primary", tag="btn_connect", width=95)
            button("Demo", self.start_demo, tip="Simulated network: no hardware needed")
            divider()
            caption("Log")
            button("Record", self.toggle_logging, tag="btn_record", width=80)
            button("Open...", lambda: dpg.show_item("dlg_open"), tip="Open a recorded log for offline analysis")
            divider()
            caption("Display")
            dpg.add_checkbox(label="Pause", tag="pause", callback=lambda s, v: self.set_paused(v))
            with dpg.tooltip("pause"):
                dpg.add_text("Freezes every view; capture continues")
            button("Clear", self.clear, "danger", tip="Deletes the captured frames from memory")

    def show_panel(self, name: str, show: bool) -> None:
        """Shows or hides one of PANELS; the centre takes the free room."""
        dpg.set_value(f"view_{name}", show)
        dpg.configure_item(name, show=show)
        if name == "right":
            dpg.configure_item("centre", width=-RIGHT_W - 8 if show else -1)
        elif name == "bottom":
            for panel in ("left", "centre", "right"):
                dpg.configure_item(panel, height=-BOTTOM_H if show else -STATUS_H)

    def _build_left(self) -> None:
        caption("Hardware")
        dpg.add_listbox([], tag="devices", num_items=4, width=-1, callback=self._on_device_selected)
        dpg.add_button(label="Detect hardware", width=-1, callback=self.refresh_devices)
        with dpg.collapsing_header(label="Drivers", default_open=False):
            for name, cls in sorted(drivers().items()):
                ok, reason = cls.is_available()
                dpg.add_text(f"{'+' if ok else '-'} {name}", color=COLOR_TEXT if ok else COLOR_DIM)
                with dpg.tooltip(dpg.last_item()):
                    dpg.add_text(cls.description + ("" if ok else f"\nunavailable: {reason}"), wrap=320)
        dpg.add_separator()
        caption("Filter")
        dpg.add_radio_button(["Pass", "Stop"], tag="filter_mode", horizontal=True, default_value="Pass",
                             callback=self._on_filter)
        dpg.add_input_text(tag="filter_ids", width=-1, hint="IDs (hex): 100-1FF, 7E8", callback=self._on_filter)
        with dpg.group(horizontal=True):
            dpg.add_checkbox(label="Rx", tag="f_rx", default_value=True, callback=self._on_filter)
            dpg.add_checkbox(label="Tx", tag="f_tx", default_value=True, callback=self._on_filter)
            dpg.add_checkbox(label="Errors", tag="f_err", default_value=True, callback=self._on_filter)
        dpg.add_text("", tag="filter_msg", color=COLOR_ERROR, wrap=230)

    def _build_centre(self) -> None:
        with dpg.tab_bar(tag="centre_tabs"):
            with dpg.tab(label="Trace", tag="tab_trace"):
                with dpg.group(horizontal=True):
                    dpg.add_radio_button(["Chronological", "Fixed"], horizontal=True, default_value="Chronological",
                                         callback=lambda s, v: self.set_trace_mode(v), tag="trace_mode")
                    dpg.add_spacer(width=8)
                    dpg.add_combo(["Relative", "Absolute", "Delta"], default_value="Relative", width=95,
                                  tag="time_mode", callback=lambda s, v: self._set("time_mode", v))
                    dpg.add_combo(["Hex", "Dec"], default_value="Hex", width=60, tag="num_mode",
                                  callback=lambda s, v: self._set("hex_mode", v == "Hex"))
                    dpg.add_checkbox(label="Show signals", tag="show_signals",
                                     callback=lambda s, v: self.show_signals(v))
                    with dpg.tooltip("show_signals"):
                        dpg.add_text("Decoded signals under every row. Click a row with a name to open or close "
                                     "only that one.\nNames need a vehicle or DBC file (Signals tab). For live "
                                     "values use Fixed; in Chronological, tick Pause first.")
                    dpg.add_input_text(hint="search ID / name / data", width=-1, tag="search",
                                       callback=lambda s, v: self._set("search", v))
                with dpg.child_window(tag="chrono_box", border=False):
                    self._build_chrono_table()
                with dpg.child_window(tag="fixed_box", border=False, show=False):
                    self._build_fixed_table()
            with dpg.tab(label="IDs", tag="tab_ids"):
                self._build_ids()
            with dpg.tab(label="Signals", tag="tab_signals"):
                self.signals_panel.build()
            with dpg.tab(label="Diagnostics", tag="tab_diag"):
                self.diag.build()
            with dpg.tab(label="Drive", tag="tab_drive"):
                self.drive.build()
            with dpg.tab(label="Graphics", tag="tab_graphics"):
                self._build_graphics()

    def _build_ids(self) -> None:
        with dpg.group(horizontal=True):
            button("Plot selected", lambda: self.plot_selected_ids(), "primary")
            dpg.add_button(label="Copy selected", callback=self.copy_ids)
            dpg.add_button(label="Select all", callback=lambda: self.select_ids(True))
            dpg.add_button(label="Select none", callback=lambda: self.select_ids(False))
        dpg.add_text("Click rows to select (Ctrl+C copies). Right-click a row to plot it.", tag="ids_msg",
                     color=COLOR_DIM)
        self._table("ids", IDS_COLUMNS)

    def _table(self, tag: str, columns: list[tuple[str, int]]) -> None:
        with dpg.table(tag=tag, header_row=True, resizable=True, row_background=True, borders_innerV=True,
                       scrollY=True, freeze_rows=1, clipper=True, policy=dpg.mvTable_SizingFixedFit, height=-1):
            for label, width in columns:
                if width:
                    dpg.add_table_column(label=label, width_fixed=True, init_width_or_weight=width)
                else:
                    dpg.add_table_column(label=label, width_stretch=True, init_width_or_weight=1.0)
        dpg.bind_item_theme(tag, "theme_compact_table")

    def _build_chrono_table(self) -> None:
        self._table("chrono", CHRONO_COLUMNS)
        for _ in range(TRACE_ROWS):
            with dpg.table_row(parent="chrono", show=False) as row:
                cells = self._trace_cells(CHRONO_COLUMNS, len(self._chrono_rows))
            self._chrono_rows.append([row, *cells])
            self._chrono_colors.append(COLOR_TEXT)

    def _trace_cells(self, columns: list[tuple[str, int]], row) -> list:
        """The cells of a Trace row, then two texts for its decoded signals: names (under the message name) and
        values (under the data). The Name cell is a selectable over the whole row: clicking the row opens it."""
        cells = []
        for label, _ in columns:
            if label == "Name":
                with dpg.group():
                    cells.append(dpg.add_selectable(label="", span_columns=True, user_data=row,
                                                    callback=self._on_trace_row))
                    names = dpg.add_text("", color=CAPTION, show=False)
            elif label == "Data":
                with dpg.group():
                    cells.append(dpg.add_text(""))
                    values = dpg.add_text("", color=CAPTION, show=False)
            else:
                cells.append(dpg.add_text(""))
        return [*cells, names, values]

    def _build_fixed_table(self) -> None:
        self._table("fixed", FIXED_COLUMNS)

    def _build_graphics(self) -> None:
        with dpg.group(horizontal=True):
            caption("Time")
            dpg.add_button(label="LIVE", tag="btn_live", width=100, callback=lambda: self.toggle_live())
            with dpg.tooltip("btn_live"):
                dpg.add_text("LIVE (green): the plots scroll with new data. Moving or zooming a plot stops them.\n"
                             "Resume live (amber): click, or press End, to go back to the newest data.\n"
                             "Capture never stops: nothing is lost while the view is stopped.")
            dpg.add_text("last")
            dpg.add_input_float(tag="follow_window", label="s", width=55, default_value=10.0, step=0,
                                format="%.0f", callback=lambda: self._set("dirty", True))
            with dpg.tooltip("follow_window"):
                dpg.add_text("Seconds shown while live; 0 shows everything captured")
            button("Fit all", self.fit_plots, tip="Shows everything captured and stops the view")
            divider()
            caption("Measure")
            dpg.add_checkbox(label="Cursors", tag="cursors", callback=self._on_cursors)
            self.section.build_toggle()
            divider()
            button("Hide setup", lambda: self.show_setup(not dpg.is_item_shown("graph_setup")), tag="btn_setup",
                   width=100, tip="Panel with the signals, plots and Y scales")
        self.section.build_controls()
        self._update_live_button()
        with dpg.group(horizontal=True):
            with dpg.child_window(tag="graph_area", width=-SETUP_W - 8, border=False, no_scrollbar=True):
                dpg.add_text("", tag="cursor_info", color=COLOR_CHANGED, wrap=0, show=False)
                dpg.add_group(tag="plots_box")
                self.section.build_plot()
            with dpg.child_window(tag="graph_setup", width=-1):
                self._build_graph_setup()
        self._rebuild_plots(1)

    def show_setup(self, show: bool) -> None:
        dpg.configure_item("graph_setup", show=show)
        dpg.configure_item("graph_area", width=-SETUP_W - 8 if show else -1)
        dpg.configure_item("btn_setup", label="Hide setup" if show else "Show setup")

    def _build_graph_setup(self) -> None:
        dpg.add_text("", tag="sig_msg", color=COLOR_ERROR, wrap=SETUP_W - 30, show=False)
        with dpg.collapsing_header(label="Signals", default_open=True):
            with dpg.child_window(height=96, tag="sig_box"):
                dpg.add_text("None yet. Plot them from the IDs,\nSignals or Diagnostics tab.", tag="sig_empty",
                             color=COLOR_DIM)
                dpg.add_group(tag="sig_list")
            with dpg.group(horizontal=True):
                button("Paste", self.paste, "primary", tip="Plots the copied IDs or signals (Ctrl+V)")
                button("Remove all", self.remove_all_signals, "danger")
            dpg.add_checkbox(label="one plot per ID / signal", tag="bytes_split", default_value=True)
            dpg.add_text("", tag="paste_msg", color=COLOR_DIM, wrap=SETUP_W - 30, show=False)
        with dpg.collapsing_header(label="Plots and Y scale", default_open=True):
            with dpg.group(horizontal=True):
                button("Add plot", lambda: self.add_plot())
                button("Remove plot", lambda: self.remove_plot(), "danger", tip="Removes the last plot; its signals "
                                                                                "move to the one above")
            with dpg.group(horizontal=True):
                dpg.add_text("Plot")
                dpg.add_combo(["1"], tag="sig_plot", default_value="1", width=50,
                              callback=lambda: self._sync_yscale_controls())
                dpg.add_text("Y axis")
                dpg.add_combo(["Auto", "1", "2", "3"], tag="sig_axis", default_value="Auto", width=70,
                              callback=lambda: self._sync_yscale_controls())
            with dpg.group(horizontal=True):
                dpg.add_text("Scale")
                dpg.add_combo(Y_MODES, tag="ys_mode", default_value=Y_MODES[0], width=-1,
                              callback=lambda: self.apply_yscale())
                with dpg.tooltip("ys_mode"):
                    dpg.add_text("Hold min/max: the axis spans every value seen so far (no jumping).\n"
                                 "Auto: follows the data in view; free zoom when not live.\n"
                                 "Manual: fixed min and max.")
            with dpg.group(horizontal=True):
                dpg.add_text("Min")
                dpg.add_input_float(tag="ys_min", width=75, step=0, format="%.6g")
                dpg.add_text("Max")
                dpg.add_input_float(tag="ys_max", width=75, step=0, format="%.6g", default_value=1.0)
            with dpg.group(horizontal=True):
                button("Apply", lambda: self.apply_yscale())
                button("Freeze", lambda: self.freeze_yscale(), tip="Manual scale at the captured min and max")
                button("Reset", lambda: self.reset_minmax(), tip="Forgets the captured min and max of every signal")
        with dpg.collapsing_header(label="Add a signal by hand", default_open=False):
            dpg.add_text("Goes to the plot and Y axis chosen above.", color=COLOR_DIM, wrap=SETUP_W - 30)
            dpg.add_combo([], tag="pasted_ids", width=140, label="pasted ID", callback=self._on_pasted_id_selected)
            with dpg.tooltip("pasted_ids"):
                dpg.add_text("Pick a pasted ID to fill the fields below")
            button("Plot all bytes of pasted IDs", lambda: self.plot_bytes(self.pasted_ids))
            dpg.add_input_text(tag="sig_name", width=140, label="name")
            with dpg.group(horizontal=True):
                dpg.add_input_text(tag="sig_id", hint="hex", width=140, label="ID")
                dpg.add_checkbox(label="Ext", tag="sig_ext")
            dpg.add_input_int(tag="sig_byte", label="first byte", width=140, default_value=0, min_value=0,
                              max_value=63, min_clamped=True, max_clamped=True)
            dpg.add_combo(["1", "2", "4"], tag="sig_len", default_value="1", width=140, label="bytes")
            dpg.add_combo(["big", "little"], tag="sig_order", default_value="big", width=140, label="byte order")
            dpg.add_checkbox(label="signed", tag="sig_signed")
            dpg.add_input_float(tag="sig_scale", label="scale", width=140, default_value=1.0, step=0, format="%.6g")
            dpg.add_input_float(tag="sig_offset", label="offset", width=140, default_value=0.0, step=0,
                                format="%.6g")
            button("Add signal", self._on_add_signal, "primary")

    # -- plots ---------------------------------------------------------------------------------
    def _rebuild_plots(self, count: int) -> None:
        """(Re)creates `count` stacked plots with a linked time axis and re-attaches every signal."""
        count = max(1, min(MAX_PLOTS, count))
        view = dpg.get_axis_limits(self._plots[0]["x"]) if self._plots and not self.follow else (0.0, 0.0)
        dpg.delete_item("plots_box", children_only=True)
        self._plots = []
        show_cursors = bool(dpg.get_value("cursors"))
        with dpg.subplots(count, 1, parent="plots_box", link_all_x=True, width=-1,
                          height=self.section.main_height, no_title=True, tag="plots_area"):
            for index in range(count):
                with dpg.plot(label=f"Plot {index + 1}") as plot:
                    dpg.add_plot_legend()
                    x = dpg.add_plot_axis(dpg.mvXAxis, label="time (s)" if index == count - 1 else "")
                    # Y2 / Y3 are created on demand (see _axis_of) so unused axes do not clutter the plot
                    ys = [dpg.add_plot_axis(dpg.mvYAxis, label="Y1"), None, None]
                    cursors = [dpg.add_drag_line(color=CURSOR_COLORS[c], vertical=True, show=show_cursors,
                                                 default_value=self._cursor[c], user_data=c,
                                                 callback=self._on_cursor_moved) for c in (0, 1)]
                    window = self.section.add_window()
                self._plots.append({"plot": plot, "x": x, "y": ys, "cursors": cursors, "window": window})
        for name, entry in self._signals.items():
            entry["plot"] = min(entry["plot"], count - 1)
            entry["series"] = dpg.add_line_series(entry["xs"], entry["ys"], parent=self._axis_of(entry),
                                                  label=self._series_label(entry))
            self._make_chip(name)
        labels = [str(n + 1) for n in range(count)]
        dpg.configure_item("sig_plot", items=labels)
        if dpg.get_value("sig_plot") not in labels:
            dpg.set_value("sig_plot", labels[-1])
        self.section.plots_changed()
        if view[1] > view[0]:  # a stopped view stays where it was
            self._hold_x(*view)
        self.dirty = True

    def _axis_of(self, entry: dict) -> int:
        plot = self._plots[entry["plot"]]
        n = entry["axis"] - 1
        if plot["y"][n] is None:
            plot["y"][n] = dpg.add_plot_axis(Y_AXIS_KINDS[n], label=f"Y{n + 1}", opposite=True, parent=plot["plot"])
        return plot["y"][n]

    @staticmethod
    def _axes(plot: dict) -> list[int]:
        return [plot["x"], *(y for y in plot["y"] if y is not None)]

    @staticmethod
    def _series_label(entry: dict) -> str:
        return f"{entry['signal'].name} (Y{entry['axis']})"

    def add_plot(self) -> int:
        if len(self._plots) >= MAX_PLOTS:
            dpg.set_value("sig_msg", f"at most {MAX_PLOTS} plots")
            return len(self._plots)
        self._rebuild_plots(len(self._plots) + 1)
        dpg.set_value("sig_plot", str(len(self._plots)))
        return len(self._plots)

    def remove_plot(self) -> int:
        """Removes the last plot; its signals move to the plot above."""
        if len(self._plots) > 1:
            self._rebuild_plots(len(self._plots) - 1)
        return len(self._plots)

    def set_follow(self, on: bool) -> None:
        self.follow = on
        self._update_live_button()
        if on:
            self.dirty = True
            return
        for index, plot in enumerate(self._plots):  # release what following had locked, so zoom and pan work
            dpg.set_axis_limits_auto(plot["x"])
            for n, axis in enumerate(plot["y"]):
                if axis is not None and self._ymode(index, n + 1)["mode"] == "Auto":
                    dpg.set_axis_limits_auto(axis)

    def is_live(self) -> bool:
        return self.follow and not self.paused

    def toggle_live(self) -> None:
        if self.is_live():
            self.set_follow(False)
        else:
            self.go_live()

    def go_live(self) -> None:
        """Back to the newest data, whatever stopped the view (mouse, cursors, Fit or Pause view)."""
        if self.paused:
            dpg.set_value("pause", False)
            self.set_paused(False)
        self.set_follow(True)

    def _update_live_button(self) -> None:
        live = self.is_live()
        dpg.configure_item("btn_live", label="LIVE" if live else "Resume live")
        dpg.bind_item_theme("btn_live", "theme_connected" if live else "theme_stopped")

    def newest(self) -> float | None:
        """Time of the newest plotted sample."""
        return max((e["xs"][-1] for e in self._signals.values() if e["xs"]), default=None)

    def x_view(self) -> tuple[float, float]:
        """The stretch of time the main plots show."""
        lo, hi = dpg.get_axis_limits(self._plots[0]["x"])
        if hi <= lo:  # not drawn yet
            xs = [x for e in self._signals.values() for x in e["xs"][-1:] + e["xs"][:1]]
            lo, hi = (min(xs), max(xs)) if xs else (0.0, 1.0)
        return lo, hi

    def show_x(self, lo: float, hi: float) -> None:
        """Stops the main plots on a stretch of time."""
        self.set_follow(False)
        self._hold_x(lo, hi)

    def _hold_x(self, lo: float, hi: float) -> None:
        """Sets the X range, then hands it back to the mouse once it has been drawn (see _release_x)."""
        self._held_x = {plot["x"]: HOLD_FRAMES for plot in self._plots}
        for axis in self._held_x:
            dpg.set_axis_limits(axis, lo, hi)

    def _release_x(self) -> None:
        if self.follow:
            self._held_x.clear()
        if not self._held_x or not dpg.is_item_visible(self._plots[0]["plot"]):
            return
        for axis in list(self._held_x):
            self._held_x[axis] -= 1
            if self._held_x[axis] <= 0:
                del self._held_x[axis]
                dpg.set_axis_limits_auto(axis)

    def fit_plots(self) -> None:
        self.set_follow(False)
        for index, plot in enumerate(self._plots):
            dpg.fit_axis_data(plot["x"])
            for n, axis in enumerate(plot["y"]):
                if axis is not None and self._ymode(index, n + 1)["mode"] == "Auto":
                    dpg.fit_axis_data(axis)

    # -- Y scale modes ---------------------------------------------------------------------------
    def _ymode(self, plot: int, axis: int) -> dict:
        return self._yscale.setdefault((plot, axis), {"mode": Y_MODES[0], "min": 0.0, "max": 1.0})

    def _selected_plot_axis(self) -> tuple[int, int]:
        plot = int(dpg.get_value("sig_plot") or 1) - 1
        axis = dpg.get_value("sig_axis")
        return plot, 1 if axis == "Auto" else int(axis)

    def _sync_yscale_controls(self) -> None:
        cfg = self._ymode(*self._selected_plot_axis())
        dpg.set_value("ys_mode", cfg["mode"])
        dpg.set_value("ys_min", cfg["min"])
        dpg.set_value("ys_max", cfg["max"])

    def set_yscale(self, plot: int, axis: int, mode: str, minimum: float | None = None,
                   maximum: float | None = None) -> None:
        """plot is 0-based, axis 1..3; mode one of Y_MODES."""
        if mode not in Y_MODES:
            raise ValueError(f"unknown Y mode {mode!r}")
        cfg = self._ymode(plot, axis)
        cfg["mode"] = mode
        if minimum is not None:
            cfg["min"] = minimum
        if maximum is not None:
            cfg["max"] = maximum
        if mode == "Manual" and cfg["max"] <= cfg["min"]:
            cfg["max"] = cfg["min"] + 1.0
        if mode == "Auto" and plot < len(self._plots) and self._plots[plot]["y"][axis - 1] is not None:
            dpg.set_axis_limits_auto(self._plots[plot]["y"][axis - 1])
        self.dirty = True

    def apply_yscale(self) -> None:
        plot, axis = self._selected_plot_axis()
        self.set_yscale(plot, axis, dpg.get_value("ys_mode"), dpg.get_value("ys_min"), dpg.get_value("ys_max"))
        self._sync_yscale_controls()

    def captured_range(self, plot: int, axis: int) -> tuple[float, float] | None:
        entries = [e for e in self._signals.values() if e["plot"] == plot and e["axis"] == axis
                   and e["min"] is not None]
        if not entries:
            return None
        return min(e["min"] for e in entries), max(e["max"] for e in entries)

    def freeze_yscale(self) -> None:
        plot, axis = self._selected_plot_axis()
        rng = self.captured_range(plot, axis)
        if rng is None:
            dpg.set_value("sig_msg", "no values captured on that plot/axis yet")
            return
        self.set_yscale(plot, axis, "Manual", *rng)
        self._sync_yscale_controls()

    def reset_minmax(self) -> None:
        for entry in self._signals.values():
            last = entry["ys"][-1] if entry["ys"] else None
            entry["min"] = entry["max"] = last
        self.dirty = True

    def _on_plot_interaction(self, *_) -> None:
        if self.section.dragging:
            return  # moving the zoom section leaves the main plots live
        if self.follow and any(dpg.is_item_hovered(p["plot"]) for p in self._plots):
            self.set_follow(False)

    def _build_stats(self) -> None:
        caption("Bus statistics")
        dpg.add_progress_bar(tag="load_bar", width=-1, overlay="load 0.0 %")
        with dpg.table(header_row=False, policy=dpg.mvTable_SizingStretchProp, tag="stats_table"):
            dpg.bind_item_theme(dpg.last_container(), "theme_compact_table")
            dpg.add_table_column(init_width_or_weight=1.3)
            dpg.add_table_column(init_width_or_weight=1.0)
            for key, label in [("load", "Bus load"), ("peak", "Peak load"), ("fps", "Frames/s"),
                               ("total", "Total frames"), ("std", "Std data"), ("ext", "Ext data"),
                               ("stdr", "Std remote"), ("extr", "Ext remote"), ("fd", "CAN FD"),
                               ("err", "Error frames"), ("ids", "IDs seen"), ("dropped", "Dropped (host)"),
                               ("bitrate", "Bit rate"), ("elapsed", "Measurement")]:
                with dpg.table_row():
                    dpg.add_text(label, color=COLOR_DIM)
                    dpg.add_text("-", tag=f"st_{key}")
        dpg.add_text("Load % (last 60 s)", color=COLOR_DIM)
        with dpg.plot(height=110, width=-1, no_menus=True, no_box_select=True, no_mouse_pos=True, no_title=True,
                      tag="load_plot"):
            dpg.add_plot_axis(dpg.mvXAxis, no_tick_labels=True, tag="load_x")
            with dpg.plot_axis(dpg.mvYAxis, tag="load_y"):
                dpg.add_line_series([], [], tag="load_series")
            dpg.set_axis_limits("load_y", 0, 25)
            dpg.set_axis_limits("load_x", -60, 0)
        self._load_hist: list[tuple[float, float]] = []

    def _build_transmit(self) -> None:
        with dpg.group(horizontal=True):
            dpg.add_button(label="Add frame", callback=self._on_add_tx)
            dpg.add_text("ID and data in hex; cycle 0 = manual. Cyclic frames run while connected.",
                         color=COLOR_DIM)
        with dpg.table(tag="tx_table", header_row=True, row_background=True, borders_innerV=True,
                       policy=dpg.mvTable_SizingFixedFit, scrollY=True, height=-1):
            for label, width in [("", 50), ("Name", 120), ("ID", 90), ("Ext", 30), ("Data", 0), ("Cycle ms", 90),
                                 ("Cyclic", 45), ("Sent", 70), ("", 30)]:
                if width:
                    dpg.add_table_column(label=label, width_fixed=True, init_width_or_weight=width)
                else:
                    dpg.add_table_column(label=label, width_stretch=True)

    # ===========================================================================================
    # actions
    # ===========================================================================================
    def _set(self, attr: str, value) -> None:
        setattr(self, attr, value)
        self.dirty = True

    def set_paused(self, paused: bool) -> None:
        if paused and not self.paused:
            self._paused_at = self.m.appended
        self.paused = paused
        self.dirty = True
        self._update_live_button()
        if paused:
            self.m.info("view paused (capture continues)")

    def set_trace_mode(self, mode: str) -> None:
        self.trace_mode = mode
        dpg.configure_item("chrono_box", show=mode == "Chronological")
        dpg.configure_item("fixed_box", show=mode == "Fixed")
        self.dirty = True

    # -- decoded names and signals in the Trace ----------------------------------------------------
    def show_signals(self, on: bool) -> None:
        """Opens or closes every row of the Trace."""
        self._show_signals = on
        self._toggled.clear()
        dpg.set_value("show_signals", on)
        self.dirty = True

    def toggle_row(self, item: CanFrame | IdKey) -> None:
        """Opens or closes one row: a frame (Chronological) or an ID (Fixed)."""
        key = item if isinstance(item, tuple) else id(item)
        if self._toggled.pop(key, None) is None:
            self._toggled[key] = item  # holding the frame keeps its id() unique
        self.dirty = True

    def _on_trace_row(self, sender, _value, row: int | IdKey) -> None:
        dpg.set_value(sender, False)  # a click target, not a selection
        if isinstance(row, tuple):
            self.toggle_row(row)
        elif row < len(self._chrono_frames):
            self.toggle_row(self._chrono_frames[row])

    def _message(self, frame: CanFrame):
        return self.database.message_for(frame) if self.database is not None else None

    def _set_name(self, cell: int, details: list[int], frame: CanFrame, key) -> None:
        """Name cell and decoded signals (names, values) of a Trace row."""
        msg = self._message(frame)
        opened = msg is not None and self._show_signals != (key in self._toggled)
        dpg.configure_item(cell, label="" if msg is None else f"{'-' if opened else '+'} {msg.name}")
        if opened:
            cached = self._details.get(id(frame))
            texts = cached[1] if cached else self._signal_lines(msg, frame)
            self._drawn[id(frame)] = (frame, texts)
            for item, text in zip(details, texts, strict=True):
                dpg.set_value(item, text)
        for item in details:
            dpg.configure_item(item, show=opened)

    @staticmethod
    def _signal_lines(msg, frame: CanFrame) -> tuple[str, str]:
        rows = [] if frame.is_remote else msg.describe(frame.data)
        if not rows:
            return "  (no signals in this frame)", ""
        return "\n".join(f"  {name}" for name, _ in rows), "\n".join(value for _, value in rows)

    def _start_details(self, table: str) -> None:
        """Before drawing a Trace view. Decoded text is reused while its frame stays in view."""
        self._drawn: dict[int, tuple[CanFrame, tuple[str, str]]] = {}
        if self._details_db is not self.database:
            self._details, self._details_db = {}, self.database
        # the clipper needs rows of equal height
        dpg.configure_item(table, clipper=not (self._show_signals or self._toggled))

    def _found(self, frame: CanFrame) -> bool:
        """Search by ID, data or type, and by message or signal name when a database is loaded."""
        if matches_search(frame, self.search):
            return True
        db, query = self.database, self.search.strip().upper()
        if db is None or not query:
            return False
        if self._name_hits[0] is not db or self._name_hits[1] != query:
            hits = frozenset((m.frame_id, m.is_extended) for m in db.messages
                             if query in m.name.upper() or any(query in s.name.upper() for s in m.signals))
            self._name_hits = (db, query, hits)
        return not frame.is_error and (frame.arbitration_id, frame.is_extended) in self._name_hits[2]

    def refresh_devices(self) -> None:
        found = detect_devices()
        self._devices = [d.uri for d in found] + ["virtual://demo"]
        labels = [f"{d.uri}  {d.description}" for d in found] + ["virtual://demo  demo network"]
        dpg.configure_item("devices", items=labels)

    def _on_device_selected(self, sender, label: str) -> None:
        dpg.set_value("uri", label.split()[0])

    def current_uri(self) -> str:
        return compose_uri(dpg.get_value("uri") or "virtual://demo", int(dpg.get_value("bitrate")),
                           dpg.get_value("listen_only"))

    def connect(self, uri: str | None = None) -> bool:
        uri = uri or self.current_uri()
        if not uri.startswith("virtual://demo") and self.demo is not None:
            self.stop_demo()
        ok = self.m.connect(uri)
        self._update_connect_button()
        self.dirty = True
        if ok and not uri.startswith("virtual://"):
            self.save_settings()  # remember the hardware that worked
        return ok

    # -- settings remembered between sessions ----------------------------------------------------
    def apply_settings(self) -> None:
        s = self.settings
        for name in PANELS:
            self.show_panel(name, name not in (s["hidden_panels"] or []))
        dpg.set_value("uri", s.get("uri") or "virtual://demo")
        if str(s.get("bitrate")) in BITRATES:
            dpg.set_value("bitrate", str(s["bitrate"]))
        dpg.set_value("listen_only", bool(s.get("listen_only", True)))
        dpg.set_value("phone_port", int(s.get("phone_port") or 8000))
        dpg.set_value("nmea_url", s.get("nmea_url") or "")
        vehicle = s.get("vehicle")
        if isinstance(vehicle, list) and len(vehicle) == 3:
            self.signals_panel.select_vehicle(*vehicle)

    def remember_vehicle(self, make: str, model: str, year: int) -> None:
        self.settings["vehicle"] = [make, model, int(year)]
        self.save_settings()

    def save_settings(self) -> None:
        s = self.settings
        s["uri"] = (dpg.get_value("uri") or "virtual://demo").split("?")[0]
        s["bitrate"] = int(dpg.get_value("bitrate"))
        s["listen_only"] = bool(dpg.get_value("listen_only"))
        s["phone_port"] = int(dpg.get_value("phone_port"))
        s["nmea_url"] = dpg.get_value("nmea_url") or ""
        s["hidden_panels"] = [name for name in PANELS if not dpg.get_value(f"view_{name}")]
        try:
            save_settings(s)
        except OSError as exc:
            self.m.error(f"settings: {exc}")

    def disconnect(self) -> None:
        self.m.disconnect()
        self.stop_demo()
        self._update_connect_button()

    def toggle_connect(self) -> None:
        if self.m.online:
            self.disconnect()
        else:
            self.connect()

    def start_demo(self) -> None:
        self.m.disconnect()
        self.stop_demo()
        self.demo = DemoNetwork("demo")
        self.demo.start()
        dpg.set_value("uri", "virtual://demo")
        self.m.info("demo network started (simulated ECUs on virtual://demo)")
        self.connect("virtual://demo?bitrate=500000")

    def stop_demo(self) -> None:
        if self.demo is not None:
            self.demo.stop()
            self.demo = None

    def _update_connect_button(self) -> None:
        online = self.m.online
        dpg.configure_item("btn_connect", label="Disconnect" if online else "Connect")
        dpg.bind_item_theme("btn_connect", "theme_connected" if online else "theme_primary")

    def toggle_logging(self) -> None:
        if self.m.log_path is not None and self.m._log is not None:
            self.m.stop_logging()
        else:
            self.m.start_logging(Path.cwd() / f"canscope-{time.strftime('%Y%m%d-%H%M%S')}.log")
        recording = self.m._log is not None
        self.drive.on_logging(recording, self.m.log_path)
        dpg.configure_item("btn_record", label="Stop rec" if recording else "Record")
        dpg.bind_item_theme("btn_record", "theme_recording" if recording else 0)

    def clear(self) -> None:
        self.m.clear()
        self._toggled = {k: v for k, v in self._toggled.items() if isinstance(v, tuple)}  # drop deleted frames
        self.dirty = True

    def _on_open_log(self, sender, app_data) -> None:
        path = app_data.get("file_path_name") if app_data else None
        if path:
            self.stop_demo()
            self.m.load_log(path)
            self.drive.load_sidecar(path)
            self._update_connect_button()
            self.dirty = True

    def _on_save_trace(self, sender, app_data) -> None:
        path = app_data.get("file_path_name") if app_data else None
        if path:
            try:
                n = write_log(list(self.m.history), path)
                self.m.info(f"saved {n} frames to {path}")
            except OSError as exc:
                self.m.error(f"save: {exc}")

    def _on_filter(self, *_) -> None:
        f = self.m.filter
        try:
            f.ranges = parse_id_ranges(dpg.get_value("filter_ids"))
            dpg.set_value("filter_msg", "")
        except ValueError as exc:
            dpg.set_value("filter_msg", f"bad ID list: {exc}")
            return
        f.mode = dpg.get_value("filter_mode").lower()
        f.show_rx, f.show_tx, f.show_errors = (dpg.get_value(t) for t in ("f_rx", "f_tx", "f_err"))
        self.dirty = True

    # -- transmit list ------------------------------------------------------------------------
    def add_tx(self, entry: TxEntry) -> None:
        self.m.transmit.add(entry)
        self._rebuild_tx()

    def _on_add_tx(self) -> None:
        self.add_tx(TxEntry(0x100, bytes(8), name=f"frame {len(self.m.transmit.entries) + 1}"))

    def _rebuild_tx(self) -> None:
        dpg.delete_item("tx_table", children_only=True, slot=1)
        for e in self.m.transmit.entries:
            uid = e.uid
            with dpg.table_row(parent="tx_table"):
                dpg.add_button(label="Send", user_data=uid, callback=lambda s, a, u: self._tx_send(u))
                dpg.add_input_text(default_value=e.name, width=-1, user_data=uid,
                                   callback=lambda s, v, u: self._tx_edit(u, "name", v))
                dpg.add_input_text(default_value=f"{e.arbitration_id:X}", width=-1, user_data=uid, hexadecimal=True,
                                   callback=lambda s, v, u: self._tx_edit(u, "id", v))
                dpg.add_checkbox(default_value=e.is_extended, user_data=uid,
                                 callback=lambda s, v, u: self._tx_edit(u, "ext", v))
                dpg.add_input_text(default_value=e.data.hex(" ").upper(), width=-1, user_data=uid,
                                   callback=lambda s, v, u: self._tx_edit(u, "data", v))
                dpg.add_input_float(default_value=e.cycle_ms, width=-1, step=0, format="%.1f", user_data=uid,
                                    callback=lambda s, v, u: self._tx_edit(u, "cycle", v))
                dpg.add_checkbox(default_value=e.enabled, user_data=uid, tag=f"tx_en_{uid}",
                                 callback=lambda s, v, u: self._tx_edit(u, "enabled", v))
                dpg.add_text(str(e.sent), tag=f"tx_sent_{uid}")
                dpg.add_button(label="X", user_data=uid, callback=lambda s, a, u: self._tx_remove(u))

    def _tx_send(self, uid: int) -> None:
        entry = self.m.transmit.get(uid)
        if entry is not None:
            self.m.send(entry)

    def _tx_edit(self, uid: int, field: str, value) -> None:
        entry = self.m.transmit.get(uid)
        if entry is None:
            return
        try:
            if field == "name":
                entry.name = value
            elif field == "id":
                ident = int(value or "0", 16)
                CanFrame(ident, entry.data, is_extended=entry.is_extended)
                entry.arbitration_id = ident
            elif field == "ext":
                entry.is_extended = bool(value)
            elif field == "data":
                data = bytes.fromhex(value.replace(" ", ""))
                CanFrame(entry.arbitration_id, data, is_extended=entry.is_extended)
                entry.data = data
            elif field == "cycle":
                entry.cycle_ms = max(0.0, float(value))
            elif field == "enabled":
                if value and entry.cycle_ms <= 0:
                    self.m.error("set a cycle time first")
                    dpg.set_value(f"tx_en_{uid}", False)
                    return
                entry.enabled = bool(value)
                entry._next_due = 0.0
        except ValueError as exc:
            self.m.error(f"transmit list: {exc}")

    def _tx_remove(self, uid: int) -> None:
        self.m.transmit.remove(uid)
        self._rebuild_tx()

    # -- graphics -----------------------------------------------------------------------------
    @staticmethod
    def _signal_key(sig) -> tuple[int, bool] | None:
        """The CAN ID a signal is decoded from, when it has exactly one (used to index the history)."""
        msg = getattr(sig, "message", None)
        if msg is not None:
            return msg.frame_id, msg.is_extended
        if hasattr(sig, "arbitration_id"):
            return sig.arbitration_id, sig.is_extended
        return None

    def _history_by_id(self, keys: set) -> dict:
        """One pass over the history, keeping only the frames of `keys`: plotting many signals stays fast."""
        index: dict = {k: [] for k in keys}
        for frame in self.m.history:
            bucket = index.get((frame.arbitration_id, frame.is_extended))
            if bucket is not None:
                bucket.append(frame)
        return index

    def add_signal(self, sig: ByteSignal, axis: int | None = None, plot: int | None = None,
                   frames: list | None = None) -> None:
        """Plots a signal. `plot` is 1-based (default: the plot chosen in the editor); `axis` 1..3 picks the
        Y axis (default: the next axis of that plot, so different scales stay readable). `frames` are the
        history frames of the signal's ID when the caller already indexed them."""
        if sig.name in self._signals:
            raise ValueError(f"signal {sig.name!r} already plotted")
        if len(self._signals) >= MAX_SIGNALS:
            raise ValueError(f"Graphics holds at most {MAX_SIGNALS} signals: remove some first")
        index = (plot if plot is not None else int(dpg.get_value("sig_plot") or 1)) - 1
        index = max(0, min(index, len(self._plots) - 1))
        if axis is None:
            axis = sum(1 for e in self._signals.values() if e["plot"] == index) % 3 + 1
        start = self.m.start_time or 0.0
        xs, ys = [], []
        if frames is None:
            key = self._signal_key(sig)
            frames = self._history_by_id({key})[key] if key is not None else self.m.history
        for frame in frames[-MAX_POINTS:] if isinstance(frames, list) else frames:
            value = sig.decode(frame)
            if value is not None:
                xs.append(frame.timestamp - start)
                ys.append(value)
        entry = {"signal": sig, "xs": xs[-MAX_POINTS:], "ys": ys[-MAX_POINTS:], "plot": index, "axis": axis,
                 "min": min(ys) if ys else None, "max": max(ys) if ys else None}
        entry["series"] = dpg.add_line_series(entry["xs"], entry["ys"], label=self._series_label(entry),
                                              parent=self._axis_of(entry))
        self._signals[sig.name] = entry
        self._make_chip(sig.name)
        self.dirty = True

    def _make_chip(self, name: str) -> None:
        entry = self._signals[name]
        self._delete_chip(entry)
        with dpg.group(horizontal=True, parent="sig_list") as grp:
            chip = dpg.add_button(label=f"P{entry['plot'] + 1} Y{entry['axis']}  {name}", width=-1)
        dpg.bind_item_theme(chip, "theme_list_button")
        with dpg.tooltip(chip):
            dpg.add_text(f"{name}\nClick to move it to another plot or Y axis, or to remove it")
        with dpg.popup(chip, mousebutton=dpg.mvMouseButton_Left) as popup:
            dpg.add_text(name, color=COLOR_OK)
            for n in range(len(self._plots)):
                dpg.add_menu_item(label=f"Move to plot {n + 1}", user_data=(name, n + 1),
                                  callback=lambda s, a, u: self.move_signal(u[0], u[1]))
            for a in (1, 2, 3):
                dpg.add_menu_item(label=f"Use Y axis {a}", user_data=(name, a),
                                  callback=lambda s, a_, u: self.move_signal(u[0], None, u[1]))
            dpg.add_separator()
            dpg.add_menu_item(label="Remove", user_data=name, callback=lambda s, a, u: self.remove_signal(u))
        entry["chip"], entry["popup"] = grp, popup

    @staticmethod
    def _delete_chip(entry: dict) -> None:
        for key in ("popup", "chip"):
            item = entry.get(key)
            if item and dpg.does_item_exist(item):
                dpg.delete_item(item)

    def move_signal(self, name: str, plot: int | None = None, axis: int | None = None) -> None:
        """Moves a plotted signal to another plot (1-based) and/or Y axis (1..3)."""
        entry = self._signals.get(name)
        if entry is None:
            return
        if plot is not None:
            entry["plot"] = max(0, min(plot - 1, len(self._plots) - 1))
        if axis is not None:
            entry["axis"] = axis
        dpg.delete_item(entry["series"])
        entry["series"] = dpg.add_line_series(list(entry["xs"]), list(entry["ys"]), label=self._series_label(entry),
                                              parent=self._axis_of(entry))
        self._make_chip(name)
        self.dirty = True

    def remove_all_signals(self) -> None:
        for name in list(self._signals):
            self.remove_signal(name)

    def remove_signal(self, name: str) -> None:
        entry = self._signals.pop(name, None)
        if entry:
            dpg.delete_item(entry["series"])
            self._delete_chip(entry)

    # -- IDs tab and copy / paste --------------------------------------------------------------
    def selected_ids(self) -> list[IdKey]:
        return [key for key in self._id_keys if dpg.get_value(self._id_rows[key]["sel"])]

    def select_ids(self, state: bool, keys: list[IdKey] | None = None) -> None:
        for key in keys if keys is not None else self._id_keys:
            if key in self._id_rows:
                dpg.set_value(self._id_rows[key]["sel"], state)

    def copy_ids(self) -> list[IdKey]:
        keys = self.selected_ids()
        if not keys:
            dpg.set_value("ids_msg", "nothing selected")
            return []
        self.set_clipboard(keys)
        text = format_id_list(keys)
        try:
            dpg.set_clipboard_text(text)
        except Exception:  # noqa: BLE001 - no viewport (tests)
            pass
        dpg.set_value("ids_msg", f"copied {len(keys)} ID(s): {text}  -> use 'Paste IDs' in Graphics")
        return keys

    def set_clipboard(self, items: list) -> None:
        """Copies IDs (IdKey tuples) and/or signals for pasting into Graphics."""
        self.clipboard = list(items)
        self.id_clipboard = [i for i in items if isinstance(i, tuple)]
        text = ", ".join(format_id_list([i]) if isinstance(i, tuple) else i.name for i in items)
        try:
            dpg.set_clipboard_text(text)
        except Exception:  # noqa: BLE001 - no viewport (tests)
            pass

    def paste(self) -> int:
        """Ctrl+V / Paste in Graphics: copied signals are plotted, copied IDs go to the pasted-ID list."""
        signals = [i for i in self.clipboard if not isinstance(i, tuple)]
        added = self.plot_items(signals) if signals else 0
        ids = self.paste_ids() if self.id_clipboard or not signals else []
        dpg.set_value("paste_msg", f"pasted {len(signals)} signal(s), {len(ids)} ID(s)")
        return added

    def plot_items(self, items: list, switch: bool = False, split: bool | None = None) -> int:
        """Plots IDs (all their bytes) and signals. split=None follows the 'one plot per ID/signal' box."""
        split = dpg.get_value("bytes_split") if split is None else split
        ids = [i for i in items if isinstance(i, tuple)]
        signals = [i for i in items if not isinstance(i, tuple) and i.name not in self._signals]
        added = self.plot_bytes(ids, split) if ids else 0
        room = MAX_SIGNALS - len(self._signals)
        if len(signals) > room:
            self.m.info(f"Graphics: plotting {max(room, 0)} of {len(signals)} signals (limit {MAX_SIGNALS}); "
                        "select fewer for a readable plot")
            dpg.set_value("sig_msg", f"limit {MAX_SIGNALS} signals: {len(signals) - max(room, 0)} not plotted")
            signals = signals[:max(room, 0)]
        index = self._history_by_id({k for k in map(self._signal_key, signals) if k is not None})
        for sig in signals:
            key = self._signal_key(sig)
            target = None
            if split:
                used = {e["plot"] for e in self._signals.values()}
                empty = [i for i in range(len(self._plots)) if i not in used]
                target = empty[0] + 1 if empty else self.add_plot()
            self.add_signal(sig, None, target, index[key] if key is not None else None)
            added += 1
        if switch:
            dpg.set_value("centre_tabs", "tab_graphics")
        return added

    def plot_selected_ids(self) -> int:
        keys = self.selected_ids()
        if not keys:
            dpg.set_value("ids_msg", "select one or more IDs first (click the rows)")
            return 0
        self.pasted_ids = keys
        labels = [format_id_list([k]) for k in keys]
        dpg.configure_item("pasted_ids", items=labels)
        dpg.set_value("pasted_ids", labels[0])
        self._on_pasted_id_selected(None, labels[0])
        return self.plot_items(keys, switch=True)

    @staticmethod
    def _typing() -> bool:
        focused = dpg.get_focused_item()
        return bool(focused and dpg.does_item_exist(focused) and "Input" in dpg.get_item_type(focused)
                    and dpg.is_item_active(focused))

    def _on_end_key(self) -> None:
        if dpg.get_value("centre_tabs") == dpg.get_alias_id("tab_graphics") and not self._typing():
            self.go_live()

    def _on_shortcut(self, action: str) -> None:
        if not (dpg.is_key_down(dpg.mvKey_LControl) or dpg.is_key_down(dpg.mvKey_RControl)):
            return
        if self._typing():
            return  # let text fields use their own copy / paste
        tab = dpg.get_value("centre_tabs")
        if action == "copy":
            if tab == dpg.get_alias_id("tab_ids"):
                self.copy_ids()
            elif tab == dpg.get_alias_id("tab_signals"):
                self.signals_panel.copy_selected()
        elif action == "paste" and tab == dpg.get_alias_id("tab_graphics"):
            self.paste()

    def paste_ids(self) -> list[IdKey]:
        """Takes the IDs copied in the IDs tab, or else ID text from the system clipboard."""
        keys = list(self.id_clipboard)
        if not keys:
            try:
                tokens = (dpg.get_clipboard_text() or "").replace(",", " ").replace(";", " ").split()
                # only text that is clearly an ID list (3 or 8 hex digits each), never arbitrary clipboard text
                ok = 0 < len(tokens) <= MAX_SIGNALS and all(ID_TOKEN.match(t) for t in tokens)
                keys = parse_id_list(" ".join(tokens)) if ok else []
            except Exception:  # noqa: BLE001 - not an ID list
                keys = []
        if not keys:
            dpg.set_value("paste_msg", "nothing to paste: select and copy IDs in the IDs tab first")
            return []
        self.pasted_ids = keys
        labels = [format_id_list([k]) for k in keys]
        dpg.configure_item("pasted_ids", items=labels)
        dpg.set_value("pasted_ids", labels[0])
        self._on_pasted_id_selected(None, labels[0])
        dpg.set_value("paste_msg", f"{len(keys)} ID(s) pasted")
        return keys

    def _on_pasted_id_selected(self, sender, label: str) -> None:
        (ident, ext), = parse_id_list(label)
        dpg.set_value("sig_id", f"{ident:X}")
        dpg.set_value("sig_ext", ext)
        dpg.set_value("sig_name", "")

    def plot_bytes(self, keys: list[IdKey], split: bool | None = None) -> int:
        """Adds a 1-byte signal for every data byte of each ID.

        split=True gives every ID its own plot (reusing an empty plot first); otherwise all go to the selected
        plot with one Y axis per ID. None takes the 'one plot per ID' checkbox.
        """
        if not keys:
            dpg.set_value("paste_msg", "paste IDs first")
            return 0
        split = dpg.get_value("bytes_split") if split is None else split
        added = 0
        for index, (ident, ext) in enumerate(keys):
            entry = self.m.stats.by_id.get((ident, ext))
            length = len(entry.frame.data) if entry is not None else 8
            id_text = format_id_list([(ident, ext)])
            names = [f"{id_text}.b{byte}" for byte in range(length)]
            todo = [(byte, name) for byte, name in enumerate(names) if name not in self._signals]
            if not todo:
                continue
            if split:
                used = {e["plot"] for e in self._signals.values()}
                empty = [i for i in range(len(self._plots)) if i not in used]
                target = empty[0] + 1 if empty else self.add_plot()
                axis = 1
            else:
                target = int(dpg.get_value("sig_plot") or 1)
                axis = index % 3 + 1
            room = MAX_SIGNALS - len(self._signals)
            if room <= 0:
                self.m.info(f"Graphics: limit of {MAX_SIGNALS} signals reached; remove some to plot more")
                break
            frames = self._history_by_id({(ident, ext)})[(ident, ext)]
            for byte, name in todo[:room]:
                self.add_signal(ByteSignal(name, ident, byte, 1, is_extended=ext), axis, target, frames)
                added += 1
        return added

    def _ids_reset(self) -> None:
        for row in self._id_rows.values():
            if dpg.does_item_exist(row["popup"]):
                dpg.delete_item(row["popup"])
        if dpg.does_item_exist("ids"):
            dpg.delete_item("ids", children_only=True, slot=1)
        self._id_rows.clear()
        self._id_keys.clear()

    def _refresh_ids(self) -> None:
        for key, entry in self.m.stats.by_id.items():
            row = self._id_rows.get(key)
            if row is None:
                pos = bisect.bisect(self._id_keys, key)
                before = self._id_rows[self._id_keys[pos]]["row"] if pos < len(self._id_keys) else 0
                with dpg.table_row(parent="ids", before=before) as r:
                    sel = dpg.add_selectable(label=format_id_list([key]), span_columns=True)
                    cells = [dpg.add_text("") for _ in IDS_COLUMNS[1:]]
                with dpg.popup(sel, mousebutton=dpg.mvMouseButton_Right) as popup:
                    dpg.add_menu_item(label="Plot bytes in Graphics", user_data=key,
                                      callback=lambda s, a, u: self.plot_items([u], switch=True))
                    dpg.add_menu_item(label="Copy", user_data=key, callback=lambda s, a, u: self.set_clipboard([u]))
                row = {"row": r, "sel": sel, "cells": cells, "count": -1, "popup": popup}
                self._id_rows[key] = row
                self._id_keys.insert(pos, key)
            if row["count"] == entry.count and not self.dirty:
                continue
            row["count"] = entry.count
            fr = entry.frame
            values = ("Ext" if fr.is_extended else "Std", str(fr.dlc), f"{entry.count:,}",
                      "" if entry.period_ms is None else f"{entry.period_ms:.1f}", fr.direction.value,
                      format_data(fr, self.hex_mode))
            for cell, value in zip(row["cells"], values, strict=True):
                dpg.set_value(cell, value)
                dpg.configure_item(cell, color=frame_color(fr))

    def _on_add_signal(self) -> None:
        try:
            ident = int(dpg.get_value("sig_id") or "", 16)
            name = dpg.get_value("sig_name") or f"{ident:X}.b{dpg.get_value('sig_byte')}"
            sig = ByteSignal(name, ident, dpg.get_value("sig_byte"), int(dpg.get_value("sig_len")),
                             dpg.get_value("sig_order"), dpg.get_value("sig_signed"), dpg.get_value("sig_scale"),
                             dpg.get_value("sig_offset"), dpg.get_value("sig_ext"))
            choice = dpg.get_value("sig_axis")
            self.add_signal(sig, None if choice == "Auto" else int(choice))
            dpg.set_value("sig_msg", "")
        except ValueError as exc:
            dpg.set_value("sig_msg", str(exc))

    def _on_frames(self, frames: list[CanFrame]) -> None:
        if not frames:  # cleared (also before a log is loaded): nothing older to hold on to
            self._paused_at = None
            for entry in self._signals.values():
                entry["xs"].clear()
                entry["ys"].clear()
                entry["min"] = entry["max"] = None
            self._fixed_reset()
            self.signals_panel.reset()
            self._ids_reset()
            self._load_hist = [] if hasattr(self, "_load_hist") else []
            self.dirty = True
            return
        if not self._signals:
            return
        start = self.m.start_time or 0.0
        for entry in self._signals.values():
            sig, xs, ys = entry["signal"], entry["xs"], entry["ys"]
            for frame in frames:
                value = sig.decode(frame)
                if value is not None:
                    xs.append(frame.timestamp - start)
                    ys.append(value)
            if len(xs) > MAX_POINTS * 1.2:
                del xs[:-MAX_POINTS], ys[:-MAX_POINTS]
            if ys:
                new = ys[-min(len(ys), len(frames)):]
                lo, hi = min(new), max(new)
                entry["min"] = lo if entry["min"] is None else min(entry["min"], lo)
                entry["max"] = hi if entry["max"] is None else max(entry["max"], hi)

    def _on_cursors(self, sender, show: bool) -> None:
        if show:
            self.set_follow(False)  # cursors measure a fixed stretch of time
            lo, hi = self.x_view()
            self._cursor = [lo + (hi - lo) * 0.4, lo + (hi - lo) * 0.6]
        for plot in self._plots:
            for c, line in enumerate(plot["cursors"]):
                dpg.set_value(line, self._cursor[c])
                dpg.configure_item(line, show=show)
        self._update_cursor_info()

    def _on_cursor_moved(self, sender, value, cursor: int) -> None:
        self._cursor[cursor] = dpg.get_value(sender)
        for plot in self._plots:  # keep the same cursor in step across all plots
            line = plot["cursors"][cursor]
            if line != sender:
                dpg.set_value(line, self._cursor[cursor])
        self._update_cursor_info()

    def _update_cursor_info(self, *_) -> None:
        if not dpg.get_value("cursors"):
            dpg.set_value("cursor_info", "")
            return
        t1, t2 = self._cursor
        parts = [f"C1 {t1:.4f} s   C2 {t2:.4f} s   dt {abs(t2 - t1) * 1000:.2f} ms"]
        for name, entry in self._signals.items():
            v1, v2 = self._value_at(entry, t1), self._value_at(entry, t2)
            if v1 is not None and v2 is not None:
                parts.append(f"{name}: {v1:.6g} -> {v2:.6g}")
        dpg.set_value("cursor_info", "   |   ".join(parts))

    @staticmethod
    def _value_at(entry: dict, t: float) -> float | None:
        xs = entry["xs"]
        i = bisect.bisect_right(xs, t) - 1
        return entry["ys"][i] if 0 <= i < len(xs) else None

    # ===========================================================================================
    # per frame
    # ===========================================================================================
    def frame(self, force: bool = False) -> None:
        self.m.poll()
        self.diag.tick()
        self._release_x()
        self.section.tick()
        dpg.configure_item("sig_empty", show=not self._signals)
        for tag in ("sig_msg", "paste_msg", "cursor_info"):
            dpg.configure_item(tag, show=bool(dpg.get_value(tag)))
        now = time.monotonic()
        if force or now - self._last_refresh >= REFRESH_S:
            self._last_refresh = now
            changed = self.m.appended != self._seen_appended
            if self.dirty or (changed and not self.paused):
                self._seen_appended = self.m.appended
                self.dirty = False
                if self.trace_mode == "Chronological":
                    self._refresh_chrono()
                else:
                    self._refresh_fixed()
                self._refresh_ids()
                self.signals_panel.refresh()
                self._refresh_plot()
            self._refresh_tx_counts()
            self._refresh_console()
        if force or now - self._last_stats >= STATS_REFRESH_S:
            self._last_stats = now
            self._refresh_stats()
            self._refresh_status()
            self.diag.refresh()
            self.values_panel.refresh()
            self.drive.refresh()

    def _visible_frames(self) -> list[CanFrame]:
        f = self.m.filter
        out: list[CanFrame] = []
        newer = 0
        if self.paused and self._paused_at is not None:  # a paused view stays still
            newer = max(self.m.appended - self._paused_at, 0)
        for scanned, frame in enumerate(itertools.islice(reversed(self.m.history), newer, None)):
            if scanned >= SCAN_LIMIT or len(out) >= TRACE_ROWS:
                break
            if f.matches(frame) and self._found(frame):
                out.append(frame)
        out.reverse()
        return out

    def _refresh_chrono(self) -> None:
        frames = self._chrono_frames = self._visible_frames()
        self._start_details("chrono")
        start = self.m.start_time or 0.0
        previous = None
        for i, row in enumerate(self._chrono_rows):
            if i >= len(frames):
                if dpg.is_item_shown(row[0]):
                    dpg.configure_item(row[0], show=False)
                continue
            fr = frames[i]
            values = (format_time(fr.timestamp, self.time_mode, start, previous), fr.channel, fr.id_text,
                      fr.direction.value, frame_type(fr), str(fr.dlc), format_data(fr, self.hex_mode),
                      format_ascii(fr))
            previous = fr.timestamp
            name, details = row[1 + CHRONO_NAME], row[-2:]
            texts = [c for c in row[1:-2] if c != name]
            for cell, value in zip(texts, values, strict=True):
                dpg.set_value(cell, value)
            self._set_name(name, details, fr, id(fr))
            color = frame_color(fr)
            if color != self._chrono_colors[i]:
                self._chrono_colors[i] = color
                for cell in texts:
                    dpg.configure_item(cell, color=color)
            dpg.configure_item(row[0], show=True)
        self._details = self._drawn
        if not self.paused:
            try:
                dpg.set_y_scroll("chrono", dpg.get_y_scroll_max("chrono") + 1000)
            except Exception:  # noqa: BLE001 - no viewport yet (tests)
                pass

    def _fixed_reset(self) -> None:
        if dpg.does_item_exist("fixed"):
            dpg.delete_item("fixed", children_only=True, slot=1)
        self._fixed_rows.clear()
        self._fixed_keys.clear()

    def _refresh_fixed(self) -> None:
        stats = self.m.stats
        start = self.m.start_time or 0.0
        newest = self.m.history[-1].timestamp if self.m.history else 0.0
        self._start_details("fixed")
        for key, entry in stats.by_id.items():
            row = self._fixed_rows.get(key)
            if row is None:
                pos = bisect.bisect(self._fixed_keys, key)
                before = self._fixed_rows[self._fixed_keys[pos]]["row"] if pos < len(self._fixed_keys) else 0
                with dpg.table_row(parent="fixed", before=before) as r:
                    cells = self._trace_cells(FIXED_COLUMNS, key)
                cells, details = cells[:-2], cells[-2:]
                name = cells.pop(FIXED_NAME)
                row = {"row": r, "cells": cells, "name": name, "details": details, "count": -1, "color": None,
                       "look": None}
                self._fixed_rows[key] = row
                self._fixed_keys.insert(pos, key)
            fr = entry.frame
            show = self.m.filter.matches(fr) and self._found(fr)
            dpg.configure_item(row["row"], show=show)
            look = (self.hex_mode, self.time_mode, id(self.database), self._show_signals, key in self._toggled)
            if not show or (row["count"] == entry.count and row["look"] == look and row["color"] != COLOR_CHANGED):
                continue
            row["count"], row["look"] = entry.count, look
            self._set_name(row["name"], row["details"], fr, key)
            cyc = "" if entry.period_ms is None else f"{entry.period_ms:.1f}"
            mn = "" if entry.min_period_ms is None else f"{entry.min_period_ms:.1f}"
            mx = "" if entry.max_period_ms is None else f"{entry.max_period_ms:.1f}"
            ts = format_time(fr.timestamp, "Absolute" if self.time_mode == "Absolute" else "Relative", start, None)
            values = (fr.id_text, format_data(fr, self.hex_mode), cyc, mn, mx, str(entry.count), ts,
                      fr.direction.value, frame_type(fr), str(fr.dlc))
            for cell, value in zip(row["cells"], values, strict=True):
                dpg.set_value(cell, value)
            recently = entry.last_change and newest - entry.last_change < CHANGE_HIGHLIGHT_S
            color = COLOR_CHANGED if recently else frame_color(fr)
            if color != row["color"]:
                row["color"] = color
                for n, cell in enumerate(row["cells"]):
                    dpg.configure_item(cell, color=color if n == FIXED_DATA else frame_color(fr))

    def _refresh_plot(self) -> None:
        if not self._signals:
            return
        for entry in self._signals.values():
            dpg.set_value(entry["series"], [list(entry["xs"]), list(entry["ys"])])
        self._apply_view()
        self.section.refresh()
        self._update_cursor_info()

    def _apply_view(self) -> None:
        """X: the follow window (or untouched when not following). Y: per plot/axis mode."""
        end = self.newest()
        window = float(dpg.get_value("follow_window") or 0.0)
        following = self.is_live() and end is not None
        t_start = end - window if following and window > 0 else None
        for index, plot in enumerate(self._plots):
            if following:
                first = t_start
                if first is None:  # window 0: everything captured
                    first = min(e["xs"][0] for e in self._signals.values() if e["xs"])
                dpg.set_axis_limits(plot["x"], min(first, end - 1e-3), end)
            for n, axis in enumerate(plot["y"]):
                if axis is None:
                    continue
                cfg = self._ymode(index, n + 1)
                if cfg["mode"] == "Manual":
                    dpg.set_axis_limits(axis, cfg["min"], cfg["max"])
                    continue
                if cfg["mode"] == "Hold min/max":
                    rng = self.captured_range(index, n + 1)
                elif following:  # Auto while following: fit the data in view
                    rng = self._visible_range(index, n + 1, t_start)
                else:
                    continue  # Auto, not following: the user's zoom is left alone
                if rng is not None:
                    lo, hi = rng
                    pad = (hi - lo) * 0.05 or max(abs(hi) * 0.05, 1.0)
                    dpg.set_axis_limits(axis, lo - pad, hi + pad)

    def _visible_range(self, plot: int, axis: int, t_start: float | None) -> tuple[float, float] | None:
        lo = hi = None
        for e in self._signals.values():
            if e["plot"] != plot or e["axis"] != axis:
                continue
            i = bisect.bisect_left(e["xs"], t_start) if t_start is not None else 0
            visible = e["ys"][i:]
            if visible:
                lo = min(visible) if lo is None else min(lo, min(visible))
                hi = max(visible) if hi is None else max(hi, max(visible))
        return None if lo is None else (lo, hi)

    def _refresh_tx_counts(self) -> None:
        for e in self.m.transmit.entries:
            tag = f"tx_sent_{e.uid}"
            if dpg.does_item_exist(tag):
                dpg.set_value(tag, str(e.sent))
            en = f"tx_en_{e.uid}"
            if dpg.does_item_exist(en) and dpg.get_value(en) != e.enabled:
                dpg.set_value(en, e.enabled)

    def _refresh_console(self) -> None:
        lines = list(self.m.console)
        if len(lines) == self._console_len and self._console_len < self.m.console.maxlen:
            return
        new = lines[self._console_len:] if len(lines) >= self._console_len else lines
        self._console_len = len(lines)
        for ts, level, text in new:
            stamp = datetime.fromtimestamp(ts).strftime("%H:%M:%S")
            dpg.add_text(f"{stamp}  {text}", parent="console", color=COLOR_ERROR if level == "error" else COLOR_TEXT)
        children = dpg.get_item_children("console", 1) or []
        for item in children[:-500]:
            dpg.delete_item(item)
        try:
            dpg.set_y_scroll("console", dpg.get_y_scroll_max("console") + 1000)
        except Exception:  # noqa: BLE001
            pass

    def _refresh_stats(self) -> None:
        s = self.m.stats
        now = self.m.history[-1].timestamp if self.m.offline_source and self.m.history else time.time()
        load = s.bus_load(now) if self.m.online or self.m.offline_source else 0.0
        fps = s.frames_per_second(now) if self.m.online else 0.0
        dpg.set_value("load_bar", load)
        dpg.configure_item("load_bar", overlay=f"load {load * 100:.1f} %")
        values = {
            "load": f"{load * 100:.1f} %", "peak": f"{s.peak_load * 100:.1f} %", "fps": f"{fps:.0f}",
            "total": f"{s.total_frames:,}", "std": f"{s.std_data:,}", "ext": f"{s.ext_data:,}",
            "stdr": f"{s.std_remote:,}", "extr": f"{s.ext_remote:,}", "fd": f"{s.fd_frames:,}",
            "err": f"{s.error_frames:,}", "ids": str(len(s.by_id)), "dropped": f"{self.m.dropped:,}",
            "bitrate": f"{s.bitrate // 1000} kbit/s",
            "elapsed": time.strftime("%H:%M:%S", time.gmtime(self.m.elapsed())),
        }
        for key, value in values.items():
            dpg.set_value(f"st_{key}", value)
        dpg.configure_item("st_err", color=COLOR_ERROR if s.error_frames else COLOR_TEXT)
        if self.m.online:
            t = time.monotonic()
            self._load_hist.append((t, load * 100))
            self._load_hist = [(a, b) for a, b in self._load_hist if t - a <= 60]
            dpg.set_value("load_series", [[a - t for a, _ in self._load_hist], [b for _, b in self._load_hist]])
            top = max(b for _, b in self._load_hist)
            dpg.set_axis_limits("load_y", 0, 25 if top < 20 else 50 if top < 45 else 100)

    def _refresh_status(self) -> None:
        if self.m.online:
            state = f"ONLINE  {self.m.uri}"
        elif self.m.offline_source:
            state = f"OFFLINE  {self.m.offline_source}"
        else:
            state = "stopped"
        parts = [state, f"history {len(self.m.history):,}", f"dropped {self.m.dropped:,}"]
        if self.paused:
            parts.append("VIEW PAUSED")
        if self.m._log is not None:
            parts.append(f"logging {self.m.log_path.name} ({self.m.logged:,})")
        dpg.set_value("status", "   |   ".join(parts))

    def shutdown(self) -> None:
        if dpg.does_item_exist("uri"):
            self.save_settings()
        self.drive.shutdown()
        self.m.close()
        self.stop_demo()


def _setup_logging() -> None:
    """Errors (and hard crashes) go to <config dir>/canscope.log; with pythonw there is no console at all."""
    from .vehicles import config_dir

    try:
        path = config_dir() / "canscope.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        log = open(path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - kept open for the session
    except OSError:
        return
    log.write(f"\n=== canscope {__version__} started {datetime.now():%Y-%m-%d %H:%M:%S}\n")
    if sys.stderr is None or sys.stdout is None:
        sys.stdout = sys.stderr = log
    faulthandler.enable(log)

    def hook(exc_type, exc, tb):
        log.write("".join(traceback.format_exception(exc_type, exc, tb)))

    sys.excepthook = hook
    threading.excepthook = lambda args: hook(args.exc_type, args.exc_value, args.exc_traceback)
    _setup_logging.log = log


def run(demo: bool = False, uri: str | None = None, log: str | None = None) -> int:
    _setup_logging()
    dpg.create_context()
    # run button / menu callbacks on this thread, between frames: no races with the refresh code
    dpg.configure_app(manual_callback_management=True)
    app = AnalyzerApp()
    run.app = app  # lets tests and scripts reach the running app
    app.build()
    dpg.create_viewport(title=f"canscope {__version__}", width=1500, height=900, min_width=1360, min_height=650)
    dpg.setup_dearpygui()
    dpg.show_viewport()
    dpg.set_primary_window("main", True)
    if demo:
        app.start_demo()
    elif uri:
        dpg.set_value("uri", uri)
        app.connect(uri)
    elif log:
        app.m.load_log(log)
    errors = 0
    try:
        while dpg.is_dearpygui_running():
            try:
                dpg.run_callbacks(dpg.get_callback_queue())
                app.frame()
            except Exception as exc:  # noqa: BLE001 - keep the app alive; report and log
                errors += 1
                app.m.error(f"internal error: {exc} (details in canscope.log)")
                log_file = getattr(_setup_logging, "log", None)
                if log_file is not None:
                    log_file.write(traceback.format_exc())
                if errors > 1000:
                    raise
            dpg.render_dearpygui_frame()
    finally:
        app.shutdown()
        dpg.destroy_context()
    return 0


if __name__ == "__main__":
    sys.exit(run())
