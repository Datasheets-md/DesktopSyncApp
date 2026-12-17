"""datasheets-md: the `dsmd` CLI and the desktop app on one sync engine."""
from pathlib import Path

__version__ = "2.9.4"
APP_NAME = "Datasheets.md"


def user_dir():
    """Sign-ins, GUI preferences, the log and the update check, on every platform.
    The home folder: a user can always write there, unlike some AppData\\Local setups."""
    return Path.home() / ".datasheets-md"
