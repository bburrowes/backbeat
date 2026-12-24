from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest
from chartography.edit import FileEdit, backup_path
from conftest import Answers, wait_idle

from backbeat import backups
from backbeat.backups import Entry, long_path
from backbeat.window import MainWindow

DEEP = Path("x" * 90, "y" * 90)


@pytest.mark.parametrize("long_song", [False, True])
def test_a_backup_over_260_characters_can_be_reverted(tmp_path: Path, long_song: bool) -> None:
    song = tmp_path / ("s" * 90) / (str(DEEP) if long_song else "t" * 20)
    long_path(song).mkdir(parents=True)
    changed, made, removed = (song / name for name in ("song.ini", "new.txt", "old.txt"))
    folder = tmp_path / "backups" / "2026-01-01 00-00-00"
    before = {changed: b"old", removed: b"gone"}
    for path, data in before.items():
        long_path(path).write_bytes(b"new" if path == changed else data)
        copy = long_path(backup_path(folder, path))
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(data)
    long_path(removed).unlink()
    long_path(made).write_bytes(b"made")
    assert len(str(backup_path(folder, changed))) > 260
    assert (len(str(changed)) > 260) == long_song
    backups.record(
        folder,
        "Save",
        [
            Entry(changed, "changed", backups.digest(b"new")),
            Entry(made, "created", backups.digest(b"made")),
            Entry(removed, "removed", None),
        ],
    )

    steps = backups.plan_revert(backups.runs(folder.parent)[0])
    assert all(step.edit is not None for step in steps), [step.note for step in steps]
    again = tmp_path / "backups" / "2026-01-02 00-00-00"
    assert [error for _, error in backups.revert(steps, again, "Revert")] == [None] * 3
    assert long_path(changed).read_bytes() == b"old"
    assert long_path(removed).read_bytes() == b"gone"
    assert not long_path(made).exists()

    # The revert is a save too, so it can be reverted.
    steps = backups.plan_revert(backups.runs(folder.parent)[0])
    assert all(step.edit is not None for step in steps), [step.note for step in steps]
    done = backups.revert(steps, tmp_path / "backups" / "third", "Revert")
    assert [error for _, error in done] == [None] * 3
    assert long_path(changed).read_bytes() == b"new"
    assert long_path(made).read_bytes() == b"made"


def make_backups(root: Path) -> None:
    song = root.parent / "Song" / "song.ini"
    song.parent.mkdir()
    song.write_bytes(b"old")
    folder = root / "2026-01-01 00-00-00"
    edit = FileEdit(song, b"old", b"new")
    edit.save(backup=folder)
    backups.record(folder, "Save", [Entry.of(edit)])
    # One that was cut short, so has no record, with a long path and a read-only file.
    deep = long_path(root / "2026-01-02 00-00-00 (2)" / DEEP / ("z" * 90))
    deep.mkdir(parents=True)
    (deep / "song.ogg").write_bytes(bytes(3 << 20))
    os.chmod(deep / "song.ogg", stat.S_IREAD)
    # Not Backbeat's.
    (root / "Photos").mkdir()
    (root / "Photos" / "cat.jpg").write_bytes(b"cat")
    (root / "notes.txt").write_bytes(b"notes")


def test_cleaning_up_backups_asks_first(
    qtbot: Any, window: MainWindow, tmp_path: Path, answers: Answers
) -> None:
    root = window.backup_folder
    window.clean_up_backups()
    assert "no backups" in answers.told[-1][1] and not answers.asked

    make_backups(root)
    answers.confirm = False
    window.clean_up_backups()
    wait_idle(qtbot, window)
    asked = answers.asked[-1]
    assert (asked["confirm"], asked["default"]) == ("Delete backups", "Cancel")
    assert "color: #" in asked["text"]
    assert "delete the files from the disk" in asked["text"]
    assert "not be able to restore" in asked["text"]
    assert "3.0 MB, in 2 backups" in asked["text"]
    assert len(backups.stored(root)) == 2  # Cancelled, so all still there.

    answers.confirm = True
    window.clean_up_backups()
    wait_idle(qtbot, window)
    assert sorted(path.name for path in root.iterdir()) == ["Photos", "notes.txt"]
    assert (root / "Photos" / "cat.jpg").read_bytes() == b"cat"
    assert (tmp_path / "Song" / "song.ini").read_bytes() == b"new"
    assert len(answers.told) == 1  # No errors.


@pytest.mark.skipif(os.name != "nt", reason="only Windows keeps open files")
def test_a_backup_that_cannot_be_deleted_is_reported(
    qtbot: Any, window: MainWindow, answers: Answers
) -> None:
    root = window.backup_folder
    make_backups(root)
    with open(root / "2026-01-01 00-00-00" / backups.MANIFEST):
        window.clean_up_backups()
        wait_idle(qtbot, window)
    assert "Not fully deleted (1)" in answers.told[-1][1]
    assert [path.name for path in backups.stored(root)] == ["2026-01-01 00-00-00"]
