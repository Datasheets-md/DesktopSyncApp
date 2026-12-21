"""datasheets-md: the `dsmd` CLI and the dBsync GUI on one sync engine."""
from pathlib import Path

__version__ = "3.0.1rc1"
APP_NAME = "datasheets.md Desktop"


def user_dir():
    """Sign-ins, GUI preferences, the log and the update check, on every platform.
    The home folder: a user can always write there, unlike some AppData\\Local setups."""
    return Path.home() / ".datasheets-md"
