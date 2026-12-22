"""Issues the person chose to ignore, song by song, kept between runs. No Qt here.

An issue is known by its code, its source (a file, a track or an instrument) and
its tick, if it has one. Its message is left out, as it can hold values that
change, such as a length. A song is known by its folder.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from pathlib import Path

IssueKey = tuple[str, str, int | None]
"""An issue: its code, its source, and its tick or ``None``."""


def folder_key(folder: Path) -> str:
    """The same text for the same folder, however its path was written."""
    return os.path.normcase(os.path.abspath(folder))


class IgnoreList:
    """Ignored issues by song folder, saved in a JSON file.

    A file that cannot be read starts an empty list, rather than stopping
    Backbeat: ignoring issues again is all that is lost.

    Example:
        >>> ignored = IgnoreList(Path("ignored.json"))  # doctest: +SKIP
        >>> ignored.set(Path("Songs/A"), [("no-album-art", "", None)], True)  # doctest: +SKIP
        >>> ignored.of(Path("Songs/A"))  # doctest: +SKIP
        frozenset({('no-album-art', '', None)})
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._by_folder: dict[str, set[IssueKey]] = {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            for folder, keys in data.items():
                self._by_folder[folder] = {
                    (str(code), str(source), None if tick is None else int(tick))
                    for code, source, tick in keys
                }
        except (OSError, ValueError, TypeError, AttributeError):
            self._by_folder = {}

    def of(self, folder: Path) -> frozenset[IssueKey]:
        """The issues ignored in a song."""
        return frozenset(self._by_folder.get(folder_key(folder), ()))

    def set(self, folder: Path, keys: Iterable[IssueKey], ignored: bool) -> None:
        """Ignore issues in a song, or stop ignoring them, and save."""
        found = self._by_folder.setdefault(folder_key(folder), set())
        if ignored:
            found.update(keys)
        else:
            found.difference_update(keys)
        if not found:
            del self._by_folder[folder_key(folder)]
        self.save()

    def save(self) -> None:
        """Write the list, replacing the file in one step."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {folder: sorted(keys, key=str) for folder, keys in sorted(self._by_folder.items())}
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(temporary, self.path)
