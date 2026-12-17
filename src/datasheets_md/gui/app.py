"""datasheets.md Desktop (formerly dBsync): the desktop face of dsmd (Spec 27a 4).

Every button calls the same `sync` function as the CLI, in a worker thread,
and the log pane shows the same lines the CLI prints. No logic lives here
that the CLI does not have.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import platformdirs
from PySide6.QtCore import QLoggingCategory, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from . import open_log
from .. import APP_NAME, __version__, auth, library, sync, update, user_dir
from ..http import ApiError, Client
from ..repo import Repo, RepoError

PREFS = user_dir() / "gui.json"
LOG = user_dir() / "gui.log"
APP_ID = "md.datasheets.dbsync"
FROZEN = getattr(sys, "frozen", False)      # PyInstaller binary: no terminal, no venv paths


def _resource(name):
    base = getattr(sys, "_MEIPASS", None)
    return os.path.join(base, name) if base else str(Path(__file__).with_name(name))


def _prefs():
    try:
        return json.loads(PREFS.read_text())
    except (OSError, ValueError):
        return {}


def _save_prefs(**values):
    try:
        PREFS.parent.mkdir(parents=True, exist_ok=True)
        PREFS.write_text(json.dumps({**_prefs(), **values}, indent=2))
    except OSError:
        pass                                # remembered choices only: never block the action


class Worker(QThread):
    line = Signal(str)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, job):
        super().__init__()
        self.job = job

    def run(self):
        try:
            self.done.emit(self.job(self.line.emit))
        except (ApiError, RepoError, auth.AuthError) as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # the window must survive anything a job raises
            self.failed.emit(f"{type(exc).__name__}: {exc}")


class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {__version__}")
        self.resize(720, 640)
        prefs = _prefs()
        self.repo, self.pending = None, None
        self.worker = None

        self.server = QLineEdit(prefs.get("server") or auth.default_server())
        self.who = QLabel("Not signed in")
        self.sign_in = QPushButton("Sign in")
        self.sign_out = QPushButton("Sign out")
        self.workspace = QComboBox()
        self.folder = QLineEdit(prefs.get("folder", ""))
        browse = QPushButton("Browse...")
        self.open_button = QPushButton("Clone here")
        self.folder_state = QLabel()         # what the folder is, read on every change
        self.folder_state.setWordWrap(True)
        self.action = None                   # what open_button does: "clone", "continue" or nothing
        self.toggles = {key: QCheckBox(text) for key, text in
                        (("markdown", "Markdown datasheets"), ("pdf", "PDF datasheets"), ("sqlite", "SQLite database"))}
        self.cad = QComboBox()           # dsmd.toml's `cad`, as item data
        self.pull_button = QPushButton("Pull")
        self.push_button = QPushButton("Push...")
        self.status_tree = QTreeWidget()
        self.status_tree.setHeaderLabels(["Part", "File", "State"])
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)            # no total known: a moving bar that says "alive"
        self.progress.setTextVisible(False)
        self.progress.setMaximumWidth(160)
        self.busy_label = QLabel()
        self.timer = QTimer(self, interval=1000, timeout=self.tick)
        self.started, self.last_line = 0.0, ""
        # The once-a-day check the CLI prints after every command, as a bar over the window.
        self.update_label = QLabel()
        self.update_label.setWordWrap(True)
        self.update_button = QPushButton("Update now")
        self.check_button = QPushButton("Check for updates")
        # An app left open is told too, not only after a job (the check is cached for the hour)
        self.update_timer = QTimer(self, interval=update.CHECK_EVERY * 1000, timeout=self.check_update)
        self.update_timer.start()
        self.update_bar = QWidget()
        bar = QHBoxLayout(self.update_bar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.addWidget(self.update_label, 1)
        bar.addWidget(self.update_button)
        self.update_bar.hide()
        self.checker, self.latest, self.updated_to = None, None, None

        form = QFormLayout()
        form.addRow("Server", self.server)
        account = QHBoxLayout()
        for w in (self.who, self.sign_in, self.sign_out):
            account.addWidget(w)
        form.addRow("Account", account)
        form.addRow("Workspace", self.workspace)
        folder_row = QHBoxLayout()
        for w in (self.folder, browse, self.open_button):
            folder_row.addWidget(w)
        form.addRow("Folder", folder_row)
        form.addRow("", self.folder_state)
        toggle_row = QHBoxLayout()
        for box in self.toggles.values():
            toggle_row.addWidget(box)
        form.addRow("Pull", toggle_row)
        form.addRow("CAD library", self.cad)
        actions = QHBoxLayout()
        actions.addWidget(self.pull_button)
        actions.addWidget(self.push_button)
        actions.addStretch(1)
        actions.addWidget(self.check_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.update_bar)
        layout.addLayout(form)
        layout.addLayout(actions)
        busy = QHBoxLayout()
        busy.addWidget(self.progress)
        busy.addWidget(self.busy_label, 1)
        layout.addLayout(busy)
        layout.addWidget(QLabel("Local changes"))
        layout.addWidget(self.status_tree, 2)
        layout.addWidget(QLabel("Log"))
        layout.addWidget(self.log, 1)

        self.sign_in.clicked.connect(self.do_sign_in)
        self.sign_out.clicked.connect(self.do_sign_out)
        browse.clicked.connect(self.do_browse)
        self.folder.editingFinished.connect(self.inspect_folder)
        self.workspace.currentIndexChanged.connect(lambda _: self.update_open_button())
        self.open_button.clicked.connect(self.do_open)
        self.pull_button.clicked.connect(self.do_pull)
        self.push_button.clicked.connect(self.do_push)
        self.update_button.clicked.connect(self.do_update)
        self.check_button.clicked.connect(self.do_check_update)
        for key, box in self.toggles.items():
            box.toggled.connect(lambda checked, key=key: self.repo and self.repo.set_config(**{key: checked}))
        self.cad.activated.connect(lambda index: self.repo and self.repo.set_config(cad=self.cad.itemData(index)))

        self.refresh_account()
        self.inspect_folder()

    # ----- helpers ---------------------------------------------------------------

    def server_url(self):
        return self.server.text().strip().rstrip("/")

    def client(self, workspace_id=None):
        return Client(self.server_url(), auth.Credentials(self.server_url()), workspace_id)

    def say(self, text):
        self.log.appendPlainText(text)
        self.last_line = text.strip()
        if self.timer.isActive():
            self.tick()

    def tick(self):
        """Elapsed time + the latest log line, so a long job visibly moves."""
        seconds = int(time.monotonic() - self.started)
        self.busy_label.setText(f"{seconds // 60}:{seconds % 60:02d}  {self.last_line}")

    def run(self, job, on_done):
        if self.worker and self.worker.isRunning():
            return
        self.worker = Worker(job)
        self.worker.line.connect(self.say)
        self.worker.done.connect(on_done)
        self.worker.failed.connect(lambda message: (self.say(f"Error: {message}"), self.update_buttons()))
        self.worker.finished.connect(self.update_buttons)
        self.set_busy(True)
        self.worker.start()

    def set_busy(self, busy):
        for w in (self.sign_in, self.sign_out, self.open_button, self.pull_button, self.push_button, self.update_button):
            w.setEnabled(not busy)
        self.progress.setVisible(busy)
        self.busy_label.setVisible(busy)
        if busy:
            self.started, self.last_line = time.monotonic(), "Working..."
            self.tick()
            self.timer.start()
            self.setCursor(Qt.BusyCursor)
        else:
            self.timer.stop()
            self.unsetCursor()

    def update_buttons(self):
        self.set_busy(False)
        signed_in = auth.Credentials(self.server_url()).stored() is not None or bool(os.environ.get("DSMD_TOKEN"))
        self.sign_in.setEnabled(not signed_in)
        self.sign_out.setEnabled(signed_in)
        self.pull_button.setEnabled(self.repo is not None)
        self.update_open_button()
        report = sync.status(self.repo) if self.repo else None
        states = [f["state"] for p in report["parts"] for f in p["files"]] + \
                 [s["state"] for s in report["settings"] + report["datasheets"]] if report else []
        modified = "modified" in states
        blocked = "conflicted" in states or "read-only-edited" in states
        self.push_button.setEnabled(bool(modified) and not blocked)
        self.show_status(report)
        self.check_update()

    def update_open_button(self):
        busy = bool(self.worker and self.worker.isRunning())
        self.open_button.setVisible(self.action is not None)
        self.open_button.setEnabled(not busy and (self.action == "continue" or
                                                  (self.action == "clone" and self.workspace.currentData() is not None)))
        self.open_button.setToolTip("Sign in and pick a workspace first"
                                    if self.action == "clone" and self.workspace.currentData() is None else "")
        self.workspace.setEnabled(self.action == "clone")     # a working copy belongs to its workspace

    def check_update(self):
        """Ask (at most once an hour, cached with the CLI's check) whether a newer release exists;
        runs after every job, in its own thread, so it never holds up a button."""
        if self.checker and self.checker.isRunning():
            return
        self.checker = Worker(lambda say: update.available())
        self.checker.done.connect(self.show_update)
        self.checker.start()

    def do_check_update(self):
        def done(latest):
            self.show_update(latest)
            if not latest:
                QMessageBox.information(self, APP_NAME, f"You have the latest version ({__version__}).")
        self.check_button.setEnabled(False)
        checker = Worker(lambda say: update.check_now())
        checker.done.connect(done)
        checker.failed.connect(lambda message: QMessageBox.warning(self, APP_NAME, f"Could not check for updates: {message}"))
        checker.finished.connect(lambda: self.check_button.setEnabled(True))
        self.manual_checker = checker        # kept, or Qt drops the running thread
        checker.start()

    def show_update(self, latest):
        self.latest = latest
        if not latest or latest == self.updated_to:     # installed; this process is the old version still
            self.update_bar.hide()
            return
        if FROZEN:      # a standalone app: pip cannot replace it
            self.update_label.setText(f"{APP_NAME} {latest} is available (you have {__version__}). "
                                      "Install it the way you installed this app.")
        else:
            self.update_label.setText(f"dsmd {latest} is available (you have {__version__}). "
                                      "Update now, or run: dsmd update")
        self.update_button.setVisible(not FROZEN)
        self.update_bar.show()

    def do_update(self):
        latest = self.latest

        def done(result):
            if result.get("deferred"):
                self.say(f"The update to {latest} continues in a new window; start {APP_NAME} again when it is done.")
            else:
                self.say(f"Updated to dsmd {latest}")
                QMessageBox.information(self, APP_NAME, f"Updated to {latest}. Restart {APP_NAME} to use it.")
            self.updated_to = latest
            self.update_bar.hide()
            self.update_buttons()
        self.run(lambda say: update.update_to(latest, say), done)

    def show_status(self, report):
        self.status_tree.clear()
        if not report:
            return
        for part in report["parts"]:
            for f in part["files"]:
                QTreeWidgetItem(self.status_tree, [part["path"], f["name"], f["state"]])
        for s in report["settings"]:
            QTreeWidgetItem(self.status_tree, ["settings", s["path"], s["state"]])
        for s in report["datasheets"]:
            QTreeWidgetItem(self.status_tree, ["datasheets", s["path"], s["state"]])
        for path in report["generated_edited"]:
            QTreeWidgetItem(self.status_tree, ["library", path, "generated - will be overwritten"])
        self.status_tree.resizeColumnToContents(0)

    # ----- account ---------------------------------------------------------------

    def refresh_account(self):
        def job(say):
            client = self.client()
            me = client.get("/users/me/", workspace=False)
            return me, client.get("/workspaces/", workspace=False)

        def done(result):
            me, workspaces = result
            self.who.setText(f"Signed in as {me.get('email')}")
            self.workspace.clear()
            for w in workspaces:
                self.workspace.addItem(f"{w.get('name')} ({w['id']})", w["id"])
            self.show_workspace()
        if auth.Credentials(self.server_url()).stored() or os.environ.get("DSMD_TOKEN"):
            self.run(job, done)

    def do_sign_in(self):
        server = self.server_url()
        _save_prefs(server=server)
        self.run(lambda say: auth.login(server, say=say), lambda _: self.refresh_account())

    def do_sign_out(self):
        auth.logout(self.server_url())
        self.who.setText("Not signed in")
        self.workspace.clear()
        self.update_buttons()

    # ----- working copy ---------------------------------------------------------------

    def do_browse(self):
        folder = QFileDialog.getExistingDirectory(self, "Working copy folder", self.folder.text() or str(Path.home()))
        if folder:
            self.folder.setText(folder)
            self.inspect_folder()

    def inspect_folder(self):
        """Read the chosen folder the way GitHub Desktop reads one: a working copy (or a folder
        inside one) opens at once and brings its server and workspace; an unfinished clone
        offers to continue; an empty or new folder offers a clone; anything else is refused."""
        folder = self.folder.text().strip()
        self.repo, self.action = None, None
        try:
            repo = Repo.find(folder) if folder else None
        except (RepoError, OSError, ValueError):
            repo = None
        if repo:
            self.folder.setText(str(repo.root))
            if repo.state.get("server") and repo.state["server"] != self.server_url():
                self.server.setText(repo.state["server"])
                self.refresh_account()
            name = repo.state.get("workspace_name") or repo.state.get("workspace_id")
            if repo.state.get("incomplete"):
                self.pending = repo
                self.action = "continue"
                self.open_button.setText("Continue clone")
                self.folder_state.setText(f"An unfinished clone of workspace {name}. Continue it to finish.")
            else:
                self.attach(repo)
                self.folder_state.setText(f"A working copy of workspace {name} ({len(repo.parts())} parts). "
                                          "Pull fetches the latest; Push sends your changes.")
        elif not folder:
            self.folder_state.setText("Choose a working copy to open, or an empty folder to clone a workspace into.")
        elif Path(folder).is_dir() and any(Path(folder).iterdir()):
            self.folder_state.setText("This folder has files but is not a dsmd working copy. "
                                      "Choose a working copy, or an empty folder to clone into.")
        else:
            self.action = "clone"
            self.open_button.setText("Clone here")
            self.folder_state.setText("Empty folder: clone the selected workspace into it." if Path(folder).is_dir()
                                      else "New folder: clone the selected workspace into it.")
        self.show_workspace()
        if self.worker and self.worker.isRunning():     # a sign-in check for the folder's server; it ends with update_buttons
            self.update_open_button()
        else:
            self.update_buttons()

    def show_workspace(self):
        """The workspace list follows the folder: a working copy picks its own."""
        repo = self.repo or (self.pending if self.action == "continue" else None)
        if repo:
            index = self.workspace.findData(repo.state["workspace_id"])
            if index >= 0:
                self.workspace.setCurrentIndex(index)

    def attach(self, repo):
        self.repo = repo
        _save_prefs(folder=str(repo.root))
        cfg = repo.config()
        for key, box in self.toggles.items():
            box.blockSignals(True)
            box.setChecked(cfg[key])
            box.blockSignals(False)
        self.show_cad()
        self.say(f"Opened working copy {repo.root} ({repo.state.get('workspace_name')})")

    def show_cad(self):
        """The CAD library choice; "Workspace setting" names what the workspace's tool builds."""
        cad, tool = self.repo.config()["cad"], self.repo.state.get("workspace_cad_tool")
        named = sync.CAD_TOOL_NAMES.get(tool, tool)
        if not tool:
            workspace = "Workspace setting"
        elif tool in library.CAD_FORMATS:
            workspace = f"Workspace setting ({named})"
        else:
            workspace = f"Workspace setting ({named}: not built yet, KiCad)"
        items = [(workspace, "workspace"), ("KiCad", "kicad"), ("Altium", "altium"), ("None", "none")]
        if not isinstance(cad, str):     # a list in dsmd.toml: shown, kept until another choice
            items.append((" + ".join(sync.CAD_TOOL_NAMES.get(c, c) for c in cad) + " (dsmd.toml)", cad))
        self.cad.clear()
        for text, value in items:
            self.cad.addItem(text, value)
        self.cad.setCurrentIndex(next((i for i, (_, value) in enumerate(items) if value == cad), 0))

    def do_open(self):
        if self.action == "continue":
            folder, workspace_id = str(self.pending.root), self.pending.state["workspace_id"]
        else:
            folder, workspace_id = self.folder.text().strip(), self.workspace.currentData()
        self.run(lambda say: sync.clone(self.client(), workspace_id, folder, say=say),
                 lambda result: (self.say(f"Cloned {result['parts']} parts"),
                                 result["library_error"] and self.say(f"warning {result['library_error']}"),
                                 self.inspect_folder()))

    def repo_client(self):
        return self.client(self.repo.state["workspace_id"]) if self.repo else None

    def do_pull(self):
        repo, client = self.repo, self.repo_client()

        def job(say):
            with repo.lock():
                return sync.pull(repo, client, say=say)

        def done(report):
            self.say(f"Pulled {report['changed_files']} files; {len(report['conflicts'])} conflicts")
            for c in report["conflicts"]:
                self.say(f"CONFLICT {c['path']} ({c['conflicts']} rows)")
            for w in report["warnings"]:
                self.say(f"warning {w}")
            self.show_cad()                 # the pull re-read the workspace's CAD tool
            self.update_buttons()
        self.run(job, done)

    def do_push(self):
        message, ok = QInputDialog.getText(self, "Push", "What changed and why?")
        if not ok or not message.strip():
            return
        repo, client = self.repo, self.repo_client()

        def job(say):
            with repo.lock():
                return sync.push(repo, client, message.strip(), say=say)

        def done(result):
            for r in result["applied"]:
                self.say(f"applied  {r['path']}")
            for r in result["stale"]:
                self.say(f"stale    {r['path']}: pull first, then push again")
            for r in result["rejected"]:
                for e in r["errors"]:
                    self.say(f"rejected {r['path']}/{e.get('file') or ''}:{e.get('line') or ''} {e['error']}")
            self.update_buttons()
        self.run(job, done)


def _detach():
    """Relaunch in the background with output in LOG, so the terminal gets its prompt back."""
    path, log = open_log(LOG)
    flags = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
             if sys.platform == "win32" else {"start_new_session": True})
    subprocess.Popen([sys.executable, "-m", "datasheets_md.gui", "--foreground"],
                     stdin=subprocess.DEVNULL, stdout=log, stderr=log, **flags)
    if path:
        log.close()
    print(f"{APP_NAME} started; log: {path or 'none, no writable folder'}")
    return 0


def _desktop_entry():
    """Wayland ignores window icons: the taskbar takes the icon from the .desktop file named
    after the app id. Rewritten when stale, since the venv paths move on reinstall."""
    path = Path(platformdirs.user_data_dir("applications")) / f"{APP_ID}.desktop"
    text = (f"[Desktop Entry]\nType=Application\nName={APP_NAME}\nComment=datasheets.md workspace sync\n"
            f"Exec={sys.executable} -m datasheets_md.gui.app --foreground\nIcon={_resource('icon.png')}\n"
            "Terminal=false\nCategories=Development;Electronics;\n")
    try:
        if not path.exists() or path.read_text() != text:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    except OSError:
        pass                                # cosmetic: never block the window over an icon


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--foreground" not in argv and not FROZEN:
        return _detach()
    # Qt's Wayland text-input warns on every refocus (a window drag); harmless. QT_LOGGING_RULES still wins.
    QLoggingCategory.setFilterRules("qt.qpa.wayland.textinput=false")
    if sys.platform == "win32":             # taskbar button under our icon, not python.exe's
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    elif sys.platform.startswith("linux") and not FROZEN:
        _desktop_entry()
    QGuiApplication.setDesktopFileName(APP_ID)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    if os.path.exists(_resource("icon.png")):
        app.setWindowIcon(QIcon(_resource("icon.png")))   # every window + the macOS dock
    window = Window()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
