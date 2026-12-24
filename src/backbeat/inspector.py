"""The panel beside the list: images, details and every ``song.ini`` field of the selection."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Final

from PySide6.QtCore import QRectF, QSize, Qt, QUrl, Signal, SignalInstance
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFocusEvent,
    QImageReader,
    QKeyEvent,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPalette,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from backbeat.audio import StreamFactory, length, song_audio
from backbeat.completion import FieldCompleter, field_keys
from backbeat.fields import BY_KEY, FIELDS, GROUPS, OTHER_GROUP, can_write, label, rich_html
from backbeat.player import AudioPanel
from backbeat.songs import BAND_KEY, SongRecord, band_difficulty, fill

Change = tuple[SongRecord, str, str | None]
PREVIEW_KEY = "preview_start_time"  # Milliseconds into the audio.
LENGTH_KEY = "song_length"  # Milliseconds.

DIFFICULTIES: Final = ("Expert", "Hard", "Medium", "Easy")
TRACK_COLUMNS: Final = (
    "Instrument",
    "Difficulty",
    "Notes",
    "Avg NPS",
    "Peak NPS",
    "SP",
    "Avg mult",
    "Solos",
)
"""The table of a song's tracks."""
TRACK_COLUMN_TIPS: Final = {
    "Avg NPS": "Notes per second from the first note to the last, counting a chord once",
    "Peak NPS": "Most notes in any one second, counting a chord once",
    "SP": "Star power phrases",
    "Avg mult": "Average multiplier on the best star power path, with Clone Hero's rules",
}
MULT_COLUMN: Final = TRACK_COLUMNS.index("Avg mult")
ALBUM_SIZES: Final = ((500, 500), (512, 512))
BACKGROUND_SIZES: Final = ((1280, 720), (1920, 1080), (2560, 1440))
_WARN: Final = "color: #ffb020;"
_MUTED: Final = "color: palette(placeholder-text);"


def _picture(path: Path, box: int) -> tuple[QPixmap | None, tuple[int, int] | None]:
    """A scaled copy of an image, and the size of the original."""
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and size.width() > 0 and size.height() > 0:
        reader.setScaledSize(size.scaled(box, box, Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        return None, None
    return QPixmap.fromImage(image), (size.width(), size.height())


class ArtHeader(QWidget):
    """Album art in front of the song's background, darkened and fading into the panel."""

    # Out of 255: how much darker the background is drawn. Less on a light panel, so the
    # fade into it does not pass through a muddy grey.
    DIM: Final = 150
    DIM_LIGHT: Final = 100

    def __init__(self, art: QPixmap | None, background: QPixmap | None) -> None:
        super().__init__()
        self.art = art
        self.background = background
        self._scaled: QPixmap | None = None  # The background at the current size.
        self._scaled_for = QSize()
        self.setMinimumHeight(240)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        return QSize(400, 280)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        area = QRectF(self.rect())
        panel = self.palette().color(QPalette.ColorRole.Window)
        if self.background is not None:
            clip = QPainterPath()
            clip.addRoundedRect(area, 8, 8)
            painter.save()
            painter.setClipPath(clip)
            # Fill the whole header, cutting off what sticks out, like a cover photo.
            if self._scaled is None or self._scaled_for != self.size():
                self._scaled_for = self.size()
                self._scaled = self.background.scaled(
                    self.size(),
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
            scaled = self._scaled
            x = (scaled.width() - self.width()) // 2
            y = (scaled.height() - self.height()) // 2
            painter.drawPixmap(0, 0, scaled, x, y, self.width(), self.height())
            dim = self.DIM_LIGHT if panel.lightness() > 128 else self.DIM
            painter.fillRect(area, QColor(0, 0, 0, dim))
            fade = QLinearGradient(0, area.height() * 0.4, 0, area.height())
            clear = QColor(panel)
            clear.setAlpha(0)
            fade.setColorAt(0, clear)
            fade.setColorAt(1, panel)
            painter.fillRect(area, fade)
            painter.restore()

        side = int(min(self.height() - 40, self.width() - 40, 220))
        box = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
        if self.art is None:
            painter.setPen(
                QPen(self.palette().color(QPalette.ColorRole.Mid), 1, Qt.PenStyle.DashLine)
            )
            painter.drawRoundedRect(box, 6, 6)
            painter.setPen(self.palette().color(QPalette.ColorRole.PlaceholderText))
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, "No album art")
            return
        art = self.art.scaled(
            side,
            side,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        target = QRectF(
            (self.width() - art.width()) / 2,
            (self.height() - art.height()) / 2,
            art.width(),
            art.height(),
        )
        if self.background is not None:
            # A soft shadow, so the art stands out from the background.
            painter.setPen(Qt.PenStyle.NoPen)
            for spread in range(1, 13, 2):
                painter.setBrush(QColor(0, 0, 0, 14))
                painter.drawRoundedRect(
                    target.adjusted(-spread, -spread + 4, spread, spread + 4), 6, 6
                )
        painter.drawPixmap(target.toRect(), art)


class FieldEdit(QLineEdit):
    """A text box for one key. Escape puts back the value it had."""

    def __init__(self, key: str) -> None:
        super().__init__()
        self.key = key
        self.shown = ""
        self.setClearButtonEnabled(False)

    def show_value(self, text: str, placeholder: str) -> None:
        """Show a value, unless the person is typing in this box."""
        if self.hasFocus() and self.isModified():
            return
        self.shown = text
        self.setText(text)
        self.setPlaceholderText(placeholder)
        self.setModified(False)
        self.setCursorPosition(0)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and self.isModified():
            self.setText(self.shown)
            self.setModified(False)
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        self.setCursorPosition(0)


class FieldRow(QWidget):
    """A key's text box and its remove button."""

    def __init__(self, key: str, inspector: Inspector) -> None:
        super().__init__()
        self.key = key
        self.inspector = inspector
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.edit = FieldEdit(key)
        self.edit.setObjectName("fieldEdit")
        self.edit.editingFinished.connect(self._commit)
        # Typing = suggests the other fields, to copy one of them.
        self.completer = FieldCompleter(
            self.edit, lambda: field_keys(inspector._keys(), leave_out=key)
        )
        self.remove = QToolButton()
        self.remove.setText("✕")
        self.remove.setAutoRaise(True)
        # Disabled once the key is gone, so it must not hold focus: see path_button.
        self.remove.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.remove.setToolTip(f"Remove {key} from the selected songs")
        self.remove.clicked.connect(self._remove)
        layout.addWidget(self.edit, 1)
        # Some fields can be worked out: see TOOLS.
        self.tool: QToolButton | None = None
        if key in TOOLS:
            self.tool = QToolButton()
            self.tool.setText(TOOLS[key])
            self.tool.setAutoRaise(True)
            self.tool.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # See remove.
            self.tool.clicked.connect(self._use_tool)
            layout.addWidget(self.tool)
        layout.addWidget(self.remove)
        field = BY_KEY.get(key)
        self.hint = field.hint if field else ""

    def update_from(self, records: Sequence[SongRecord]) -> None:
        """Show the value of the selected songs."""
        values = [record.value(self.key) for record in records]
        present = [value for value in values if value is not None]
        distinct = Counter(present)
        staged = any(record.is_staged(self.key) for record in records)
        writable = can_write(self.key) and any(record.editable for record in records)
        if len(distinct) == 1 and len(present) == len(values):
            text, placeholder = present[0], ""
        elif not present:
            text, placeholder = "", "Not set"
        else:
            text = ""
            missing = len(values) - len(present)
            placeholder = f"Multiple values ({len(distinct) + (1 if missing else 0)})"
        self.edit.show_value(text, placeholder)
        self.edit.setReadOnly(not writable)
        self.remove.setEnabled(writable and bool(present))
        if self.tool is not None:
            usable, tip = True, TOOL_TIPS[self.key]
            if self.key == PREVIEW_KEY:  # Only one song's audio is in the player.
                usable = len(records) == 1 and self.inspector.audio.has_audio
                if not usable:
                    tip = "Select one song with audio to set its preview from the player"
            self.tool.setEnabled(writable and usable)
            self.tool.setToolTip(tip)
        self.edit.setProperty("staged", staged)
        self.edit.style().unpolish(self.edit)
        self.edit.style().polish(self.edit)
        tips = [f"song.ini key: {self.key}"]
        if self.hint:
            tips.append(self.hint)
        tips.append(
            "Type =another_key, such as =album_track, to copy each song's own value of that "
            "field. Start with == for a value that begins with =."
        )
        if not can_write(self.key):
            tips.append("This key cannot be written back, so it is read-only.")
        if len(distinct) + (len(present) < len(values)) > 1:
            common = distinct.most_common(8)
            tips.append("Values in the selection:")
            tips += [f"  {value or '(blank)'}  ×{count}" for value, count in common]
            if len(present) < len(values):
                tips.append(f"  (not set)  ×{len(values) - len(present)}")
        if staged:
            saved = Counter(
                record.disk.get(self.key) for record in records if record.is_staged(self.key)
            )
            tips.append(
                "Unsaved. Saved values: "
                + ", ".join(repr(v) if v is not None else "(none)" for v in list(saved)[:5])
            )
        self.edit.setToolTip("\n".join(tips))

    def _commit(self) -> None:
        if not self.edit.isModified():
            return
        self.edit.setModified(False)
        text = self.edit.text().strip()
        self.inspector.apply(self.key, text, f"Set {label(self.key)}")

    def _remove(self) -> None:
        self.inspector.apply(self.key, None, f"Remove {label(self.key)}")

    def _use_tool(self) -> None:
        inspector, key = self.inspector, self.key
        if key == PREVIEW_KEY:
            milliseconds = round(inspector.audio.playhead * 1000)
            inspector.apply(key, str(milliseconds), f"Set {label(key)} from the player")
        elif key == BAND_KEY:
            inspector.apply_each(
                key,
                [(record, band_difficulty(record)) for record in inspector.records],
                f"Set {label(key)} to the average difficulty",
                "without other difficulty ratings",
            )
        elif key == LENGTH_KEY:
            inspector.apply_each(
                key,
                [(record, _audio_milliseconds(record)) for record in inspector.records],
                f"Set {label(key)} from the audio",
                "without audio that can be read",
            )


TOOLS: Final = {PREVIEW_KEY: "⏱", BAND_KEY: "⌀", LENGTH_KEY: "♪"}
"""Fields with a button that works out their value, and the button's text."""
TOOL_TIPS: Final = {
    PREVIEW_KEY: "Set the preview to start where the player's playhead is",
    BAND_KEY: (
        "Set each selected song's band difficulty to the average of its own other "
        "difficulty ratings, rounded. Ratings of -1 are left out."
    ),
    LENGTH_KEY: "Set each selected song's length to exactly how long its audio lasts",
}


def _audio_milliseconds(record: SongRecord) -> str | None:
    """How long a song's longest audio file lasts, in whole milliseconds, if it has any."""
    if record.audio_seconds is None:  # Not checked in the background yet.
        record.audio_seconds = length(song_audio(record.folder)) or None
    return None if record.audio_seconds is None else str(round(record.audio_seconds * 1000))


class Inspector(QWidget):
    """Shows the selected songs, and stages edits to all of them at once."""

    stage_requested = Signal(list, str)
    add_field_requested = Signal()
    path_requested = Signal(object, str, str)  # Song, instrument and difficulty.
    lyrics_requested = Signal(object)
    errors_requested = Signal(object)
    stats_requested = Signal(object)
    message = Signal(str)  # Something to tell the person, for the status bar.

    def __init__(self, audio_stream: Callable[[], StreamFactory | None] | None = None) -> None:
        """Make the panel.

        Args:
            audio_stream: Gives the sound card to play songs on, when one is
                played. The default sound card if left out.
        """
        super().__init__()
        self.records: list[SongRecord] = []
        self.rows: dict[str, FieldRow] = {}
        self._built_keys: list[str] = []
        self._images_shown: tuple[object, ...] = ()
        self._difficulty_song: SongRecord | None = None  # Whose difficulties are listed.

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        self.scroll_area = scroll
        body = QWidget()
        scroll.setWidget(body)
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(8, 8, 8, 8)

        self.title = QLabel("No songs selected")
        self.title.setTextFormat(Qt.TextFormat.RichText)  # Colours and italics in names.
        self.title.setWordWrap(True)
        self.title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        font = self.title.font()
        font.setPointSizeF(font.pointSizeF() * 1.3)
        font.setBold(True)
        self.title.setFont(font)
        self.body.addWidget(self.title)

        self.images = QWidget()
        self.images_layout = QGridLayout(self.images)
        self.images_layout.setContentsMargins(0, 0, 0, 0)
        self.body.addWidget(self.images)

        self.audio = AudioPanel(audio_stream)
        self._audio_song: SongRecord | None = None
        self.body.addWidget(self.audio)

        self.details = QLabel()
        self.details.setWordWrap(True)
        self.details.setTextFormat(Qt.TextFormat.RichText)
        self.details.setOpenExternalLinks(False)
        self.details.linkActivated.connect(lambda link: QDesktopServices.openUrl(QUrl(link)))
        self.body.addWidget(self.details)

        self.song_buttons = QWidget()
        buttons = QHBoxLayout(self.song_buttons)
        buttons.setContentsMargins(0, 0, 0, 0)
        self.lyrics_button = QPushButton("Lyrics")
        self.lyrics_button.setToolTip("Show the lyrics, one line for each phrase")
        self.lyrics_button.clicked.connect(lambda: self._ask(self.lyrics_requested))
        self.errors_button = QPushButton("Chart errors")
        self.errors_button.setToolTip("Check the chart, song.ini and files for mistakes")
        self.errors_button.clicked.connect(lambda: self._ask(self.errors_requested))
        self.stats_button = QPushButton("Statistics")
        self.stats_button.setToolTip(
            "Everything about the chart: tempo, events, lanes, modifiers, phrases, scoring "
            "and note density, for every track"
        )
        self.stats_button.clicked.connect(lambda: self._ask(self.stats_requested))
        for button in (self.lyrics_button, self.errors_button, self.stats_button):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # See path_button.
            buttons.addWidget(button)
        self.body.addWidget(self.song_buttons)

        self.tracks = QTreeWidget()
        self.tracks.setHeaderLabels(list(TRACK_COLUMNS))
        for title, tip in TRACK_COLUMN_TIPS.items():
            self.tracks.headerItem().setToolTip(TRACK_COLUMNS.index(title), tip)
        self.tracks.setRootIsDecorated(False)
        self.tracks.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.body.addWidget(self.tracks)

        # Drawing the best path for one track. Both choices only apply to this.
        self.path_row = QWidget()
        path_row = QHBoxLayout(self.path_row)
        path_row.setContentsMargins(0, 0, 0, 0)
        self.difficulty = QComboBox()
        self.difficulty.currentTextChanged.connect(lambda _text: self._show_path_row())
        self.instrument = QComboBox()
        self.instrument.currentTextChanged.connect(lambda _text: self._show_path_row())
        self.path_button = QPushButton("Draw SP path")
        # The button is disabled while drawing. If it had focus, Qt would pass it to the
        # next field down, and the panel would scroll there.
        self.path_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.path_button.setToolTip(
            "Find the best star power path for this instrument and difficulty, with Clone "
            "Hero's rules, and draw it on the chart"
        )
        self.path_button.clicked.connect(self._ask_for_path)
        path_row.addWidget(self.difficulty)
        path_row.addWidget(self.instrument)
        path_row.addWidget(self.path_button, 1)
        self.body.addWidget(self.path_row)

        self.fields_box = QWidget()
        self.fields_layout = QVBoxLayout(self.fields_box)
        self.fields_layout.setContentsMargins(0, 0, 0, 0)
        self.body.addWidget(self.fields_box)

        self.add_button = QPushButton("Add field…")
        self.add_button.clicked.connect(self.add_field_requested)
        self.body.addWidget(self.add_button)
        self.body.addStretch(1)
        self.set_records([])

    # --- Showing

    def set_records(self, records: Sequence[SongRecord]) -> None:
        """Show these songs."""
        self.records = list(records)
        song = self.records[0] if len(self.records) == 1 else None
        if song is not self._audio_song:  # Keeps playing while the same song is shown.
            self._audio_song = song
            self.audio.set_folder(song.folder if song else None, _preview_start(song))
        self.refresh()

    def reload_audio(self) -> None:
        """Read the shown song's audio files again, because they changed."""
        song = self._audio_song
        self.audio.set_folder(song.folder if song else None, _preview_start(song))

    def refresh(self, *, images: bool = False) -> None:
        """Show changes to the same songs. Text being typed is kept.

        Args:
            images: Read the pictures again, because files changed.
        """
        if images:
            self._images_shown = ()
        records = self.records
        self._show_title()
        self._show_images()
        if self._audio_song is not None:  # An edit to preview_start_time moves its marker.
            self.audio.set_preview(_preview_start(self._audio_song))
        self.refresh_details()
        keys = self._keys()
        if keys != self._built_keys:
            self._build(keys)
        for row in self.rows.values():
            row.update_from(records)
        self.fields_box.setVisible(bool(records))
        self.add_button.setVisible(bool(records))
        self.add_button.setEnabled(any(record.editable for record in records))

    def refresh_details(self) -> None:
        """Show new analysis results."""
        records = self.records
        self.details.setToolTip("")
        self.tracks.clear()
        self.tracks.setVisible(
            len(records) == 1 and bool(records[0].stats and records[0].stats.tracks)
        )
        self._show_path_row()
        self._show_song_buttons()
        if not records:
            self.details.setText("")
            return
        if len(records) > 1:
            dirty = sum(record.dirty for record in records)
            no_ini = sum(not record.has_ini for record in records)
            broken = sum(not record.editable for record in records)
            lines = [f"{len(records):,} songs selected. Edits here apply to all of them."]
            if dirty:
                lines.append(f"{dirty:,} with unsaved edits.")
            if no_ini:
                lines.append(f"{no_ini:,} without song.ini: one is created when an edit is saved.")
            if broken:
                lines.append(
                    f"<span style='{_WARN}'>{broken:,} with a song.ini that cannot be edited, "
                    "which are skipped.</span>"
                )
            self.details.setText("<br>".join(lines))
            return
        record = records[0]
        url = QUrl.fromLocalFile(str(record.folder)).toString()
        lines = [
            f"Folder: <a href='{url}'>{_escape(record.folder.name)}</a>",
            f"Chart: {_escape(record.chart.name)}",
        ]
        if not record.has_ini:
            lines.append(
                f"<span style='{_WARN}'>No song.ini. One is created from the chart when you "
                "save an edit.</span>"
            )
        for problem in (
            record.ini_problem,
            record.scan_error,
            record.analysis_error,
            record.save_error,
        ):
            if problem:
                lines.append(f"<span style='color:#f05050'>{_escape(problem)}</span>")
        stats = record.stats
        if stats is None and record.analysis_error is None and record.scan_error is None:
            lines.append(f"<span style='{_MUTED}'>Reading notes…</span>")
        elif stats is not None:
            extra = [f"{stats.sections} sections", "lyrics" if stats.has_lyrics else "no lyrics"]
            if stats.problems:
                extra.append(f"{len(stats.problems)} problems while reading")
            lines.append(", ".join(extra))
            for track in stats.tracks:
                multiplier = record.multipliers.get((track.instrument, track.difficulty))
                if (track.instrument, track.difficulty) not in record.multipliers:
                    shown = "—" if record.multipliers_done else "…"  # "…": still working.
                else:
                    shown = "—" if multiplier is None else f"{multiplier:.3f}x"
                self.tracks.addTopLevelItem(
                    QTreeWidgetItem(
                        [
                            track.instrument,
                            track.difficulty,
                            f"{track.notes:,}",
                            f"{track.average_nps:.1f}",
                            f"{track.peak_nps:g}",
                            str(track.star_power),
                            shown,
                            str(track.solos),
                        ]
                    )
                )
            for column in range(len(TRACK_COLUMNS)):
                self.tracks.resizeColumnToContents(column)
            # Tall enough for every row, up to ten.
            rows = min(self.tracks.topLevelItemCount(), 10)
            row_height = self.tracks.sizeHintForRow(0) if rows else 0
            frame = self.tracks.frameWidth() * 2
            self.tracks.setFixedHeight(
                self.tracks.header().height() + rows * row_height + frame + 2
            )
        self.details.setToolTip(str(record.folder))
        self.details.setText("<br>".join(lines))

    def _show_path_row(self) -> None:
        records = self.records
        stats = records[0].stats if len(records) == 1 else None
        self.path_row.setVisible(bool(stats and stats.tracks))
        if stats is None:
            return
        record = records[0]
        # Only difficulties this song charts, hardest first.
        charted = [d for d in DIFFICULTIES if any(t.difficulty == d for t in stats.tracks)]
        listed = [self.difficulty.itemText(i) for i in range(self.difficulty.count())]
        if listed != charted or self._difficulty_song is not record:
            # Each song starts on Expert, or its hardest difficulty if it has no Expert.
            chosen = self.difficulty.currentText()
            same_song = self._difficulty_song is record
            self.difficulty.blockSignals(True)
            self.difficulty.clear()
            self.difficulty.addItems(charted)
            self.difficulty.setCurrentText(
                chosen if same_song and chosen in charted else charted[0]
            )
            self.difficulty.blockSignals(False)
            self._difficulty_song = record
        self._show_path_button(record, self.difficulty.currentText())

    def _show_path_button(self, record: SongRecord, difficulty: str) -> None:
        stats = record.stats
        names = [t.instrument for t in stats.tracks if t.difficulty == difficulty] if stats else []
        listed = [self.instrument.itemText(i) for i in range(self.instrument.count())]
        if listed != names:
            chosen = self.instrument.currentText()
            self.instrument.blockSignals(True)
            self.instrument.clear()
            self.instrument.addItems(names)
            if chosen in names:
                self.instrument.setCurrentText(chosen)
            self.instrument.blockSignals(False)
        self.path_row.setVisible(bool(names))
        drawing = (self.instrument.currentText(), difficulty) in record.drawing
        self.path_button.setText("Drawing…" if drawing else "Draw SP path")
        self.path_button.setEnabled(not drawing)

    def _ask_for_path(self) -> None:
        if len(self.records) == 1 and self.instrument.currentText():
            self.path_requested.emit(
                self.records[0], self.instrument.currentText(), self.difficulty.currentText()
            )

    def _ask(self, signal: SignalInstance) -> None:
        if len(self.records) == 1:
            signal.emit(self.records[0])

    def _show_song_buttons(self) -> None:
        records = self.records
        self.song_buttons.setVisible(len(records) == 1)
        if len(records) != 1:
            return
        stats = records[0].stats
        has_lyrics = stats is None or stats.has_lyrics  # Not known until the notes are read.
        self.lyrics_button.setEnabled(has_lyrics)
        self.lyrics_button.setToolTip(
            "Show the lyrics, one line for each phrase" if has_lyrics else "This song has no lyrics"
        )

    def _show_title(self) -> None:
        records = self.records
        if not records:
            self.title.setText("No songs selected")
        elif len(records) == 1:
            self.title.setText(_rich_title(records[0]))
        else:
            self.title.setText(f"{len(records):,} songs selected")

    def _show_images(self) -> None:
        shown = (len(self.records), *((id(r), r.images) for r in self.records[:12]))
        if shown == self._images_shown:
            return
        self._images_shown = shown
        layout = self.images_layout
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget() if item else None
            if widget is not None:
                widget.deleteLater()
        records = self.records
        if len(records) == 1:
            record = records[0]
            art, art_size = _picture(record.album_art, 440) if record.album_art else (None, None)
            backgrounds = record.backgrounds
            first, first_size = _picture(backgrounds[0], 1200) if backgrounds else (None, None)
            header = ArtHeader(art, first)
            header.setToolTip(
                "\n".join(str(path.name) for path in [record.album_art, *backgrounds] if path)
            )
            layout.addWidget(header, 0, 0, 1, 2)
            layout.addWidget(self._captions(record, art_size, first_size), 1, 0, 1, 2)
            # Numbered backgrounds, which games pick between at random.
            for number, path in enumerate(backgrounds[1:4]):
                layout.addWidget(
                    self._image(path, 160, path.name, BACKGROUND_SIZES, "720p, 1080p or 1440p"),
                    2 + number // 2,
                    number % 2,
                )
        elif records:
            arts = [record.album_art for record in records if record.album_art is not None][:12]
            for number, path in enumerate(arts):
                pixmap, _ = _picture(path, 64)
                picture = QLabel()
                if pixmap is not None:
                    picture.setPixmap(pixmap)
                picture.setToolTip(str(path.parent.name))
                layout.addWidget(picture, number // 6, number % 6)
        self.images.setVisible(bool(records))

    def _captions(
        self,
        record: SongRecord,
        art_size: tuple[int, int] | None,
        background_size: tuple[int, int] | None,
    ) -> QLabel:
        """Names and sizes of the album art and first background, warning about bad ones."""
        parts = []
        images = [
            (record.album_art, art_size, ALBUM_SIZES, "512x512"),
            (
                record.backgrounds[0] if record.backgrounds else None,
                background_size,
                BACKGROUND_SIZES,
                "720p, 1080p or 1440p",
            ),
        ]
        for path, size, sizes, wanted in images:
            if path is None:
                continue
            if size is None:
                parts.append(f"<span style='{_WARN}'>{_escape(path.name)} cannot be read</span>")
            elif size not in sizes:
                text = f"{_escape(path.name)} {size[0]}x{size[1]} (should be {wanted})"
                parts.append(f"<span style='{_WARN}'>{text}</span>")
            else:
                parts.append(f"{_escape(path.name)} {size[0]}x{size[1]}")
        if record.album_art is None:
            parts.insert(0, f"<span style='{_MUTED}'>No album art</span>")
        caption = QLabel("&nbsp;&nbsp;·&nbsp;&nbsp;".join(parts))
        caption.setTextFormat(Qt.TextFormat.RichText)
        caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        caption.setWordWrap(True)
        return caption

    def _image(
        self, path: Path | None, box: int, name: str, sizes: Sequence[tuple[int, int]], wanted: str
    ) -> QWidget:
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        picture = QLabel()
        picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        caption = QLabel()
        caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if path is None:
            picture.setText("No album art")
            picture.setMinimumHeight(box // 2)
            picture.setStyleSheet("border: 1px dashed palette(mid);" + _MUTED)
        else:
            pixmap, size = _picture(path, box)
            if pixmap is None or size is None:
                picture.setText("Cannot be read")
                caption.setText(name)
                caption.setStyleSheet(_WARN)
            else:
                picture.setPixmap(pixmap)
                caption.setText(f"{path.name}  {size[0]}x{size[1]}")
                if size not in sizes:
                    caption.setStyleSheet(_WARN)
                    caption.setToolTip(f"Should be {wanted}")
        column.addWidget(picture)
        column.addWidget(caption)
        return holder

    # --- Fields

    def _keys(self) -> list[str]:
        if not self.records:
            return []
        found: dict[str, None] = {}
        for record in self.records:
            found.update(dict.fromkeys(record.keys()))
        known = [field.key for field in FIELDS]
        return known + sorted(key for key in found if key not in BY_KEY)

    def _build(self, keys: list[str]) -> None:
        focused = self.focusWidget()
        focused_key = focused.key if isinstance(focused, FieldEdit) else None
        layout = self.fields_layout
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget() if item else None
            if widget is not None:
                widget.deleteLater()
        self.rows = {}
        forms: dict[str, QFormLayout] = {}
        for group in (*GROUPS, OTHER_GROUP):
            if group == OTHER_GROUP and not any(key not in BY_KEY for key in keys):
                continue
            box = QGroupBox(group)
            form = QFormLayout(box)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            forms[group] = form
            layout.addWidget(box)
        for key in keys:
            field = BY_KEY.get(key)
            row = FieldRow(key, self)
            forms[field.group if field else OTHER_GROUP].addRow(field.label if field else key, row)
            self.rows[key] = row
        self._built_keys = keys
        if focused_key in self.rows:
            self.rows[focused_key].edit.setFocus()

    def apply(self, key: str, value: str | None, description: str) -> None:
        """Stage a value for every selected song that can take it.

        ``=other_key`` copies each song's own value of another field instead,
        and ``==`` starts a value that really begins with ``=``: see ``songs.fill``.
        """
        filled = fill(self.records, value)
        if filled.source is not None:
            description = f"Copy {label(filled.source)} to {label(key)}"
            if filled.missing:
                self.message.emit(
                    _left_alone(filled.missing, f"without {filled.source}", len(self.records))
                )
        self._stage(key, filled.values, description)

    def apply_each(
        self,
        key: str,
        values: Sequence[tuple[SongRecord, str | None]],
        description: str,
        why_not: str,
    ) -> None:
        """Stage a value worked out for each selected song, as one step to undo.

        Args:
            key: The field.
            values: Each song and its value. ``None`` leaves that song alone.
            description: What it does, for Undo.
            why_not: What songs left alone lack, such as "without audio".
        """
        left = tuple(record for record, value in values if value is None)
        if left:
            self.message.emit(_left_alone(left, why_not, len(values)))
        self._stage(
            key, [(record, value) for record, value in values if value is not None], description
        )

    def _stage(
        self, key: str, values: Iterable[tuple[SongRecord, str | None]], description: str
    ) -> None:
        changes: list[Change] = []
        for record, new in values:
            old = record.value(key)
            # Clearing a box that showed "Not set" does not add a blank key.
            if record.editable and old != new and not (new == "" and old is None):
                changes.append((record, key, new))
        if changes:
            count = len({id(change[0]) for change in changes})
            text = f"{description} ({count:,} songs)" if count > 1 else description
            self.stage_requested.emit(changes, text)
        elif key in self.rows:
            self.rows[key].update_from(self.records)


def _left_alone(records: Sequence[SongRecord], why: str, total: int) -> str:
    """Says which songs were left alone, and why, such as "without album_track"."""
    count = len(records)
    if count == total:
        return f"No selected song could be changed: all are {why}."
    names = ", ".join(record.title() for record in records[:3])
    more = f" and {count - 3:,} more" if count > 3 else ""
    songs = "song" if count == 1 else "songs"
    return f"{count:,} {songs} {why} were left alone: {names}{more}."


def _rich_title(song: SongRecord) -> str:
    """``Artist - Name`` as HTML, with the tags each has, as in ``SongRecord.title``."""
    artist, name = song.value("artist") or "", song.value("name") or ""
    if song.artist and song.name:
        return f"{rich_html(artist)} - {rich_html(name)}"
    if song.name or song.artist:
        return rich_html(name if song.name else artist)
    return _escape(song.folder.name)


def _preview_start(song: SongRecord | None) -> float:
    """Seconds into the song where its preview starts, from ``preview_start_time``.

    Includes an edit that is not saved yet. Nothing set, or a value that is not a
    number, starts at the beginning.
    """
    if song is None:
        return 0.0
    try:
        return max(float(song.value("preview_start_time") or 0) / 1000, 0.0)
    except ValueError:
        return 0.0


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
