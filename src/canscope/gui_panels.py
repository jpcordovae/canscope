"""Signals (vehicle / DBC), Diagnostics (OBD-II) and Values panels of the analyzer GUI."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import dearpygui.dearpygui as dpg

from .dbc import Database, MessageSignal, load_dbc
from .gui_style import button, caption, divider
from .obd import PIDS, ObdSession, PidSignal, analyze, describe_dtc
from .vehicles import Catalog, Vehicle, save_user_vehicle

if TYPE_CHECKING:
    from .gui import AnalyzerApp

COLOR_DIM = (150, 150, 150, 255)
COLOR_TEXT = (230, 230, 230, 255)
COLOR_OK = (120, 220, 120, 255)
SEVERITY_COLORS = {"fault": (255, 95, 95, 255), "warning": (255, 210, 80, 255), "info": (120, 220, 120, 255)}

SIGNAL_COLUMNS = [("Signal", 230), ("Message", 150), ("ID", 80), ("Value", 110), ("Unit", 60), ("Min", 70),
                  ("Max", 70), ("Comment", 0)]


def _fmt(value: float) -> str:
    return f"{value:.6g}"


# ======================================================================================================
class SignalsPanel:
    """Pick a vehicle (make / model / year) or load a DBC, browse its signals with live values, and send the
    selected ones to Graphics."""

    def __init__(self, app: AnalyzerApp) -> None:
        self.app = app
        self.catalog = Catalog.load()
        self.db = Database()
        self.rows: list[dict] = []
        self._by_message: dict[tuple[int, bool], list[dict]] = {}
        self._seen: dict[tuple[int, bool], int] = {}
        self._hits: dict[str, Vehicle] = {}
        self._dbc_cache: dict = {}
        self.current_paths: list[str] = []
        self.matches: list = []

    def build(self) -> None:
        self._build_dialogs()
        with dpg.group(horizontal=True):
            caption("Find vehicle")
            dpg.add_input_text(tag="veh_search", hint="e.g. yaris, rav4 2020, toyota 2012", width=230,
                               callback=self._on_vehicle_search)
            dpg.add_combo([], tag="veh_hits", width=-1, callback=self._on_vehicle_hit)
        with dpg.group(horizontal=True):
            caption("Not listed? ")
            dpg.add_button(label="Find matching database", callback=self.find_matching)
            with dpg.tooltip(dpg.last_item()):
                dpg.add_text("For a car that is not listed: connect to it (Listen only), let the engine run ~10 s,\n"
                             "then rank every database by how much of the captured traffic it explains.")
            dpg.add_button(label="Save as my vehicle...", callback=self._open_save)
        with dpg.file_dialog(directory_selector=False, show=False, callback=self._on_dbc_file, tag="dlg_dbc",
                             width=640, height=420):
            dpg.add_file_extension(".dbc", color=(120, 220, 120, 255))
            dpg.add_file_extension(".*")
        with dpg.group(horizontal=True):
            caption("Or choose   ")
            dpg.add_combo(self.catalog.makes(), tag="veh_make", width=110, callback=self._on_make)
            dpg.add_combo([], tag="veh_model", width=170, callback=self._on_model)
            dpg.add_combo([], tag="veh_year", width=70)
            button("Load vehicle", self.load_selected_vehicle, "primary")
            divider()
            dpg.add_button(label="Load DBC file...", callback=lambda: dpg.show_item("dlg_dbc"))
        dpg.add_text("", tag="veh_info", color=COLOR_DIM, wrap=0)
        dpg.add_separator()
        with dpg.group(horizontal=True):
            caption("Signals     ")
            dpg.add_input_text(tag="sig_search", hint="search signal / message / ID", width=260,
                               callback=lambda: self.apply_search())
            button("Plot selected", self.plot_selected, "primary")
            dpg.add_button(label="Copy selected", callback=self.copy_selected)
            dpg.add_button(label="Select none", callback=lambda: self.select(False))
        dpg.add_text("Click rows to select; right-click a row to plot it.", tag="sigdb_msg", color=COLOR_DIM)
        with dpg.table(tag="sigdb", header_row=True, resizable=True, row_background=True, borders_innerV=True,
                       scrollY=True, freeze_rows=1, clipper=True, policy=dpg.mvTable_SizingFixedFit, height=-1):
            for label, width in SIGNAL_COLUMNS:
                if width:
                    dpg.add_table_column(label=label, width_fixed=True, init_width_or_weight=width)
                else:
                    dpg.add_table_column(label=label, width_stretch=True)
        dpg.bind_item_theme("sigdb", "theme_compact_table")
        if "Generic" in self.catalog.makes():
            dpg.set_value("veh_make", "Generic")
            self._on_make(None, "Generic")

    def _build_dialogs(self) -> None:
        with dpg.window(label="Databases matching the captured traffic", show=False, tag="match_win", width=900,
                        height=420, modal=False):
            dpg.add_text("", tag="match_info", wrap=860, color=COLOR_DIM)
            with dpg.table(tag="match_table", header_row=True, row_background=True, borders_innerV=True,
                           policy=dpg.mvTable_SizingFixedFit, scrollY=True, height=-1):
                for label, width in [("", 50), ("Explains", 70), ("IDs", 70), ("Length ok", 75),
                                     ("Database", 300), ("Used for", 0)]:
                    if width:
                        dpg.add_table_column(label=label, width_fixed=True, init_width_or_weight=width)
                    else:
                        dpg.add_table_column(label=label, width_stretch=True)
        with dpg.window(label="Save as my vehicle", show=False, tag="save_veh_win", modal=True, width=460,
                        height=230, no_resize=True):
            dpg.add_text("Adds the loaded database(s) to your catalog under this vehicle.", color=COLOR_DIM)
            dpg.add_input_text(tag="sv_make", label="make", width=250)
            dpg.add_input_text(tag="sv_model", label="model", width=250)
            dpg.add_input_int(tag="sv_from", label="from year", width=120, default_value=2012, step=0)
            dpg.add_input_int(tag="sv_to", label="to year", width=120, default_value=2012, step=0)
            dpg.add_input_text(tag="sv_notes", label="notes", width=300, default_value="matched to captured traffic")
            with dpg.group(horizontal=True):
                dpg.add_button(label="Save", callback=self._save_vehicle)
                dpg.add_button(label="Cancel", callback=lambda: dpg.configure_item("save_veh_win", show=False))
                dpg.add_text("", tag="sv_msg", color=SEVERITY_COLORS["warning"])

    # -- vehicle search, matching and saving ------------------------------------------------------
    def _on_vehicle_search(self, sender, text: str) -> None:
        hits = self.catalog.search(text)[:60]
        self._hits = {f"{v.label}  [{v.status}]": v for v in hits}
        labels = list(self._hits) or ["no listed vehicle: use Generic OBD-II, or Find matching database"]
        dpg.configure_item("veh_hits", items=labels)
        dpg.set_value("veh_hits", labels[0])
        if self._hits:
            self._on_vehicle_hit(None, labels[0])

    def _on_vehicle_hit(self, sender, label: str) -> None:
        vehicle = self._hits.get(label)
        if vehicle is None:
            return
        dpg.set_value("veh_make", vehicle.make)
        self._on_make(None, vehicle.make)
        dpg.set_value("veh_model", vehicle.model)
        self._on_model(None, vehicle.model)
        dpg.set_value("veh_year", str(vehicle.years[1]))

    def observed(self) -> dict[tuple[int, bool], int]:
        return {key: len(e.frame.data) for key, e in self.app.m.stats.by_id.items()
                if not e.frame.is_remote and not e.frame.is_error and not (0x7DF <= key[0] <= 0x7EF and not key[1])}

    def find_matching(self) -> list:
        from .dbc_match import rank

        observed = self.observed()
        dpg.configure_item("match_win", show=True)
        dpg.delete_item("match_table", children_only=True, slot=1)
        if len(observed) < 3:
            dpg.set_value("match_info", "Not enough traffic captured yet: connect to the car (Listen only), start the "
                                        "engine, wait about 10 s, then try again.")
            self.matches = []
            return []
        self.matches = rank(observed, self.catalog, limit=20, cache=self._dbc_cache)
        dpg.set_value("match_info", f"{len(observed)} CAN IDs captured. 'Explains' = share of them each database "
                      "defines with the right length. Load the best, then check a signal you can verify (vehicle "
                      "speed vs speedometer or GPS, engine speed vs tachometer) before trusting it.")
        for r in self.matches:
            with dpg.table_row(parent="match_table"):
                dpg.add_button(label="Load", user_data=r.path, callback=lambda s, a, u: self.load_path(u))
                dpg.add_text(f"{r.explained * 100:.0f} %")
                dpg.add_text(f"{r.matched}/{r.observed}")
                dpg.add_text(f"{r.precision * 100:.0f} %")
                dpg.add_text(_short_path(r.path))
                dpg.add_text(", ".join(r.vehicles[:3]) + (" ..." if len(r.vehicles) > 3 else "") or "-")
        if not self.matches:
            dpg.set_value("match_info", "No database defines any of the captured IDs. OBD-II diagnostics still work.")
        return self.matches

    def load_path(self, path: str) -> None:
        try:
            db = load_dbc(path)
        except OSError as exc:
            self.app.m.error(f"DBC {path}: {exc}")
            return
        self.current_paths = [path]
        self.set_database(db, _short_path(path))
        self.app.m.info(f"loaded {_short_path(path)}: {len(db.messages)} messages")

    def _open_save(self) -> None:
        if not self.current_paths:
            self.app.m.error("load a database first (vehicle, DBC file or a matching database)")
            return
        dpg.set_value("sv_msg", "")
        dpg.configure_item("save_veh_win", show=True)

    def _save_vehicle(self) -> None:
        make, model = dpg.get_value("sv_make").strip(), dpg.get_value("sv_model").strip()
        first, last = dpg.get_value("sv_from"), dpg.get_value("sv_to")
        if not make or not model or last < first:
            dpg.set_value("sv_msg", "make, model and a valid year range are needed")
            return
        vehicle = Vehicle(make, model, (first, last), tuple(self.current_paths), True, dpg.get_value("sv_notes"))
        path = save_user_vehicle(vehicle)
        self.catalog = Catalog.load()
        dpg.configure_item("veh_make", items=self.catalog.makes())
        dpg.configure_item("save_veh_win", show=False)
        self.app.m.info(f"saved {vehicle.label} to {path}")

    # -- vehicle selection ---------------------------------------------------------------------
    def _on_make(self, sender, make: str) -> None:
        models = self.catalog.models(make)
        dpg.configure_item("veh_model", items=models)
        dpg.set_value("veh_model", models[0] if models else "")
        self._on_model(None, dpg.get_value("veh_model"))

    def _on_model(self, sender, model: str) -> None:
        years = [str(y) for y in self.catalog.years(dpg.get_value("veh_make"), model)]
        dpg.configure_item("veh_year", items=years)
        dpg.set_value("veh_year", years[0] if years else "")

    def select_vehicle(self, make: str, model: str, year: int) -> bool:
        """Selects and loads a vehicle (used to restore the last one at start-up)."""
        if self.catalog.find(make, model, int(year)) is None:
            return False
        dpg.set_value("veh_make", make)
        self._on_make(None, make)
        dpg.set_value("veh_model", model)
        self._on_model(None, model)
        dpg.set_value("veh_year", str(year))
        self.load_selected_vehicle()
        return True

    def load_selected_vehicle(self) -> None:
        make, model, year = dpg.get_value("veh_make"), dpg.get_value("veh_model"), dpg.get_value("veh_year")
        vehicle = self.catalog.find(make, model, int(year)) if year else None
        if vehicle is None:
            dpg.set_value("veh_info", "choose make, model and year")
            return
        self.app.remember_vehicle(make, model, int(year))
        db = Database(source=vehicle.label)
        candidates = [] if vehicle.dbc else self.catalog.candidates_for(vehicle, int(year))
        paths = list(vehicle.dbc) or (list(candidates[0]) if candidates else [])
        self.current_paths = paths
        for path in paths:
            try:
                db = db.merge(load_dbc(path))
            except OSError as exc:
                self.app.m.error(f"{vehicle.label}: cannot read {path}: {exc}")
        self.set_database(db, vehicle.label)
        hint = " Use the Diagnostics tab for OBD-II." if vehicle.obd else ""
        if not vehicle.dbc and candidates:
            dpg.set_value("veh_info", f"{vehicle.label}: no verified database. Loaded a CANDIDATE from a similar "
                          f"vehicle ({_short_path(paths[0])}); confirm it with Find matching database on the car.")
        elif not vehicle.dbc:
            dpg.set_value("veh_info", f"{vehicle.label}: no CAN signal database; {vehicle.notes}{hint}")
        self.app.m.info(f"vehicle: {vehicle.label} ({db.signal_count()} signals)")

    def _on_dbc_file(self, sender, app_data) -> None:
        path = app_data.get("file_path_name") if app_data else None
        if not path:
            return
        try:
            db = load_dbc(path)
        except OSError as exc:
            self.app.m.error(f"DBC {path}: {exc}")
            return
        self.current_paths = [path]
        self.set_database(db, path)
        self.app.m.info(f"loaded {path}: {len(db.messages)} messages, {db.signal_count()} signals")

    def set_database(self, db: Database, label: str) -> None:
        self.db = db
        self.app.database = db
        self.app.dirty = True  # the Trace shows its names
        for r in self.rows:
            if dpg.does_item_exist(r["popup"]):
                dpg.delete_item(r["popup"])
        dpg.delete_item("sigdb", children_only=True, slot=1)
        self.rows.clear()
        self._by_message.clear()
        self._seen.clear()
        for msg in sorted(db.messages, key=lambda m: (m.is_extended, m.frame_id)):
            for sig in msg.signals:
                item = MessageSignal(msg, sig)
                with dpg.table_row(parent="sigdb") as row:
                    sel = dpg.add_selectable(label=sig.name, span_columns=True)
                    cells = [dpg.add_text(t) for t in (msg.name, msg.id_text, "", sig.unit, _fmt(sig.minimum),
                                                        _fmt(sig.maximum), sig.comment.replace("\n", " "))]
                with dpg.popup(sel, mousebutton=dpg.mvMouseButton_Right) as popup:
                    dpg.add_menu_item(label="Plot in Graphics", user_data=item,
                                      callback=lambda s, a, u: self.app.plot_items([u], switch=True))
                    dpg.add_menu_item(label="Copy", user_data=item,
                                      callback=lambda s, a, u: self.app.set_clipboard([u]))
                entry = {"row": row, "sel": sel, "value": cells[2], "item": item, "popup": popup,
                         "search": f"{sig.name} {msg.name} {msg.id_text} {sig.comment}".upper()}
                self.rows.append(entry)
                self._by_message.setdefault((msg.frame_id, msg.is_extended), []).append(entry)
        dpg.set_value("veh_info", f"{label}: {len(db.messages)} messages, {db.signal_count()} signals")
        self.apply_search()

    # -- selection ------------------------------------------------------------------------------
    def selected(self) -> list[MessageSignal]:
        return [r["item"] for r in self.rows if dpg.get_value(r["sel"])]

    def select(self, state: bool, names: list[str] | None = None) -> None:
        for r in self.rows:
            if names is None or r["item"].name in names:
                dpg.set_value(r["sel"], state)

    def apply_search(self) -> None:
        q = (dpg.get_value("sig_search") or "").strip().upper()
        for r in self.rows:
            dpg.configure_item(r["row"], show=not q or q in r["search"])

    def plot_selected(self) -> int:
        items = self.selected()
        if not items:
            dpg.set_value("sigdb_msg", "select one or more signals first")
            return 0
        return self.app.plot_items(items, switch=True)

    def copy_selected(self) -> None:
        items = self.selected()
        self.app.set_clipboard(items)
        dpg.set_value("sigdb_msg", f"copied {len(items)} signal(s): paste them in Graphics (Ctrl+V)")

    # -- live values ----------------------------------------------------------------------------
    def refresh(self) -> None:
        by_id = self.app.m.stats.by_id
        for key, entries in self._by_message.items():
            stats = by_id.get(key)
            if stats is None or self._seen.get(key) == stats.count:
                continue
            self._seen[key] = stats.count
            for e in entries:
                value = e["item"].decode(stats.frame)
                if value is None:
                    continue
                raw = e["item"].signal.raw(stats.frame.data)
                label = e["item"].signal.text(raw) if raw is not None else None
                dpg.set_value(e["value"], f"{_fmt(value)} ({label})" if label else _fmt(value))

    def reset(self) -> None:
        self._seen.clear()
        for r in self.rows:
            dpg.set_value(r["value"], "")


def _short_path(path: str) -> str:
    parts = path.replace("\\", "/").split("/")
    if "databases" in parts:
        return "/".join(parts[parts.index("databases") + 1:])
    return "/".join(parts[-2:])


# ======================================================================================================
class DiagnosticsPanel:
    """OBD-II: supported PIDs, live values with polling, trouble codes with descriptions, VIN, findings."""

    def __init__(self, app: AnalyzerApp) -> None:
        self.app = app
        self.obd = ObdSession(app.m)
        self.rows: dict[int, dict] = {}
        self._findings_key = None

    def build(self) -> None:
        with dpg.group(horizontal=True):
            caption("Read     ")
            dpg.add_button(label="Scan supported", callback=self.obd.scan_supported)
            dpg.add_button(label="Read codes", callback=self.obd.read_dtcs)
            dpg.add_button(label="Read VIN", callback=self.obd.read_vin)
            button("Clear codes...", lambda: dpg.configure_item("clear_dtc_modal", show=True), "danger")
            dpg.add_checkbox(label="29-bit IDs", callback=lambda s, v: setattr(self.obd, "extended", v))
        with dpg.group(horizontal=True):
            caption("Live data")
            dpg.add_checkbox(label="Poll selected", tag="obd_poll", callback=self._on_poll)
            dpg.add_input_int(tag="obd_interval", label="ms/request", width=80, default_value=50, min_value=10,
                              min_clamped=True, step=0, callback=self._on_poll)
            button("Plot selected", self.plot_selected, "primary")
        with dpg.group(horizontal=True):
            dpg.add_text("VIN: -", tag="obd_vin")
            dpg.add_text("   MIL: -", tag="obd_mil")
            dpg.add_text("   ECUs: -", tag="obd_ecus", color=COLOR_DIM)
            dpg.add_text("", tag="obd_neg", color=SEVERITY_COLORS["warning"])
        dpg.add_text("Needs a normal (not listen-only) connection to the OBD port. Select PIDs (click rows), "
                     "tick Poll, then plot them. Read codes with the engine running or ignition on.",
                     color=COLOR_DIM, wrap=0)
        with dpg.group(horizontal=True):
            with dpg.child_window(width=520, border=False):
                with dpg.table(tag="obd_pids", header_row=True, row_background=True, borders_innerV=True,
                               scrollY=True, freeze_rows=1, policy=dpg.mvTable_SizingFixedFit, height=-1):
                    for label, width in [("Parameter", 230), ("PID", 45), ("Value", 90), ("Unit", 50),
                                         ("Supported", 0)]:
                        if width:
                            dpg.add_table_column(label=label, width_fixed=True, init_width_or_weight=width)
                        else:
                            dpg.add_table_column(label=label, width_stretch=True)
                    for pid in PIDS.values():
                        with dpg.table_row() as row:
                            sel = dpg.add_selectable(label=pid.name, span_columns=True)
                            dpg.add_text(f"{pid.pid:02X}")
                            value = dpg.add_text("")
                            dpg.add_text(pid.unit)
                            supported = dpg.add_text("?", color=COLOR_DIM)
                        self.rows[pid.pid] = {"row": row, "sel": sel, "value": value, "supported": supported}
                dpg.bind_item_theme("obd_pids", "theme_compact_table")
            with dpg.child_window(border=False):
                caption("Trouble codes")
                with dpg.table(tag="obd_dtcs", header_row=True, row_background=True, borders_innerV=True,
                               policy=dpg.mvTable_SizingFixedFit):
                    dpg.add_table_column(label="Type", width_fixed=True, init_width_or_weight=80)
                    dpg.add_table_column(label="Code", width_fixed=True, init_width_or_weight=70)
                    dpg.add_table_column(label="Meaning", width_stretch=True)
                dpg.add_spacer(height=6)
                caption("Findings")
                dpg.add_group(tag="obd_findings")
        with dpg.window(label="Clear trouble codes", modal=True, show=False, tag="clear_dtc_modal", no_resize=True,
                        width=420, height=150):
            dpg.add_text("Clearing erases stored codes and freeze-frame data and resets the readiness "
                         "monitors on every ECU. Do it with the engine off, after the fault is fixed.", wrap=400)
            with dpg.group(horizontal=True):
                button("Clear codes", self._confirm_clear, "danger")
                dpg.add_button(label="Cancel", callback=lambda: dpg.configure_item("clear_dtc_modal", show=False))

    def _confirm_clear(self) -> None:
        dpg.configure_item("clear_dtc_modal", show=False)
        self.obd.clear_dtcs()
        self.app.m.info("OBD: clear trouble codes requested")

    def selected_pids(self) -> list[int]:
        return [pid for pid, r in self.rows.items() if dpg.get_value(r["sel"])]

    def _on_poll(self, *_) -> None:
        self.obd.poll = self.selected_pids()
        self.obd.interval_s = max(10, dpg.get_value("obd_interval")) / 1000.0
        self.obd.polling = bool(dpg.get_value("obd_poll"))
        if self.obd.polling and not self.obd.poll:
            dpg.set_value("obd_poll", False)
            self.obd.polling = False
            self.app.m.error("OBD: select the PIDs to poll first")

    def plot_selected(self) -> int:
        pids = self.selected_pids()
        if not pids:
            self.app.m.error("OBD: select PIDs to plot")
            return 0
        if not self.obd.polling:
            dpg.set_value("obd_poll", True)
        self._on_poll()
        return self.app.plot_items([PidSignal(PIDS[p]) for p in pids], switch=True)

    def tick(self) -> None:
        if self.obd.polling:
            selected = self.selected_pids()
            if selected != self.obd.poll:
                self.obd.poll = selected
        self.obd.tick()

    def refresh(self) -> None:
        s = self.obd.state
        now = time.monotonic()
        for pid, r in self.rows.items():
            if pid in s.values:
                stale = now - s.updated.get(pid, 0) > 3
                dpg.set_value(r["value"], _fmt(round(s.values[pid], 3)))
                dpg.configure_item(r["value"], color=COLOR_DIM if stale else COLOR_TEXT)
            if s.supported:
                ok = pid in s.supported
                dpg.set_value(r["supported"], "yes" if ok else "no")
                dpg.configure_item(r["supported"], color=COLOR_OK if ok else COLOR_DIM)
        dpg.set_value("obd_vin", f"VIN: {s.vin or '-'}")
        mil = "-" if s.mil_on is None else ("ON" if s.mil_on else "off")
        dpg.set_value("obd_mil", f"   MIL: {mil}" + (f" ({s.dtc_count} code(s))" if s.dtc_count is not None else ""))
        dpg.configure_item("obd_mil", color=SEVERITY_COLORS["fault"] if s.mil_on else COLOR_TEXT)
        dpg.set_value("obd_ecus", "   ECUs: " + (", ".join(f"{e:X}" for e in sorted(s.ecus)) or "-"))
        dpg.set_value("obd_neg", f"   {s.last_negative}" if s.last_negative else "")
        findings = analyze(s)
        key = (tuple((f.severity, f.text) for f in findings), tuple((k, tuple(v)) for k, v in s.dtcs.items()))
        if key == self._findings_key:
            return
        self._findings_key = key
        dpg.delete_item("obd_dtcs", children_only=True, slot=1)
        for kind, codes in s.dtcs.items():
            for code in codes:
                with dpg.table_row(parent="obd_dtcs"):
                    dpg.add_text(kind)
                    dpg.add_text(code, color=SEVERITY_COLORS["fault" if kind == "stored" else "warning"])
                    dpg.add_text(describe_dtc(code))
        dpg.delete_item("obd_findings", children_only=True)
        for f in findings:
            dpg.add_text(f"[{f.severity}] {f.text}", parent="obd_findings", color=SEVERITY_COLORS[f.severity],
                         wrap=0)


# ======================================================================================================
class ValuesPanel:
    """Current, minimum and maximum of every plotted signal (min/max are captured automatically)."""

    def __init__(self, app: AnalyzerApp) -> None:
        self.app = app
        self._names: tuple[str, ...] = ()
        self._cells: dict[str, list[int]] = {}

    def build(self) -> None:
        with dpg.group(horizontal=True):
            dpg.add_button(label="Reset min/max", callback=lambda: self.app.reset_minmax())
            dpg.add_text("Min and max are captured from every value received since the signal was added "
                         "(or since the last reset).", color=COLOR_DIM)
        with dpg.table(tag="values_table", header_row=True, row_background=True, borders_innerV=True,
                       policy=dpg.mvTable_SizingFixedFit, scrollY=True, height=-1):
            for label, width in [("Signal", 260), ("Plot", 45), ("Axis", 45), ("Value", 110), ("Min", 110),
                                 ("Max", 110), ("Unit", 0)]:
                if width:
                    dpg.add_table_column(label=label, width_fixed=True, init_width_or_weight=width)
                else:
                    dpg.add_table_column(label=label, width_stretch=True)

    def refresh(self) -> None:
        signals = self.app._signals
        names = tuple(signals)
        if names != self._names:
            self._names = names
            dpg.delete_item("values_table", children_only=True, slot=1)
            self._cells.clear()
            for name in names:
                with dpg.table_row(parent="values_table"):
                    self._cells[name] = [dpg.add_text(t) for t in (name, "", "", "", "", "", "")]
        for name, entry in signals.items():
            cells = self._cells.get(name)
            if not cells:
                continue
            ys = entry["ys"]
            values = (name, str(entry["plot"] + 1), f"Y{entry['axis']}", _fmt(ys[-1]) if ys else "-",
                      "-" if entry["min"] is None else _fmt(entry["min"]),
                      "-" if entry["max"] is None else _fmt(entry["max"]),
                      getattr(entry["signal"], "unit", ""))
            for cell, value in zip(cells, values, strict=True):
                dpg.set_value(cell, value)
