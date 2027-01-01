"""Colours, themes and layout helpers of the analyzer GUI.

Rules (see docs/UI_SPEC.md, checked by tests/test_gui_style.py): the outline of every control has at least 3:1
contrast with the panel behind it (WCAG 1.4.11) and text at least 4.5:1 with its own background (WCAG 1.4.3)."""

from __future__ import annotations

import dearpygui.dearpygui as dpg

Color = tuple[int, int, int, int]

PANEL: Color = (30, 32, 36, 255)
TEXT: Color = (238, 240, 243, 255)
CAPTION: Color = (140, 200, 255, 255)
OUTLINE: Color = (138, 150, 168, 255)
DIVIDER: Color = (95, 104, 118, 255)
BUTTON: Color = (66, 76, 92, 255)
FIELD: Color = (16, 17, 20, 255)  # darker than the panel, so fields and buttons do not look alike
CHECK: Color = (110, 190, 255, 255)

# fill of the buttons that carry a meaning: (normal, hovered)
FILLS: dict[str, tuple[Color, Color]] = {
    "theme_primary": ((25, 100, 185, 255), (31, 107, 192, 255)),     # the main action of a group
    "theme_connected": ((30, 120, 60, 255), (32, 123, 65, 255)),     # running
    "theme_stopped": ((160, 88, 0, 255), (163, 90, 2, 255)),         # view stopped
    "theme_recording": ((180, 40, 40, 255), (198, 50, 50, 255)),     # recording
    "theme_danger": ((105, 42, 46, 255), (150, 50, 55, 255)),        # removes something
}


def contrast(a: Color, b: Color) -> float:
    """WCAG contrast ratio, 1 to 21."""
    def luminance(color: Color) -> float:
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (v / 255 for v in color[:3])]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def build_themes() -> None:
    colors = {
        dpg.mvThemeCol_WindowBg: PANEL, dpg.mvThemeCol_ChildBg: PANEL, dpg.mvThemeCol_Text: TEXT,
        dpg.mvThemeCol_PopupBg: (40, 43, 49, 255), dpg.mvThemeCol_MenuBarBg: (40, 43, 49, 255),
        dpg.mvThemeCol_Border: OUTLINE, dpg.mvThemeCol_Separator: DIVIDER,
        dpg.mvThemeCol_Button: BUTTON, dpg.mvThemeCol_ButtonHovered: (86, 100, 122, 255),
        dpg.mvThemeCol_ButtonActive: (45, 120, 205, 255),
        dpg.mvThemeCol_FrameBg: FIELD, dpg.mvThemeCol_FrameBgHovered: (34, 40, 50, 255),
        dpg.mvThemeCol_FrameBgActive: (38, 52, 72, 255), dpg.mvThemeCol_CheckMark: CHECK,
        dpg.mvThemeCol_Header: (38, 80, 130, 255), dpg.mvThemeCol_HeaderHovered: (48, 96, 152, 255),
        dpg.mvThemeCol_Tab: (52, 59, 71, 255), dpg.mvThemeCol_TabHovered: (48, 110, 180, 255),
        dpg.mvThemeCol_TabActive: (25, 100, 185, 255),
        dpg.mvThemeCol_TableHeaderBg: (52, 59, 71, 255), dpg.mvThemeCol_TableBorderLight: (70, 77, 88, 255),
    }
    with dpg.theme() as base, dpg.theme_component(dpg.mvAll):
        for key, color in colors.items():
            dpg.add_theme_color(key, color)
        dpg.add_theme_style(dpg.mvStyleVar_FrameBorderSize, 1)
        dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, 4)
        dpg.add_theme_style(dpg.mvStyleVar_FramePadding, 7, 4)
        dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing, 8, 6)
    with dpg.theme_component(dpg.mvCollapsingHeader, parent=base):  # quieter than buttons and selected rows
        dpg.add_theme_color(dpg.mvThemeCol_Header, (52, 59, 71, 255))
    dpg.bind_theme(base)
    for tag, (normal, hovered) in FILLS.items():
        with dpg.theme(tag=tag), dpg.theme_component(dpg.mvButton):
            dpg.add_theme_color(dpg.mvThemeCol_Button, normal)
            dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, hovered)
    with dpg.theme(tag="theme_list_button"), dpg.theme_component(dpg.mvButton):
        dpg.add_theme_style(dpg.mvStyleVar_ButtonTextAlign, 0.0, 0.5)
    with dpg.theme(tag="theme_compact_table"), dpg.theme_component(dpg.mvTable):
        dpg.add_theme_style(dpg.mvStyleVar_CellPadding, 4, 1)
        dpg.add_theme_style(dpg.mvStyleVar_FramePadding, 4, 0)  # selectable and text cells on the same line
        dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing, 8, 3)


def button(label: str, callback, kind: str | None = None, tip: str | None = None, **kwargs) -> int | str:
    """A button; kind "primary" or "danger" gives it the matching fill."""
    item = dpg.add_button(label=label, callback=callback, **kwargs)
    if kind:
        dpg.bind_item_theme(item, f"theme_{kind}")
    if tip:
        with dpg.tooltip(item):
            dpg.add_text(tip)
    return item


def caption(text: str) -> None:
    """Name of a group of controls."""
    dpg.add_text(text, color=CAPTION)


def divider() -> None:
    """Vertical line between two groups of a toolbar row."""
    with dpg.drawlist(width=9, height=24):
        dpg.draw_line((4, 1), (4, 23), color=DIVIDER, thickness=1)
