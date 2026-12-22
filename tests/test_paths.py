"""Where settings and files go: portable beside the program, or the usual places."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings

from backbeat import paths


def test_from_source_it_is_not_portable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BACKBEAT_PORTABLE", raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert paths.program_folder() is None and paths.portable_folder() is None
    assert paths.settings().format() == QSettings.Format.NativeFormat


def test_a_built_program_is_portable_with_portable_txt_beside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BACKBEAT_PORTABLE", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Backbeat.exe"))
    assert paths.program_folder() == tmp_path
    assert paths.portable_folder() is None  # No portable.txt yet.

    (tmp_path / paths.PORTABLE_MARKER).write_text("")
    assert paths.data_folder() == tmp_path / "data"
    settings = paths.settings()
    assert settings.format() == QSettings.Format.IniFormat
    assert Path(settings.fileName()) == tmp_path / "data" / "settings.ini"
    settings.setValue("view/dark", True)
    settings.sync()
    assert (tmp_path / "data" / "settings.ini").is_file()


def test_portable_can_be_tried_from_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BACKBEAT_PORTABLE", str(tmp_path))
    assert paths.data_folder() == tmp_path / "data"
