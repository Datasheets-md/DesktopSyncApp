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


def test_a_click_on_the_workspace_opens_the_switcher_and_it_stays(window, repo):
    from PySide6.QtTest import QTest
    window.open_folder(repo.root)
    window.workspaces = [{"id": 200, "name": "Production"}]
    window.show()
    QTest.qWait(200)                                # the window active, as when somebody clicks
    button = window.work.workspace
    QTest.mouseClick(button, gui.Qt.LeftButton, pos=button.value.geometry().center())
    QTest.qWait(200)
    foldout = window.findChild(gui.Foldout)
    assert foldout and foldout.isVisible() and foldout.findChild(gui.WorkspacePanel).isVisible()
    QTest.mouseClick(foldout, gui.Qt.LeftButton, pos=foldout.rect().bottomRight() - gui.QPoint(20, 20))
    QTest.qWait(50)
    assert window.findChild(gui.Foldout) is None
    window.show_switcher()
    QTest.keyClick(window.findChild(gui.WorkspacePanel).filter, gui.Qt.Key_Escape)
    QTest.qWait(50)
    assert window.findChild(gui.Foldout) is None


def test_picking_a_workspace_that_is_not_here_clones_it(window, repo, monkeypatch):
    from PySide6.QtTest import QTest
    window.open_folder(repo.root)
    window.workspaces = [{"id": 200, "name": "Production"}]
    window.show()
    picked = []
    monkeypatch.setattr(window, "do_clone", picked.append)
    window.show_switcher()
    rows = window.findChild(gui.WorkspacePanel).list
    QTest.mouseClick(rows.viewport(), gui.Qt.LeftButton,
                     pos=rows.visualItemRect(rows.item(rows.count() - 1)).center())
    assert picked == [{"id": 200, "name": "Production"}]


def test_changing_the_server_leaves_the_other_servers_working_copy(window, repo):
    window.open_folder(repo.root)
    window.set_server("https://prod.test")
    assert window.pages.currentWidget() is window.start
    assert not window.on_server(str(repo.root))     # so a sign-in or a restart does not reopen it
    window.set_server(repo.state["server"])
    assert window.on_server(str(repo.root))


def test_a_working_copy_of_a_server_not_signed_in_to_says_so(window, repo, monkeypatch):
    monkeypatch.setattr(gui, "_signed_in", lambda server: False)
    window.open_folder(repo.root)
    assert "not signed in there" in window.alert.text.text()
    window.alert.slot()
    assert window.server == repo.state["server"] and window.pages.currentWidget() is window.signin


def test_get_started_clones_with_the_library_format_chosen_there(window, repo, monkeypatch):
    start, cloned = window.start, []
    monkeypatch.setattr(window, "do_clone", lambda workspace, cad=None: cloned.append((workspace["id"], cad)))
    start.show_workspaces([{"id": 200, "name": "Production", "cad_tool": "altium"}], {})
    assert start.cad_button.text() == "Workspace setting (Altium)"
    start.do_primary()
    start.set_cad("kicad")
    assert start.cad_button.text() == "KiCad"
    start.do_primary()
    assert cloned == [(200, None), (200, "kicad")]


def test_get_started_shows_and_sets_the_format_of_a_working_copy_here(window, repo):
    start = window.start
    repo.set_config(cad="none")
    start.show_workspaces([{"id": 7, "name": "Test"}], {7: str(repo.root)})
    assert start.cad_button.text() == "None"
    start.set_cad("altium")
    assert repo.config()["cad"] == "altium" and start.cad is None
