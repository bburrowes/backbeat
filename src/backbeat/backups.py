"""What each save changed, so it can be reverted. No Qt here.

Every save copies the original files into a backup folder of its own, as
chartography's ``FileEdit.save`` does. Beside the copies, ``changes.json``
records what was done to each file, and how it looked afterwards. Reverting
puts the originals back, but only where a file is still as that save left it,
so later changes are never lost. A revert is a save too, so it can be reverted.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final, Literal

from chartography.edit import FileEdit, backup_path

MANIFEST: Final = "changes.json"

Action = Literal["changed", "created", "removed"]


def digest(data: bytes | None) -> str | None:
    """A short fingerprint of a file's contents, or ``None`` for no file."""
    return None if data is None else hashlib.md5(data).hexdigest()


@dataclass(frozen=True, slots=True)
class Entry:
    """One file that a save changed.

    Attributes:
        path: The file.
        action: Whether it was changed, created or removed.
        after: Fingerprint of what the save left, or ``None`` if it was removed.
    """

    path: Path
    action: Action
    after: str | None

    @staticmethod
    def of(edit: FileEdit) -> Entry:
        """The entry for a saved edit."""
        action: Action = "created" if edit.creates else "removed" if edit.removes else "changed"
        return Entry(edit.path, action, digest(edit.after))


@dataclass(frozen=True, slots=True)
class Run:
    """One save, with the folder its originals are in.

    Attributes:
        folder: The backup folder.
        title: What was done, such as "Save song.ini changes".
        time: When.
        entries: The files.
    """

    folder: Path
    title: str
    time: datetime
    entries: tuple[Entry, ...]


def record(folder: Path, title: str, entries: Iterable[Entry]) -> None:
    """Note what a save did, in its backup folder. Adds to what is there."""
    entries = list(entries)
    if not entries:
        return
    folder.mkdir(parents=True, exist_ok=True)
    manifest = folder / MANIFEST
    data: dict[str, Any] = {
        "title": title,
        "time": datetime.now().isoformat(),
        "files": [],
    }
    if manifest.exists():
        data = json.loads(manifest.read_text("utf-8"))
    data["files"] += [{"path": str(e.path), "action": e.action, "after": e.after} for e in entries]
    manifest.write_text(json.dumps(data, indent=1), "utf-8")


def runs(root: Path) -> list[Run]:
    """Every save that can be reverted, newest first."""
    found = []
    for manifest in root.glob(f"*/{MANIFEST}") if root.is_dir() else []:
        try:
            data = json.loads(manifest.read_text("utf-8"))
            entries = tuple(
                Entry(Path(item["path"]), item["action"], item["after"]) for item in data["files"]
            )
            found.append(
                Run(manifest.parent, data["title"], datetime.fromisoformat(data["time"]), entries)
            )
        except (OSError, ValueError, KeyError, TypeError):
            continue  # Not one of ours, or damaged: it cannot be reverted.
    return sorted(found, key=lambda run: run.time, reverse=True)


@dataclass(frozen=True, slots=True)
class Step:
    """What reverting does to one file.

    Attributes:
        entry: The file, as the save recorded it.
        edit: The change that puts it back, or ``None`` if it cannot be.
        note: What happens, or why not.
    """

    entry: Entry
    edit: FileEdit | None
    note: str


def _exactly(path: Path) -> bytes | None:
    """A file's contents, if a file has exactly this name.

    Where case is ignored, ``Song.ogg`` would otherwise read ``song.ogg``, which a
    fix may have renamed it to.
    """
    try:
        if path.name not in os.listdir(path.parent):
            return None
        return path.read_bytes() if path.is_file() else None
    except OSError:
        return None


def plan_revert(run: Run) -> list[Step]:
    """Work out how to put each file of a save back as it was.

    Files the save made are removed before files it removed are put back, so a
    file renamed only in case, such as ``Song.ogg`` to ``song.ogg``, comes back.
    """
    steps = []
    for entry in run.entries:
        current = _exactly(entry.path)
        original_copy = backup_path(run.folder, entry.path)
        original = original_copy.read_bytes() if original_copy.is_file() else None
        if digest(current) != entry.after:
            why = "it has changed since" if current is not None else "it has been removed since"
            steps.append(Step(entry, None, f"Left alone, as {why}"))
        elif entry.action == "created":
            assert current is not None
            steps.append(Step(entry, FileEdit(entry.path, current, None), "Remove it"))
        elif original is None:
            steps.append(Step(entry, None, "Left alone, as its backup is missing"))
        elif entry.action == "removed":
            steps.append(Step(entry, FileEdit(entry.path, None, original), "Put it back"))
        else:
            assert current is not None
            steps.append(
                Step(entry, FileEdit(entry.path, current, original), "Restore the original")
            )
    # Removals first: stable, so the order is otherwise kept.
    return sorted(steps, key=lambda step: not (step.edit is not None and step.edit.removes))


def revert(steps: Sequence[Step], backup: Path, title: str) -> list[tuple[Step, str | None]]:
    """Carry out a revert, backing up the files it changes. Gives each step's error, if any."""
    done: list[tuple[Step, str | None]] = []
    saved = []
    for step in steps:
        if step.edit is None:
            continue
        try:
            step.edit.save(backup=backup)
            saved.append(Entry.of(step.edit))
            done.append((step, None))
        except Exception as error:  # Shown, and the other files are still reverted.
            done.append((step, str(error)))
    record(backup, title, saved)
    return done
