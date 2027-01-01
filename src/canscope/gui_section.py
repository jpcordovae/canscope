"""Zoom section: a movable window over the main plots and a second plot that shows only that stretch of time."""

from __future__ import annotations

import bisect
from typing import TYPE_CHECKING

import dearpygui.dearpygui as dpg

if TYPE_CHECKING:
    from .gui import AnalyzerApp

COLOR_SECTION = (255, 170, 60, 255)
Y_AXIS_KINDS = (dpg.mvYAxis, dpg.mvYAxis2, dpg.mvYAxis3)
MIN_WIDTH_S = 1e-4
HOLD_FRAMES = 3  # rendered frames an axis stays locked after we set it; then the mouse can move it again


class ZoomSection:
    """Two-way link: moving the shaded window changes the zoom plot, and panning or zooming the zoom plot moves
    the window. The main plots are never touched, so they can keep running live."""

    def __init__(self, app: AnalyzerApp) -> None:
        self.app = app
        self.on = False
        self.lo, self.hi = 0.0, 1.0
        self.dragging = False
        self._behind = 0.0  # distance from the newest sample, kept when the section moves with live data
        self._hold = 0
        self._height = 0
        self._shape: tuple = ()
        self._series: dict[str, int] = {}
        self._y: list[int | None] = [None, None, None]

    # -- build ---------------------------------------------------------------------------------
    def build_toggle(self) -> None:
        dpg.add_checkbox(label="Zoom section", tag="sec_on", callback=lambda s, v: self.enable(v))
        with dpg.tooltip(dpg.last_item()):
            dpg.add_text("Opens a second plot that shows only the shaded section of the main plots.\n"
                         "Drag the edges of the shaded window to resize it and its centre point to move it,\n"
                         "or pan / zoom the lower plot: the window follows.")

    def build_controls(self) -> None:
        with dpg.group(horizontal=True, tag="sec_controls", show=False):
            dpg.add_text("Section of plot", color=COLOR_SECTION)
            dpg.add_combo(["1"], tag="sec_plot", default_value="1", width=45, label="from",
                          callback=lambda: self.refresh_data())
            dpg.add_input_float(tag="sec_from", label="s, length", width=85, step=0, format="%.4f", on_enter=True,
                                callback=lambda: self._on_typed())
            dpg.add_input_float(tag="sec_len", label="s", width=75, step=0, format="%.4f", on_enter=True,
                                callback=lambda: self._on_typed())
            dpg.add_checkbox(label="Move with live", tag="sec_live", callback=lambda: self._remember_distance())
            with dpg.tooltip(dpg.last_item()):
                dpg.add_text("On: the section stays at the same distance from the newest data.\n"
                             "Off: it stays on the data you chose, even after that scrolls out of the main plot.")
            dpg.add_button(label="Show in main plot", callback=lambda: self.go_to())
            with dpg.tooltip(dpg.last_item()):
                dpg.add_text("Stops the main plots around the section. Resume live goes back.")

    def build_plot(self) -> None:
        with dpg.plot(tag="sec_view", height=200, width=-1, show=False, no_title=True):
            dpg.add_plot_legend()
            dpg.add_plot_axis(dpg.mvXAxis, label="zoom section: time (s)", tag="sec_x")
            self._y[0] = dpg.add_plot_axis(dpg.mvYAxis, label="Y1")

    def add_window(self) -> int:
        """Adds the shaded window to the main plot being built."""
        return dpg.add_drag_rect(color=COLOR_SECTION, show=self.on, no_fit=True, callback=self._on_window_moved,
                                 default_value=(self.lo, 0.0, self.hi, 1.0))

    def plots_changed(self) -> None:
        labels = [str(n + 1) for n in range(len(self.app._plots))]
        dpg.configure_item("sec_plot", items=labels)
        if dpg.get_value("sec_plot") not in labels:
            dpg.set_value("sec_plot", labels[-1])

    # -- section -------------------------------------------------------------------------------
    def enable(self, on: bool) -> None:
        self.on = on
        dpg.set_value("sec_on", on)
        dpg.configure_item("sec_controls", show=on)
        dpg.configure_item("sec_view", show=on)
        for plot in self.app._plots:
            dpg.configure_item(plot["window"], show=on)
        if on:
            lo, hi = self.app.x_view()
            self.set_range(lo + (hi - lo) * 0.5, lo + (hi - lo) * 0.8)
        self._layout()

    def set_range(self, lo: float, hi: float, from_zoom_plot: bool = False, keep_distance: bool = False) -> None:
        lo, hi = min(lo, hi), max(lo, hi)
        self.lo, self.hi = lo, max(hi, lo + MIN_WIDTH_S)
        if not keep_distance:
            self._remember_distance()
        if not from_zoom_plot:
            dpg.set_axis_limits("sec_x", self.lo, self.hi)
            self._hold = HOLD_FRAMES
        for tag, value in (("sec_from", self.lo), ("sec_len", self.hi - self.lo)):
            if not dpg.is_item_active(tag):
                dpg.set_value(tag, value)
        self._place_windows()
        self.refresh_data()

    def go_to(self) -> None:
        """Stops the main plots around the section."""
        margin = self.hi - self.lo
        self.app.show_x(self.lo - margin, self.hi + margin)

    def _remember_distance(self) -> None:
        end = self.app.newest()
        self._behind = end - self.hi if end is not None else 0.0

    def _on_typed(self) -> None:
        start = dpg.get_value("sec_from")
        self.set_range(start, start + max(dpg.get_value("sec_len"), MIN_WIDTH_S))

    def _on_window_moved(self, sender, *_) -> None:
        self.dragging = True
        x1, _, x2, _ = dpg.get_value(sender)[:4]
        self.set_range(x1, x2)

    def _place_windows(self) -> None:
        for plot in self.app._plots:  # full height of each plot, whatever its Y scale is
            bottom, top = dpg.get_axis_limits(plot["y"][0])
            if top <= bottom:
                bottom, top = 0.0, 1.0
            dpg.set_value(plot["window"], (self.lo, bottom, self.hi, top))

    # -- per frame -----------------------------------------------------------------------------
    def tick(self) -> None:
        if not self.on:
            return
        if self.dragging and not dpg.is_mouse_button_down(dpg.mvMouseButton_Left):
            self.dragging = False
        self._layout()
        self._place_windows()
        if not dpg.is_item_visible("sec_view"):
            return
        if self._hold:
            self._hold -= 1
            if not self._hold:
                dpg.set_axis_limits_auto("sec_x")
            return
        lo, hi = dpg.get_axis_limits("sec_x")
        tolerance = (self.hi - self.lo) * 1e-3 + abs(self.hi) * 1e-6
        if hi > lo and (abs(lo - self.lo) > tolerance or abs(hi - self.hi) > tolerance):
            self.set_range(lo, hi, from_zoom_plot=True)  # the user panned or zoomed the zoom plot

    def refresh(self) -> None:
        """New data arrived."""
        if not self.on:
            return
        end = self.app.newest()
        if dpg.get_value("sec_live") and self.app.is_live() and end is not None and not self._busy():
            hi = end - self._behind
            self.set_range(hi - (self.hi - self.lo), hi, keep_distance=True)
        else:
            self.refresh_data()

    def _busy(self) -> bool:
        held = any(dpg.is_mouse_button_down(b) for b in (dpg.mvMouseButton_Left, dpg.mvMouseButton_Right))
        return self.dragging or (held and dpg.is_item_hovered("sec_view"))

    def refresh_data(self) -> None:
        if not self.on:
            return
        source = int(dpg.get_value("sec_plot") or 1) - 1
        entries = {n: e for n, e in self.app._signals.items() if e["plot"] == source}
        shape = tuple((n, e["axis"]) for n, e in entries.items())
        if shape != self._shape:
            self._rebuild_series(entries)
            self._shape = shape
        ranges: dict[int, list[float]] = {}
        for name, e in entries.items():
            xs = e["xs"]
            # one sample more on each side, so lines reach the borders
            i = max(bisect.bisect_left(xs, self.lo) - 1, 0)
            j = bisect.bisect_right(xs, self.hi) + 1
            ys = e["ys"][i:j]
            dpg.set_value(self._series[name], [xs[i:j], ys])
            if ys:
                ranges.setdefault(e["axis"], []).extend((min(ys), max(ys)))
        for axis, values in ranges.items():
            lo, hi = min(values), max(values)
            pad = (hi - lo) * 0.05 or max(abs(hi) * 0.05, 1.0)
            dpg.set_axis_limits(self._y[axis - 1], lo - pad, hi + pad)

    def _rebuild_series(self, entries: dict) -> None:
        for series in self._series.values():
            dpg.delete_item(series)
        self._series.clear()
        used = {e["axis"] for e in entries.values()}
        for n in (1, 2):
            axis = self._y[n]
            if n + 1 in used and axis is None:
                self._y[n] = dpg.add_plot_axis(Y_AXIS_KINDS[n], label=f"Y{n + 1}", opposite=True, parent="sec_view")
            elif axis is not None:
                dpg.configure_item(axis, show=n + 1 in used)
        for name, e in entries.items():
            self._series[name] = dpg.add_line_series([], [], label=self.app._series_label(e),
                                                     parent=self._y[e["axis"] - 1])

    def _layout(self) -> None:
        """Main plots above, zoom plot below, sharing the space left under the controls."""
        height = 0
        if self.on:
            space = dpg.get_item_rect_size("graph_area")[1] - dpg.get_item_pos("plots_box")[1]
            height = max(130, int(space * 0.45))
        if height != self._height:
            self._height = height
            if height:
                dpg.configure_item("sec_view", height=height)
            dpg.configure_item("plots_area", height=-(height + 6) if height else -1)

    @property
    def main_height(self) -> int:
        return -(self._height + 6) if self._height else -1
