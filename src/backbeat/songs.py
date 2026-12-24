"""What Backbeat knows about each song, and the edits waiting to be saved. No Qt here."""

from __future__ import annotations

import math
import os
import re
from collections.abc import Sequence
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


_REFERENCE: Final = re.compile(r"=\s*([A-Za-z_][A-Za-z0-9_]*)\s*")


def referenced_key(typed: str | None) -> str | None:
    """The field a typed value copies, such as ``album_track`` for ``=album_track``.

    ``==`` starts a value that really begins with ``=``, so it is not a reference,
    and neither is anything after ``=`` that is not a field name.

    >>> referenced_key("=album_track"), referenced_key("= Album_Track ")
    ('album_track', 'album_track')
    >>> referenced_key("==album_track"), referenced_key("=1+2"), referenced_key("5")
    (None, None, None)
    """
    match = _REFERENCE.fullmatch(typed or "")
    return match[1].lower() if match else None


def typed_value(typed: str | None) -> str | None:
    """A typed value that is not a reference, with ``==`` turned back into ``=``.

    >>> typed_value("==5"), typed_value("Rock")
    ('=5', 'Rock')
    """
    if typed is not None and typed.startswith("=="):
        return typed[1:]
    return typed


@dataclass(frozen=True, slots=True)
class Filled:
    """What a typed value means for each song.

    Attributes:
        values: Each song that takes a value, and the value.
        source: The field copied, for ``=key``, or ``None`` for a plain value.
        missing: Songs left alone because they do not have that field.
    """

    values: tuple[tuple[SongRecord, str | None], ...]
    source: str | None = None
    missing: tuple[SongRecord, ...] = ()


def fill(records: Sequence[SongRecord], typed: str | None) -> Filled:
    """Work out each song's value for what was typed into a field.

    A plain value is the same for every song. ``=key`` copies each song's own
    value of another field, including unsaved edits, so copies can be chained.
    Songs without that field are left alone.

    >>> a = SongRecord(Path("A/notes.chart"), {"album_track": "3"})
    >>> b = SongRecord(Path("B/notes.chart"), {})
    >>> found = fill([a, b], "=album_track")
    >>> [value for _, value in found.values], len(found.missing)
    (['3'], 1)
    >>> [value for _, value in fill([a, b], "==3").values]
    ['=3', '=3']
    """
    source = referenced_key(typed)
    if source is None:
        value = typed_value(typed)
        return Filled(tuple((record, value) for record in records))
    copied = [(record, record.value(source)) for record in records]
    return Filled(
        tuple((record, value) for record, value in copied if value is not None),
        source,
        tuple(record for record, value in copied if value is None),
    )


BAND_KEY: Final = "diff_band"


def band_difficulty(record: SongRecord) -> str | None:
    """The average of a song's other ``diff_*`` ratings, rounded, for ``diff_band``.

    Ratings of -1 mean none, so they are left out, as are ones that are not
    numbers. Unsaved edits count. Halves round up.

    Returns:
        The rating, or ``None`` if the song has no other ratings.

    >>> song = SongRecord(Path("A/notes.chart"), {"diff_guitar": "4", "diff_bass": "5"})
    >>> song.stage("diff_drums", "-1")
    >>> band_difficulty(song)
    '5'
    >>> band_difficulty(SongRecord(Path("B/notes.chart"), {"diff_band": "3"})) is None
    True
    """
    ratings = []
    for key in record.keys():
        if not key.startswith("diff_") or key == BAND_KEY:
            continue
        try:
            rating = float((record.value(key) or "").strip())
        except ValueError:
            continue
        if rating >= 0:
            ratings.append(rating)
    if not ratings:
        return None
    return str(math.floor(sum(ratings) / len(ratings) + 0.5))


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


@dataclass(frozen=True, slots=True)
class SongStats:
    """What was found by loading the whole chart."""

    instruments: tuple[str, ...] = ()
    tracks: tuple[TrackSummary, ...] = ()
    # Lead vocals and harmonies, which have no difficulties: see jobs.summarise.
    vocals: tuple[TrackSummary, ...] = ()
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
        errors: Errors found by chartography's checks, once checked.
        warnings: Warnings found by them.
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
    # Each mistake chartography's checks found, as its severity, code, source and tick,
    # or None until the song is checked. Severities are as reported: Settings can
    # change them.
    found: tuple[tuple[str, str, str, int | None], ...] | None = None
    # Errors and warnings, with Settings applied and multipliers out of range counted
    # too. None while nothing is known: see rules.Rules.count.
    errors: int | None = None
    warnings: int | None = None
    audio_seconds: float | None = None  # How long the audio lasts, once checked.
    # Each audio file's name and codec, once checked, or None until then.
    audio_formats: tuple[tuple[str, str], ...] | None = None
    # Average star power multiplier by instrument and difficulty, worked out in the
    # background, or read from the cache.
    multipliers: dict[tuple[str, str], float | None] = field(default_factory=dict)
    multipliers_done: bool = False  # Whether every track's multiplier is known.
    drawing: set[tuple[str, str]] = field(default_factory=set)  # Paths being drawn.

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
