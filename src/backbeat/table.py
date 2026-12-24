"""The song list: its columns, sorting, searching and thumbnails."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QRectF,
    QRunnable,
    QSortFilterProxyModel,
    Qt,
    QThreadPool,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QImage,
    QImageReader,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

from backbeat.completion import FieldCompleter, field_keys
from backbeat.fields import can_write, has_tags, label, rich_html, strip_tags
from backbeat.songs import SongRecord, TrackSummary

SORT_ROLE: Final = Qt.ItemDataRole.UserRole + 1
RECORD_ROLE: Final = Qt.ItemDataRole.UserRole + 2
RICH_ROLE: Final = Qt.ItemDataRole.UserRole + 3  # The text as HTML, if it has tags.
ICON_ROLE: Final = Qt.ItemDataRole.UserRole + 4  # A difficulty icon: its folder and name.
ICON_HEIGHT: Final = 30  # Pixels, for difficulty icons in the list.
ICON_ASPECT: Final = 166 / 301  # Height over width of the icons.
CHARTED_ROLE: Final = Qt.ItemDataRole.UserRole + 5  # Which difficulties have notes.
DIFFICULTY_COLOURS: Final = (
    QColor(60, 180, 75),  # Easy: green.
    QColor(230, 190, 30),  # Medium: yellow.
    QColor(225, 60, 60),  # Hard: red.
    QColor(150, 90, 220),  # Expert: purple.
)

THUMB: Final = 40
STAGED_COLOUR: Final = QColor(255, 176, 32, 70)
ERROR_COLOUR: Final = QColor(240, 80, 80)

Index = QModelIndex | QPersistentModelIndex
SortKey = tuple[int, float | str] | None


def _number(text: str | None) -> float | None:
    try:
        return float((text or "").strip())
    except ValueError:
        return None


def _text_key(text: str) -> SortKey:
    text = strip_tags(text).strip()
    if not text:
        return None
    number = _number(text)
    return (0, number) if number is not None else (1, text.casefold())


def _length(record: SongRecord) -> float | None:
    """Length in seconds, from ``song.ini`` or else from the notes."""
    ms = _number(record.value("song_length"))
    if ms is not None and ms > 0:
        return ms / 1000
    return record.stats.chart_seconds if record.stats else None


def _clock(seconds: float | None) -> str:
    if seconds is None:
        return ""
    whole = round(seconds)
    return (
        f"{whole // 3600}:{whole // 60 % 60:02}:{whole % 60:02}"
        if whole >= 3600
        else f"{whole // 60}:{whole % 60:02}"
    )


@dataclass(frozen=True, slots=True)
class Column:
    """One column of the song list.

    Attributes:
        id: Stable name, for saved settings.
        title: Header text.
        show: Text to show.
        sort: Value to sort by, or ``None`` for a blank, which goes last.
        key: The ``song.ini`` key it edits, if any.
        width: Starting width in pixels.
        visible: Shown until the person hides it.
        raw: The text with its rich text tags, for drawing them, if it can have any.
    """

    id: str
    title: str
    show: Callable[[SongRecord], str]
    sort: Callable[[SongRecord], SortKey]
    key: str | None = None
    width: int = 120
    visible: bool = True
    raw: Callable[[SongRecord], str] | None = None  # Text with its tags, to draw them.
    icons: str | None = None  # Folder of difficulty icons, for a rating column.
    charted: str | None = None  # Instrument whose charted difficulties are drawn.


def _ini(key: str, title: str | None = None, width: int = 160, visible: bool = True) -> Column:
    def show(record: SongRecord) -> str:
        return strip_tags(record.value(key) or "")

    def sort(record: SongRecord) -> SortKey:
        return _text_key(record.value(key) or "")

    def raw(record: SongRecord) -> str:
        return record.value(key) or ""

    return Column(key, title or label(key), show, sort, key, width, visible, raw)


ICONS: Final = Path(__file__).parent / "icons" / "difficulty"
HIGHEST_ICON: Final = 18  # Ratings above this show the "Unspecified" icon.


def difficulty_icon(text: str | None) -> str | None:
    """The icon's name for a rating in ``song.ini``, or ``None`` to show nothing.

    Nothing set, or ``-1``, which games read as no rating, shows nothing. A
    whole number up to 18 has its own icon. Anything else that is set, higher
    or not a whole number, shows "Unspecified".

    >>> [difficulty_icon(t) for t in ("", "-1", "6", "6.0", "19", "hard")]
    [None, None, '6', '6', 'Unspecified', 'Unspecified']
    """
    if not (text or "").strip():
        return None
    number = _number(text)
    if number is not None and number < 0:
        return None
    if number is not None and number.is_integer() and number <= HIGHEST_ICON:
        return str(int(number))
    return "Unspecified"


_icon_cache: dict[tuple[str, str, int], QPixmap] = {}


def icon_pixmap(instrument: str, name: str, height: int, ratio: float = 1.0) -> QPixmap | None:
    """A difficulty icon scaled to a height in pixels, kept for reuse."""
    device = round(height * ratio)
    key = (instrument, name, device)
    if key not in _icon_cache:
        image = QPixmap(str(ICONS / instrument / f"{name}.png"))
        if image.isNull():
            return None
        scaled = image.scaledToHeight(device, Qt.TransformationMode.SmoothTransformation)
        scaled.setDevicePixelRatio(ratio)
        _icon_cache[key] = scaled
    return _icon_cache[key]


def _rating(key: str, title: str, visible: bool = True, icons: str | None = None) -> Column:
    def value(record: SongRecord) -> float | None:
        number = _number(record.value(key))
        return number if number is not None and number >= 0 else None

    def show(record: SongRecord) -> str:
        number = value(record)
        return "" if number is None else f"{number:g}"

    def sort(record: SongRecord) -> SortKey:
        number = value(record)
        return None if number is None else (0, number)

    return Column(key, title, show, sort, key, 64 if icons else 56, visible, icons=icons)


def _stat(
    id: str,
    title: str,
    get: Callable[[SongRecord], float | None],
    text: Callable[[float], str],
    width: int = 80,
    visible: bool = True,
) -> Column:
    def show(record: SongRecord) -> str:
        number = get(record)
        return "" if number is None else text(number)

    def sort(record: SongRecord) -> SortKey:
        number = get(record)
        return None if number is None else (0, number)

    return Column(id, title, show, sort, None, width, visible)


INSTRUMENT_COLUMNS: Final = (
    ("Guitar", "Guitar"),
    ("Bass", "Bass"),
    ("Drums", "Drums"),
    ("Keys", "Keys"),
    ("Rhythm", "Rhythm"),
    ("Co-op guitar", "Co-op"),
    ("GHL guitar", "GHL Guitar"),
    ("GHL bass", "GHL Bass"),
)
"""Instruments with a column each, by their name in ``SongStats`` and for headers."""

VOCAL_COLUMNS: Final = (("Vocals", "Vocals"), ("Harmonies", "Harmonies"))
"""Vocal parts with note columns. They have no difficulties or star power multiplier."""


def _column_id(prefix: str, instrument: str) -> str:
    return prefix + instrument.lower().replace(" ", "_").replace("-", "_")


def _expert_track(record: SongRecord, instrument: str) -> TrackSummary | None:
    """An instrument's Expert track, or a vocal part, which has no difficulty."""
    if record.stats is None:
        return None
    return next(
        (
            track
            for track in (*record.stats.tracks, *record.stats.vocals)
            if track.instrument == instrument and track.difficulty in ("Expert", "")
        ),
        None,
    )


def _track_stats(instrument: str, title: str) -> tuple[Column, Column]:
    """Notes and peak notes per second on an instrument's Expert track. Hidden at first."""

    def notes(record: SongRecord) -> float | None:
        track = _expert_track(record, instrument)
        return None if track is None else track.notes

    def nps(record: SongRecord) -> float | None:
        track = _expert_track(record, instrument)
        return None if track is None else track.peak_nps

    return (
        _stat(
            _column_id("notes_", instrument),
            f"{title} notes",
            notes,
            lambda n: f"{n:,.0f}",
            90,
            False,
        ),
        _stat(_column_id("nps_", instrument), f"{title} NPS", nps, lambda n: f"{n:g}", 84, False),
    )


def _multiplier(instrument: str, title: str, visible: bool = True) -> Column:
    """The average star power multiplier on Expert, worked out in the background."""

    def get(record: SongRecord) -> float | None:
        return record.multipliers.get((instrument, "Expert"))

    return _stat(
        _column_id(_MULTIPLIER_PREFIX, instrument), title, get, lambda n: f"{n:.3f}x", 84, visible
    )


_MULTIPLIER_PREFIX: Final = "sp_"

CHART_DIFFICULTIES: Final = ("Easy", "Medium", "Hard", "Expert")
"""In the order their badges are drawn, easiest first."""
CHART_LETTERS: Final = ("E", "M", "H", "X")  # Expert is X, as Easy has E.
_CHARTED_PREFIX: Final = "charted_"


def charted_difficulties(record: SongRecord, instrument: str) -> tuple[bool, ...] | None:
    """Which difficulties of an instrument have notes, easiest first.

    ``None`` until the notes are read, or if none of its difficulties are charted.

    >>> from backbeat.songs import SongStats
    >>> song = SongRecord(Path("A/notes.chart"))
    >>> song.stats = SongStats(tracks=(TrackSummary("Bass", "Expert", 9, 1, 1, 0, 0),))
    >>> charted_difficulties(song, "Bass"), charted_difficulties(song, "Drums")
    ((False, False, False, True), None)
    """
    if record.stats is None:
        return None
    found = {t.difficulty for t in record.stats.tracks if t.instrument == instrument}
    if not found:
        return None
    return tuple(difficulty in found for difficulty in CHART_DIFFICULTIES)


def _charted(instrument: str, title: str) -> Column:
    """The difficulties charted for an instrument, drawn as badges. Hidden at first."""

    def show(record: SongRecord) -> str:  # For searching and copying; badges are drawn.
        found = charted_difficulties(record, instrument)
        if found is None:
            return ""
        letters = (letter for letter, on in zip(CHART_LETTERS, found, strict=True) if on)
        return " ".join(letters)

    def sort(record: SongRecord) -> SortKey:
        found = charted_difficulties(record, instrument)
        if found is None:
            return None
        # By how many are charted, then by the hardest: Expert counts most.
        bits = sum(1 << n for n, on in enumerate(found) if on)
        return (0, sum(found) * 16 + bits)

    return Column(
        _column_id(_CHARTED_PREFIX, instrument),
        f"{title} diffs",
        show,
        sort,
        None,
        96,
        False,
        charted=instrument,
    )


def _charter_sort(record: SongRecord) -> SortKey:
    return _text_key(record.charter)


def _instruments(record: SongRecord) -> str:
    return ", ".join(record.stats.instruments) if record.stats else ""


ERROR_ICON: Final = "\u274c"  # ❌
WARNING_ICON: Final = "\u26a0\ufe0f"  # ⚠️


def _problem_icon(record: SongRecord) -> str:
    """❌ for a song with errors, ⚠️ for one with warnings, and nothing otherwise.

    Star power multipliers out of range count too, as soon as they are known, and
    Settings decide how much checks that are not Bridge's count.
    """
    if record.errors:
        return ERROR_ICON
    return WARNING_ICON if record.warnings else ""


def _problem_sort(record: SongRecord) -> SortKey:
    """Errors before warnings, both before clean songs, and unchecked ones last."""
    if record.errors is None or record.warnings is None:
        return None
    return (0, -bool(record.errors) * 2 - bool(record.warnings))


COLUMNS: Final[tuple[Column, ...]] = (
    Column("problems", "", _problem_icon, _problem_sort, None, 30),
    Column(
        "art", "", lambda r: "", lambda r: None if r.album_art is None else (0, 1), None, THUMB + 12
    ),
    _ini("name", width=220),
    _ini("artist", width=170),
    _ini("album", width=170),
    _ini("genre", width=110),
    _ini("year", width=60),
    Column(
        "charter",
        "Charter",
        lambda r: r.charter,
        _charter_sort,
        "charter",
        140,
        raw=lambda r: r.value("charter") or r.value("frets") or "",
    ),
    _stat("length", "Length", _length, lambda s: _clock(s), 64),
    Column("format", "Format", lambda r: r.format, lambda r: (1, r.format), None, 60),
    Column(
        "instruments", "Instruments", _instruments, lambda r: _text_key(_instruments(r)), None, 200
    ),
    _rating("diff_guitar", "Guitar", icons="5-Fret Guitar"),
    _rating("diff_bass", "Bass", icons="5-Fret Bass"),
    _rating("diff_drums", "Drums", icons="Drums"),
    _rating("diff_keys", "Keys", visible=False, icons="Keys"),
    _rating("diff_rhythm", "Rhythm", visible=False, icons="5-Fret Rhythm"),
    _rating("diff_guitar_coop", "Co-op", visible=False, icons="5-Fret Co-op"),
    _rating("diff_guitarghl", "GHL Guitar", visible=False, icons="6-Fret Guitar"),
    _rating("diff_bassghl", "GHL Bass", visible=False, icons="6-Fret Bass"),
    _rating("diff_drums_real", "Pro Drums", visible=False, icons="Drums"),
    _rating("diff_vocals", "Vocals", visible=False),  # No icons for vocals.
    _rating("diff_vocals_harm", "Harmonies", visible=False),
    # Which difficulties are charted, drawn as badges, one column for each instrument.
    *(_charted(instrument, title) for instrument, title in INSTRUMENT_COLUMNS),
    # Expert's notes and peak notes per second, a pair for each instrument.
    *(
        column
        for instrument, title in (*INSTRUMENT_COLUMNS, *VOCAL_COLUMNS)
        for column in _track_stats(instrument, title)
    ),
    _multiplier("Guitar", "Guitar SP"),
    _multiplier("Bass", "Bass SP"),
    _multiplier("Drums", "Drums SP"),
    _multiplier("Keys", "Keys SP", visible=False),
    _multiplier("Rhythm", "Rhythm SP", visible=False),
    _multiplier("Co-op guitar", "Co-op SP", visible=False),
    _multiplier("GHL guitar", "GHL Guitar SP", visible=False),
    _multiplier("GHL bass", "GHL Bass SP", visible=False),
    _ini("icon", width=90, visible=False),
    _ini("playlist", width=120, visible=False),
    _ini("loading_phrase", width=200, visible=False),
    _ini("explicit_lyrics", "Explicit", 70),
    Column(
        "folder", "Folder", lambda r: r.folder.name, lambda r: _text_key(r.folder.name), None, 220
    ),
)
_UNTITLED: Final = {"problems": "Errors and warnings", "art": "Album art"}


def column_name(column: Column) -> str:
    """A column's name in menus. Some have no header text, as they show pictures."""
    return column.title or _UNTITLED.get(column.id, column.id)


COLUMN_IDS: Final = {column.id: number for number, column in enumerate(COLUMNS)}
MULTIPLIER_COLUMNS: Final = frozenset(c.id for c in COLUMNS if c.id.startswith(_MULTIPLIER_PREFIX))
"""Columns of average star power multipliers, filled in by the background work."""
TRACK_STAT_COLUMNS: Final = frozenset(
    c.id for c in COLUMNS if c.id.startswith(("notes_", "nps_", _CHARTED_PREFIX))
)
"""Columns of each instrument's notes and density, filled in once the notes are read."""


# --- Thumbnails


class _Loaded(QObject):
    done = Signal(str)


class _LoadThumb(QRunnable):
    def __init__(self, path: str, store: Callable[[str, QImage], None], size: int) -> None:
        super().__init__()
        self._path, self._store, self._size = path, store, size

    def run(self) -> None:
        reader = QImageReader(self._path)
        reader.setAutoTransform(True)
        original = reader.size()
        if original.isValid() and original.width() > 0 and original.height() > 0:
            reader.setScaledSize(
                original.scaled(self._size, self._size, Qt.AspectRatioMode.KeepAspectRatio)
            )
        self._store(self._path, reader.read())


class Thumbnails(QObject):
    """Small copies of images, read in the background and kept for reuse."""

    loaded = Signal(str)

    def __init__(self, size: int = THUMB) -> None:
        super().__init__()
        self._size = size
        self._images: dict[str, QImage] = {}
        self._pixmaps: dict[str, QPixmap] = {}
        self._asked: set[str] = set()
        self._lock = threading.Lock()
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(2)
        self._signal = _Loaded()
        self._signal.done.connect(self.loaded)

    def get(self, path: Path) -> QPixmap | None:
        """The thumbnail if it is ready. If not, it is read and ``loaded`` says when."""
        key = str(path)
        pixmap = self._pixmaps.get(key)
        if pixmap is not None:
            return pixmap
        with self._lock:
            image = self._images.pop(key, None)
        if image is not None:
            pixmap = QPixmap.fromImage(image)
            self._pixmaps[key] = pixmap
            return pixmap
        if key not in self._asked:
            self._asked.add(key)
            self._pool.start(_LoadThumb(key, self._store, self._size))
        return None

    def forget(self, path: Path) -> None:
        """Read an image again next time, because it changed."""
        key = str(path)
        self._pixmaps.pop(key, None)
        self._asked.discard(key)
        with self._lock:
            self._images.pop(key, None)

    def clear(self) -> None:
        """Forget every image."""
        self._pool.clear()
        self._pixmaps.clear()
        self._asked.clear()
        with self._lock:
            self._images.clear()

    def _store(self, key: str, image: QImage) -> None:
        with self._lock:
            self._images[key] = image
        self._signal.done.emit(key)


# --- Model


class SongModel(QAbstractTableModel):
    """Every song found, one row each.

    Edits made in a cell are not applied here: ``edit_requested`` asks the
    window, so that they can be undone.
    """

    edit_requested = Signal(object, str, object)

    def __init__(self, thumbnails: Thumbnails | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.records: list[SongRecord] = []
        self._rows: dict[int, int] = {}
        self._by_art: dict[str, list[SongRecord]] = {}
        self.thumbnails = thumbnails
        self._bold = QFont()
        self._bold.setBold(True)
        if thumbnails is not None:
            thumbnails.loaded.connect(self._thumbnail_loaded)

    def rowCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.records)

    def columnCount(self, parent: Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if orientation != Qt.Orientation.Horizontal:
            return None
        column = COLUMNS[section]
        if role == Qt.ItemDataRole.DisplayRole:
            return column.title
        if role == Qt.ItemDataRole.ToolTipRole:
            if column.id == "problems":
                return f"Mistakes: {ERROR_ICON} errors, {WARNING_ICON} warnings"
            if column.id == "art":
                return "Album art"
            return f"song.ini: {column.key}" if column.key else column.title
        return None

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        record = self.records[index.row()]
        column = COLUMNS[index.column()]
        if role == Qt.ItemDataRole.DisplayRole:
            return column.show(record)
        if role == Qt.ItemDataRole.EditRole:
            return (record.value(column.key) or "") if column.key else column.show(record)
        if role == SORT_ROLE:
            return column.sort(record)
        if role == RECORD_ROLE:
            return record
        if role == RICH_ROLE:
            text = column.raw(record) if column.raw else ""
            return rich_html(text) if has_tags(text) else None
        if role == ICON_ROLE:
            if not column.icons or not column.key:
                return None
            name = difficulty_icon(record.value(column.key))
            return None if name is None else (column.icons, name)
        if role == CHARTED_ROLE:
            return charted_difficulties(record, column.charted) if column.charted else None
        if role == Qt.ItemDataRole.DecorationRole and column.id == "art":
            art = record.album_art
            if art is not None and self.thumbnails is not None:
                return self.thumbnails.get(art)
            return None
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return int(Qt.AlignmentFlag.AlignCenter)  # Every column, text and numbers alike.
        if role == Qt.ItemDataRole.BackgroundRole and column.key and record.is_staged(column.key):
            return QBrush(STAGED_COLOUR)
        if (
            role == Qt.ItemDataRole.ForegroundRole
            and column.id == "name"
            and (record.save_error or record.scan_error or record.ini_problem)
        ):
            return QBrush(ERROR_COLOUR)
        if role == Qt.ItemDataRole.FontRole and column.id == "name" and record.dirty:
            return self._bold
        if role == Qt.ItemDataRole.ToolTipRole:
            return self._tooltip(record, column)
        return None

    def _tooltip(self, record: SongRecord, column: Column) -> str | None:
        if column.id == "problems":
            errors, warnings = record.errors, record.warnings
            later = "" if record.found is not None else " Not checked for other mistakes yet."
            if errors is None or warnings is None:
                return "Not checked for mistakes yet"
            if not errors and not warnings:
                return "No errors or warnings" + later
            counts = f"{errors:,} errors, {warnings:,} warnings"
            return f"{counts}. Select the song and press Chart errors to see them.{later}"
        if column.charted:
            found = charted_difficulties(record, column.charted)
            if found is None:
                return None if record.stats else "Not read yet"
            have = [d for d, on in zip(CHART_DIFFICULTIES, found, strict=True) if on]
            missing = [d for d, on in zip(CHART_DIFFICULTIES, found, strict=True) if not on]
            text = f"{column.charted}: {', '.join(have)} charted"
            return text + (f". Not charted: {', '.join(missing)}" if missing else "")
        lines = []
        if column.icons and column.key and record.value(column.key):
            # The icon hides the number, so say what is in song.ini.
            lines.append(f"{column.title} difficulty: {record.value(column.key)}")
        if column.key and record.is_staged(column.key):
            old = record.disk.get(column.key)
            lines.append(f"Unsaved. Saved value: {'(none)' if old is None else repr(old)}")
        if column.id in ("name", "art", "folder"):
            lines += [
                problem
                for problem in (record.save_error, record.scan_error, record.ini_problem)
                if problem
            ]
            if column.id == "folder":
                lines.append(str(record.folder))
        if column.key and not record.has_ini and column.key in record.disk:
            lines.append("From the chart. A song.ini will be created when you save an edit.")
        return "\n".join(lines) or None

    def flags(self, index: Index) -> Qt.ItemFlag:
        flags = super().flags(index)
        if index.isValid():
            column = COLUMNS[index.column()]
            record = self.records[index.row()]
            if column.key and record.editable and can_write(column.key):
                flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def setData(self, index: Index, value: Any, role: int = Qt.ItemDataRole.EditRole) -> bool:
        column = COLUMNS[index.column()]
        if role != Qt.ItemDataRole.EditRole or not column.key:
            return False
        record = self.records[index.row()]
        text = str(value).strip()
        if text != (record.value(column.key) or ""):
            self.edit_requested.emit(record, column.key, text)
        return True

    # --- Changing the rows

    def clear(self) -> None:
        """Remove every song."""
        self.beginResetModel()
        self.records, self._rows, self._by_art = [], {}, {}
        self.endResetModel()

    def add(self, records: Sequence[SongRecord]) -> None:
        """Add songs at the end."""
        if not records:
            return
        start = len(self.records)
        self.beginInsertRows(QModelIndex(), start, start + len(records) - 1)
        for record in records:
            self._rows[id(record)] = len(self.records)
            self.records.append(record)
            self._remember_art(record)
        self.endInsertRows()

    def refresh(self, records: Iterable[SongRecord]) -> None:
        """Show changes to these songs."""
        rows = sorted(self._rows[id(r)] for r in records if id(r) in self._rows)
        last = len(COLUMNS) - 1
        for row in rows:
            record = self.records[row]
            self._remember_art(record)
            self.dataChanged.emit(self.index(row, 0), self.index(row, last))

    def row_of(self, record: SongRecord) -> int | None:
        """The row of a song, or ``None``."""
        return self._rows.get(id(record))

    def _remember_art(self, record: SongRecord) -> None:
        art = record.album_art
        if art is not None:
            songs = self._by_art.setdefault(str(art), [])
            if record not in songs:
                songs.append(record)

    def _thumbnail_loaded(self, path: str) -> None:
        for record in self._by_art.get(path, []):
            row = self._rows.get(id(record))
            if row is not None:
                index = self.index(row, COLUMN_IDS["art"])
                self.dataChanged.emit(index, index, [Qt.ItemDataRole.DecorationRole])


# --- Drawing rich text


class RichTextDelegate(QStyledItemDelegate):
    """Draws text with its colours, bold and italics, as games show it.

    Cells without tags are drawn as usual, which is faster. Editing a cell
    suggests the other fields after ``=``, as the panel does.
    """

    def createEditor(  # noqa: N802 - Qt's name.
        self, parent: QWidget, option: QStyleOptionViewItem, index: Index
    ) -> QWidget:
        editor = super().createEditor(parent, option, index)
        column = COLUMNS[index.column()]
        record = index.data(RECORD_ROLE)
        if isinstance(editor, QLineEdit) and column.key and isinstance(record, SongRecord):
            own = column.key
            FieldCompleter(editor, lambda: field_keys(record.keys(), leave_out=own))
        return editor

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: Index) -> None:
        icon = index.data(ICON_ROLE)
        if icon:
            self._paint_icon(painter, option, index, icon)
            return
        charted = index.data(CHARTED_ROLE)
        if charted:
            self._paint_charted(painter, option, index, charted)
            return
        html = index.data(RICH_ROLE)
        if not html:
            super().paint(painter, option, index)
            return
        item = QStyleOptionViewItem(option)
        self.initStyleOption(item, index)
        item.text = ""  # The background, selection and focus are drawn as usual.
        widget = item.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, item, painter, widget)

        selected = bool(item.state & QStyle.StateFlag.State_Selected)
        role = QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text
        document = QTextDocument()
        document.setDocumentMargin(0)
        document.setDefaultFont(item.font)
        colour = item.palette.color(role).name()
        document.setHtml(f'<span style="color:{colour}; white-space:pre">{html}</span>')
        area = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, item, widget)
        width, height = document.idealWidth(), document.size().height()
        # Centred like the other cells, or from the left with the end cut off if too long.
        x = area.x() + max((area.width() - width) / 2, 0)
        y = area.y() + (area.height() - height) / 2
        painter.save()
        painter.setClipRect(area)
        painter.translate(x, y)
        document.drawContents(painter)
        painter.restore()

    def _paint_icon(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: Index,
        icon: tuple[str, str],
    ) -> None:
        """Draw a difficulty icon in the middle of the cell, instead of the number."""
        item = QStyleOptionViewItem(option)
        self.initStyleOption(item, index)
        item.text = ""
        widget = item.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, item, painter, widget)
        device = painter.device()
        ratio = device.devicePixelRatioF() if device is not None else 1.0
        area = item.rect.adjusted(2, 4, -2, -4)
        height = min(ICON_HEIGHT, area.height(), int(area.width() * ICON_ASPECT))
        pixmap = icon_pixmap(icon[0], icon[1], max(height, 8), ratio)
        if pixmap is None:
            return
        width = pixmap.width() / ratio
        x = area.x() + (area.width() - width) / 2
        y = area.y() + (area.height() - pixmap.height() / ratio) / 2
        painter.drawPixmap(round(x), round(y), pixmap)

    def _paint_charted(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: Index,
        charted: tuple[bool, ...],
    ) -> None:
        """Draw a badge for each difficulty, easiest first: filled in its colour if
        charted, a faint outline if not."""
        item = QStyleOptionViewItem(option)
        self.initStyleOption(item, index)
        item.text = ""
        widget = item.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, item, painter, widget)
        area = item.rect.adjusted(3, 3, -3, -3)
        gap = 3
        size = min(18.0, area.height(), (area.width() - gap * 3) / 4)
        if size < 6:
            return
        x = area.x() + (area.width() - (size * 4 + gap * 3)) / 2
        y = area.y() + (area.height() - size) / 2
        faint = QColor(item.palette.color(QPalette.ColorRole.Text))
        faint.setAlphaF(0.35)
        font = QFont(item.font)
        font.setBold(True)
        font.setPixelSize(max(int(size * 0.6), 6))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(font)
        for number, (letter, on) in enumerate(zip(CHART_LETTERS, charted, strict=True)):
            box = QRectF(x + number * (size + gap), y, size, size)
            colour = DIFFICULTY_COLOURS[number]
            if on:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(colour)
                painter.drawRoundedRect(box, 3, 3)
                painter.setPen(QColor(255, 255, 255))
            else:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(faint, 1))
                painter.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), 3, 3)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, letter)
        painter.restore()


# --- Sorting and searching


class SongProxy(QSortFilterProxyModel):
    """Sorts by typed values with blanks last, and filters by a search."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.setSortRole(SORT_ROLE)
        # Rows must not move while values are being edited.
        self.setDynamicSortFilter(False)
        self._words: list[str] = []

    def set_search(self, text: str) -> None:
        """Show only songs that have every word somewhere in their details."""
        self.beginFilterChange()
        self._words = text.casefold().split()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def resort(self) -> None:
        """Sort again by the current column, after values changed."""
        if self.sortColumn() >= 0:
            self.sort(self.sortColumn(), self.sortOrder())

    def filterAcceptsRow(self, source_row: int, source_parent: Index) -> bool:
        model = self.sourceModel()
        assert isinstance(model, SongModel)
        if not self._words:
            return True
        record = model.records[source_row]
        found = " ".join(
            [
                record.name,
                record.artist,
                record.charter,
                record.folder.name,
                record.format,
                *(
                    strip_tags(record.value(key) or "")
                    for key in ("album", "genre", "year", "icon", "playlist")
                ),
                *(record.stats.instruments if record.stats else ()),
            ]
        ).casefold()
        return all(word in found for word in self._words)

    def lessThan(self, left: Index, right: Index) -> bool:
        a: SortKey = left.data(SORT_ROLE)
        b: SortKey = right.data(SORT_ROLE)
        if a is None or b is None:
            if a is None and b is None:
                return False
            # Blanks go last in both directions. Qt swaps the sides for descending.
            ascending = self.sortOrder() == Qt.SortOrder.AscendingOrder
            return (b is None) if ascending else (a is None)
        return a < b
