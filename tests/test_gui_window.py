"""The desktop window against the fake server, offscreen. Skipped without PySide6 (the [gui] extra)."""
import os
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from conftest import PATH
from PySide6.QtCore import QEventLoop, QTimer

from datasheets_md.gui import app as gui


def wait_for(condition, ms=5000):
    loop, waited = QEventLoop(), 0
    while not condition() and waited < ms:
        QTimer.singleShot(20, loop.quit)
        loop.exec()
        waited += 20
    assert condition()


@pytest.fixture
def window(repo, server, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(gui, "PREFS", tmp_path / "home" / "gui.json")
    monkeypatch.setattr(gui, "_signed_in", lambda server: True)
    monkeypatch.setattr(gui.Window, "refresh_account", lambda self: None)
    monkeypatch.setattr(gui.Window, "check_update", lambda self: None)
    monkeypatch.setattr(gui.Window, "repo_client", lambda self: server)
    gui.application()
    win = gui.Window()
    yield win
    win.close()


def test_without_a_working_copy_it_starts_on_get_started(window):
    assert window.pages.currentWidget() is window.start


def test_a_working_copy_shows_its_changes_and_diff(window, repo):
    window.open_folder(repo.root)
    assert window.pages.currentWidget() is window.work
    assert window.work.main.currentWidget() is window.work.empty_view
    params = repo.working(f"{PATH}/parameters.jsonl")
    params.write_text(params.read_text().replace('"1.9"', '"2.1"'))
    window.refresh()
    assert [r["file"] for r in window.rows] == ["parameters.jsonl"]
    assert window.work.main.currentWidget() is window.work.file_view
    assert '"2.1"' in window.work.diff.toPlainText()
    assert not window.work.push.isEnabled()          # a summary first
    window.work.message.setText("VOH is 2.1 V")
    assert window.work.push.isEnabled()


def test_push_sends_the_summary_and_description(window, repo, server):
    window.open_folder(repo.root)
    params = repo.working(f"{PATH}/parameters.jsonl")
    params.write_text(params.read_text().replace('"1.9"', '"2.1"'))
    window.refresh()
    window.work.message.setText("VOH is 2.1 V")
    window.work.description.setPlainText("Table 7.5")
    window.do_push()
    wait_for(lambda: not window.busy() and not window.rows)
    assert server.pushes and window.work.message.text() == ""


def test_the_window_opens_centred_and_comes_back_where_it_was_left(window):
    area = window.screen().availableGeometry()
    assert window.width() <= max(1100, window.minimumWidth()) and window.height() <= max(720, window.minimumHeight())
    assert abs(window.frameGeometry().center().x() - area.center().x()) <= 1
    size = (window.width(), window.height())
    window.close()
    assert gui._prefs()["geometry"]
    again = gui.Window()
    assert (again.width(), again.height()) == size
    again.close()


def test_the_windows_title_bar_tells_menus_buttons_and_caption_apart(window):
    from PySide6.QtWidgets import QMenuBar
    menus = QMenuBar()
    menus.addMenu("&File")
    bar = gui.TitleBar(window, menus)
    bar.resize(1000, 34)
    bar.show()
    wait_for(lambda: bar.isVisible())
    assert bar.zone(bar.maximise.geometry().center()) == "max"
    assert bar.zone(bar.close_button.geometry().center()) == "control"
    first = menus.actionGeometry(menus.actions()[0]).center()
    assert bar.zone(menus.mapTo(bar, first)) == "control"
    assert bar.zone(bar.rect().center()) == "caption"
    bar.show_state(True)
    assert bar.maximise.text() == gui.TitleBar.GLYPHS["restore"]


def test_the_toolbar_text_fits_and_the_tabs_are_equal_halves(window, repo):
    window.open_folder(repo.root)
    window.show()
    work = window.work
    wait_for(lambda: work.workspace.isVisible() and work.workspace.height() > 40)
    for segment in (work.workspace, work.cad, work.pull):
        assert segment.rect().contains(segment.value.geometry())
    assert abs(work.tab_changes.width() - work.tab_history.width()) <= 1


def test_icons_read_the_css_colour_tokens():
    assert gui.theme.colour(gui.C["secondary"]).getRgb() == (255, 255, 255, 153)
