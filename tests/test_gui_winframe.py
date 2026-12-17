"""The Windows title bar's hit test (which pixels are caption, border, maximise): plain logic, tested everywhere."""
from datasheets_md.gui import winframe as wf


def test_edges_resize_and_the_title_bar_drags():
    assert wf.hit(2, 2, 1000, 700, False, "caption") == wf.HTTOPLEFT
    assert wf.hit(998, 698, 1000, 700, False, None) == wf.HTBOTTOMRIGHT
    assert wf.hit(2, 300, 1000, 700, False, None) == wf.HTLEFT
    assert wf.hit(500, 2, 1000, 700, False, "caption") == wf.HTTOP
    assert wf.hit(500, 20, 1000, 700, False, "caption") == wf.HTCAPTION
    assert wf.hit(60, 20, 1000, 700, False, "control") == wf.HTCLIENT      # a menu stays clickable
    assert wf.hit(500, 300, 1000, 700, False, None) == wf.HTCLIENT


def test_the_maximise_button_is_windows_own_so_snap_layouts_show():
    assert wf.hit(900, 2, 1000, 700, False, "max") == wf.HTMAXBUTTON      # even on the top resize edge
    assert wf.hit(900, 20, 1000, 700, True, "max") == wf.HTMAXBUTTON


def test_a_maximised_window_has_no_resize_edges():
    assert wf.hit(2, 2, 1000, 700, True, "caption") == wf.HTCAPTION
    assert wf.hit(998, 698, 1000, 700, True, None) == wf.HTCLIENT
