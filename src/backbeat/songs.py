"""What Backbeat knows about each song, and the edits waiting to be saved. No Qt here."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from chartography.io import read_ini
from chartography.io.text import decode_text
from chartography.library import SongEntry
from chartography.model import Metadata

from backbeat.fields import strip_tags

ALBUM_NAMES: Final = ("album.jpg", "album.jpeg", "album.png")
BACKGROUND: Final = re.compile(r"background\d*\.(png|jpe?g|bmp|gif|webp)", re.IGNORECASE)
_SONG_SECTION: Final = re.compile(r"^\s*\[\s*song\s*\]\s*$", re.IGNORECASE | re.MULTILINE)


@dataclass(frozen=True, slots=True)
class TrackSummary:
    """Note statistics for one instrument and difficulty."""

    instrument: str
    difficulty: str
    notes: int
    peak_nps: float
    average_nps: float
    star_power: int
    solos: int
    star_power_multiplier: float | None = None  # Average, on the best path.


@dataclass(frozen=True, slots=True)
class SongStats:
    """What was found by loading the whole chart."""

    instruments: tuple[str, ...] = ()
    tracks: tuple[TrackSummary, ...] = ()
    notes: int | None = None  # Most notes on any Expert track.
    peak_nps: float | None = None
    sections: int = 0
    has_lyrics: bool = False
    chart_seconds: float | None = None
    problems: tuple[str, ...] = ()


@dataclass(eq=False, slots=True)
class SongRecord:
    """One song folder.

    Attributes:
        chart: The chart file that games would load.
        disk: Values in ``song.ini`` as saved, with lowercase keys. For a song
            without one, the values a new one would start with.
        has_ini: Whether there is a ``song.ini``.
        ini_problem: Why the ``song.ini`` cannot be edited, if it cannot.
        staged: Edits not saved yet: a new value, or ``None`` to remove the key.
        scan_error: Why the chart could not be read, if it could not.
        save_error: Why the last save failed for this song.
        images: Album art and background file names.
        stats: Filled in by analysis.
        analysis_error: Why analysis failed.
    """

    chart: Path
    disk: dict[str, str] = field(default_factory=dict)
    has_ini: bool = False
    ini_problem: str | None = None
    staged: dict[str, str | None] = field(default_factory=dict)
    scan_error: str | None = None
    save_error: str | None = None
    images: tuple[str, ...] = ()
    stats: SongStats | None = None
    analysis_error: str | None = None

    @property
    def folder(self) -> Path:
        """The song folder."""
        return self.chart.parent

    @property
    def format(self) -> str:
        """``chart`` or ``mid``."""
        return self.chart.suffix.lower().lstrip(".")

    @property
    def editable(self) -> bool:
        """Whether ``song.ini`` can be edited at all."""
        return self.ini_problem is None

    @property
    def dirty(self) -> bool:
        """Whether there are edits waiting to be saved."""
        return bool(self.staged)

    def value(self, key: str) -> str | None:
        """The value as it will be after saving, or ``None`` if it will be missing."""
        if key in self.staged:
            return self.staged[key]
        return self.disk.get(key)

    def is_staged(self, key: str) -> bool:
        """Whether this key has an edit waiting."""
        return key in self.staged

    def keys(self) -> list[str]:
        """Every key that will be in ``song.ini`` after saving."""
        keys = dict.fromkeys(self.disk)
        keys.update(dict.fromkeys(self.staged))
        return [key for key in keys if self.value(key) is not None]

    def stage(self, key: str, value: str | None) -> None:
        """Set or remove a value. Going back to what is saved drops the edit."""
        key = key.lower()
        if value is not None:
            value = value.strip()
        if value == self.disk.get(key):
            self.staged.pop(key, None)
        else:
            self.staged[key] = value

    def restore(self, key: str, staged: tuple[bool, str | None]) -> None:
        """Put back an edit exactly as ``staged_state`` gave it."""
        present, value = staged
        if present:
            self.staged[key] = value
        else:
            self.staged.pop(key, None)

    def staged_state(self, key: str) -> tuple[bool, str | None]:
        """Whether this key has an edit, and what it is, for undoing."""
        return key in self.staged, self.staged.get(key)

    # --- Values shown in the list

    @property
    def name(self) -> str:
        """Song title, without markup."""
        return strip_tags(self.value("name") or "")

    @property
    def artist(self) -> str:
        """Artist, without markup."""
        return strip_tags(self.value("artist") or "")

    @property
    def charter(self) -> str:
        """Charter, without colour tags. Falls back to the old ``frets`` key."""
        return strip_tags(self.value("charter") or self.value("frets") or "")

    @property
    def album_art(self) -> Path | None:
        """The album art file a game would show."""
        names = [name for name in self.images if name.lower() in ALBUM_NAMES]
        return self.folder / names[-1] if names else None

    @property
    def backgrounds(self) -> list[Path]:
        """Background images."""
        return [self.folder / name for name in self.images if BACKGROUND.fullmatch(name)]

    def title(self) -> str:
        """``Artist - Name``, or the folder name if both are blank."""
        if self.artist and self.name:
            return f"{self.artist} - {self.name}"
        return self.name or self.artist or self.folder.name

    # --- Reading from disk

    def reload(self) -> None:
        """Read ``song.ini`` and the folder again, dropping saved edits."""
        fresh = read_record(self.chart, None)
        self.disk, self.has_ini, self.ini_problem = fresh.disk, fresh.has_ini, fresh.ini_problem
        self.images = fresh.images
        self.staged = {
            key: value for key, value in self.staged.items() if value != self.disk.get(key)
        }

    def entry(self) -> SongEntry:
        """A chartography entry for this song, for its library functions."""
        return SongEntry(self.chart)


def read_record(chart: Path, metadata: Metadata | None, error: str | None = None) -> SongRecord:
    """Read what Backbeat shows about a song folder.

    Args:
        chart: Chart file.
        metadata: What ``library.scan`` read, used when there is no ``song.ini``.
        error: Why the chart could not be read.
    """
    folder = chart.parent
    try:
        names = sorted(entry.name for entry in os.scandir(folder) if entry.is_file())
    except OSError:
        names = []
    images = tuple(n for n in names if n.lower() in ALBUM_NAMES or BACKGROUND.fullmatch(n))
    ini = next((folder / n for n in names if n.lower() == "song.ini"), None)
    record = SongRecord(chart, images=images, scan_error=error)
    if ini is None:
        record.disk = _new_ini_values(metadata) if metadata else {}
        return record
    record.has_ini = True
    try:
        data = ini.read_bytes()
    except OSError as problem:
        record.ini_problem = f"song.ini could not be read: {problem}"
        return record
    record.disk = dict(read_ini(data).raw)
    if not _SONG_SECTION.search(decode_text(data)):
        record.ini_problem = "song.ini has no [song] section, so it cannot be edited"
    return record


def _new_ini_values(metadata: Metadata) -> dict[str, str]:
    """The values chartography puts in a new ``song.ini``, so the list shows them."""
    values: dict[str, object] = {
        "name": metadata.name,
        "artist": metadata.artist,
        "album": metadata.album,
        "genre": metadata.genre,
        "year": metadata.year,
        "charter": metadata.charter,
        "song_length": metadata.length_ms,
        "preview_start_time": metadata.preview_start_ms,
        "delay": metadata.delay_ms or None,
    }
    return {key: str(value).strip() for key, value in values.items() if value not in (None, "")}
