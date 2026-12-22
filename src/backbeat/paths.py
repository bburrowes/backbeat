"""Where Backbeat keeps its settings and files: installed as usual, or portable.

Portable mode keeps everything in a ``data`` folder beside ``Backbeat.exe``, so the
whole program can be moved, or run from a USB stick, and leaves nothing behind.
It is on when a file named ``portable.txt`` is beside the program. Outside a
built program, ``BACKBEAT_PORTABLE`` can name a folder to use the same way.

Otherwise settings go in the registry on Windows (or Qt's usual place elsewhere),
and files in ``%LOCALAPPDATA%\\Backbeat``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Final

from PySide6.QtCore import QSettings

PORTABLE_MARKER: Final = "portable.txt"
"""A file of this name beside the program turns portable mode on."""


def program_folder() -> Path | None:
    """The folder of the built program, or ``None`` when running from source."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return None


def portable_folder() -> Path | None:
    """Where everything is kept in portable mode, or ``None`` if it is off."""
    named = os.environ.get("BACKBEAT_PORTABLE")
    if named:
        return Path(named) / "data"
    program = program_folder()
    if program is not None and (program / PORTABLE_MARKER).is_file():
        return program / "data"
    return None


def data_folder() -> Path:
    """Where Backbeat keeps its own files: backups, caches and ignored issues."""
    portable = portable_folder()
    if portable is not None:
        return portable
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"], "Backbeat")
    return Path.home() / ".local" / "share" / "backbeat"


def settings() -> QSettings:
    """Backbeat's settings: a ``settings.ini`` in portable mode, else the usual place."""
    portable = portable_folder()
    if portable is not None:
        portable.mkdir(parents=True, exist_ok=True)
        return QSettings(str(portable / "settings.ini"), QSettings.Format.IniFormat)
    return QSettings("Backbeat", "Backbeat")
