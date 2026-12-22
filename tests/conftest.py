from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QDialog, QMessageBox

from backbeat import dialogs
from backbeat.window import MainWindow

CHART = b"""[Song]
{
  Name = "%(name)s"
  Artist = "%(artist)s"
  Resolution = 192
}
[SyncTrack]
{
  0 = TS 4
  0 = B 120000
}
[Events]
{
  768 = E "section Verse"
}
[ExpertSingle]
{
  0 = N 0 0
  192 = N 1 96
  384 = N 2 0
  576 = N 3 0
}
"""

# A MIDI file with a tempo track and nothing else.
MIDI = (
    b"MThd\x00\x00\x00\x06\x00\x01\x00\x01\x01\xe0"
    b"MTrk\x00\x00\x00\x0b\x00\xff\x51\x03\x07\xa1\x20\x00\xff\x2f\x00"
)


CHARLIE = "[song]\nname = Charlie\nartist = Bj\u00f6rk\nyear =\ndiff_guitar = 2\n".encode("cp1252")


def chart(name: str = "", artist: str = "") -> bytes:
    return CHART % {b"name": name.encode(), b"artist": artist.encode()}


def picture(path: Path, size: tuple[int, int], kind: str = "PNG") -> None:
    Image.new("RGB", size, (200, 30, 30)).save(path, kind)


@pytest.fixture
def pack(tmp_path: Path) -> Path:
    """Six songs of different kinds, in folders named so scan order is known."""
    root = tmp_path / "pack"
    songs: dict[str, dict[str, bytes]] = {
        "A song": {
            "notes.chart": chart(),
            "song.ini": (
                b"[song]\r\nname = Bravo\r\nartist = Zed\r\nyear = 2001\r\ndiff_guitar = 4\r\n"
            ),
        },
        "B song": {
            "notes.chart": chart(),
            "song.ini": b"[Song]\nname = Alpha\nartist = Yan\nyear = 1999\ndiff_guitar = 10\n",
        },
        "C song": {
            "notes.chart": chart(),
            "song.ini": CHARLIE,
        },
        "D no ini": {"notes.chart": chart("Delta", "Wu")},
        "E midi": {"notes.mid": MIDI, "song.ini": b"[song]\nname = Echo\ndiff_guitar = -1\n"},
        "F broken ini": {"notes.chart": chart(), "song.ini": b"name = Foxtrot\n"},
    }
    for folder, files in songs.items():
        (root / folder).mkdir(parents=True)
        for name, data in files.items():
            (root / folder / name).write_bytes(data)
    picture(root / "A song" / "album.png", (100, 100))
    return root


def snapshot(root: Path) -> dict[str, str]:
    """Every file below a folder and a hash of its contents."""
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@dataclass
class Answers:
    """What the fake person answers, and what they were asked."""

    dialogs: bool = True
    confirm: bool = True
    asked: list[dict[str, Any]] = field(default_factory=list)
    told: list[tuple[str, str]] = field(default_factory=list)
    shown: list[QDialog] = field(default_factory=list)
    before_dialog: Any = None


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> Answers:
    found = Answers()

    def run(box: QMessageBox) -> object:
        go = next(
            b for b in box.buttons() if box.buttonRole(b) == QMessageBox.ButtonRole.DestructiveRole
        )
        found.asked.append(
            {
                "title": box.windowTitle(),
                "text": box.informativeText(),
                "default": box.defaultButton().text() if box.defaultButton() else None,
                "confirm": go.text(),
            }
        )
        if found.confirm:
            return go
        return box.escapeButton()

    monkeypatch.setattr(dialogs, "_run", run)
    return found


@pytest.fixture
def window(qtbot: Any, tmp_path: Path, answers: Answers) -> Iterator[MainWindow]:
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    settings.setValue("backup/folder", str(tmp_path / "backups"))
    settings.setValue("cache/multipliers", str(tmp_path / "multipliers.sqlite3"))
    settings.setValue("ignores/file", str(tmp_path / "ignored.json"))
    win = MainWindow(settings)
    win.auto_analyse = False

    def run_dialog(dialog: QDialog) -> bool:
        answers.shown.append(dialog)
        if answers.before_dialog is not None:
            answers.before_dialog(dialog)
        return answers.dialogs

    win.run_dialog = run_dialog  # type: ignore[method-assign]
    win.inform = lambda title, text, warning=False: answers.told.append((title, text))  # type: ignore[method-assign]
    qtbot.addWidget(win)
    win.show()
    qtbot.waitExposed(win)
    yield win
    win.stop_all()
    win.undo_stack.clear()
    for record in win.model.records:
        record.staged.clear()  # So closing does not ask.


def open_pack(qtbot: Any, window: MainWindow, root: Path) -> None:
    assert window.open_folder(root)
    qtbot.waitUntil(lambda: not window.busy, timeout=20000)


def wait_idle(qtbot: Any, window: MainWindow) -> None:
    qtbot.waitUntil(lambda: not window.busy, timeout=60000)
