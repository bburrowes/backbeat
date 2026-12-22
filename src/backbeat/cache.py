"""Average star power multipliers worked out before, kept between runs. No Qt here.

They are slow to work out, so each song's are saved in an SQLite file with a
stamp of what they depend on (see ``jobs.multiplier_stamp``). A song whose
stamp still matches is not worked out again.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
from pathlib import Path
from types import TracebackType

from backbeat.jobs import Multipliers


def chart_key(chart: Path) -> str:
    """The same text for the same chart, however its path was written."""
    return os.path.normcase(os.path.abspath(chart))


class MultiplierCache:
    """Saved multipliers, by chart. Use it from the thread that made it.

    A file that cannot be read as a cache is replaced: it only ever holds
    results that can be worked out again.

    Example:
        >>> with MultiplierCache(Path("cache.sqlite3")) as cache:  # doctest: +SKIP
        ...     cache.put(Path("Song/notes.chart"), "stamp", {("Guitar", "Expert"): 3.5})
        ...     cache.get(Path("Song/notes.chart"), "stamp")
        {('Guitar', 'Expert'): 3.5}
    """

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._db = self._open(path)
        except sqlite3.DatabaseError:
            with contextlib.suppress(OSError):
                path.unlink()
            self._db = self._open(path)
        self._saved: dict[str, tuple[str, str]] | None = None

    @staticmethod
    def _open(path: Path) -> sqlite3.Connection:
        db = sqlite3.connect(path, timeout=10)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute(
                "CREATE TABLE IF NOT EXISTS multipliers "
                "(chart TEXT PRIMARY KEY, stamp TEXT NOT NULL, data TEXT NOT NULL)"
            )
            db.commit()
        except sqlite3.DatabaseError:
            db.close()
            raise
        return db

    def get(self, chart: Path, stamp: str) -> Multipliers | None:
        """The saved multipliers, if they were saved with this stamp."""
        if self._saved is None:  # One query for every song, instead of one each.
            rows = self._db.execute("SELECT chart, stamp, data FROM multipliers")
            self._saved = {key: (saved, data) for key, saved, data in rows}
        found = self._saved.get(chart_key(chart))
        if found is None or found[0] != stamp:
            return None
        try:
            return {
                (str(i), str(d)): None if v is None else float(v)
                for i, d, v in json.loads(found[1])
            }
        except (ValueError, TypeError):  # Damaged: worked out again.
            return None

    def put(self, chart: Path, stamp: str, values: Multipliers) -> None:
        """Save a song's multipliers with the stamp they were worked out for."""
        data = json.dumps([[i, d, v] for (i, d), v in sorted(values.items())])
        key = chart_key(chart)
        self._db.execute(
            "INSERT OR REPLACE INTO multipliers (chart, stamp, data) VALUES (?, ?, ?)",
            (key, stamp, data),
        )
        self._db.commit()
        if self._saved is not None:
            self._saved[key] = (stamp, data)

    def close(self) -> None:
        """Let go of the file."""
        self._db.close()

    def __enter__(self) -> MultiplierCache:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()
