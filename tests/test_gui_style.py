import pytest

pytest.importorskip("dearpygui.dearpygui")

from canscope import gui  # noqa: E402
from canscope import gui_style as style


def test_contrast_formula():
    assert style.contrast((0, 0, 0, 255), (255, 255, 255, 255)) == pytest.approx(21)
    assert style.contrast((90, 90, 90, 255), (90, 90, 90, 255)) == 1


def test_controls_stand_out_and_text_is_readable():
    for surface in (style.PANEL, style.FIELD):
        assert style.contrast(style.OUTLINE, surface) >= 3
    for color in (style.TEXT, style.CAPTION, gui.COLOR_DIM, gui.COLOR_ERROR, gui.COLOR_CHANGED):
        assert style.contrast(color, style.PANEL) >= 4.5
    for fill in (style.BUTTON, style.FIELD, *(c for pair in style.FILLS.values() for c in pair)):
        assert style.contrast(style.TEXT, fill) >= 4.5, fill
