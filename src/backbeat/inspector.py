"""The panel beside the list: images, details and every ``song.ini`` field of the selection."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFocusEvent, QImageReader, QKeyEvent, QPixmap
from PySide6.QtWidgets import (
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from backbeat.fields import BY_KEY, FIELDS, GROUPS, OTHER_GROUP, can_write, label
from backbeat.songs import SongRecord

Change = tuple[SongRecord, str, str | None]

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
        self.remove = QToolButton()
        self.remove.setText("✕")
        self.remove.setAutoRaise(True)
        self.remove.setToolTip(f"Remove {key} from the selected songs")
        self.remove.clicked.connect(self._remove)
        layout.addWidget(self.edit, 1)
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
        self.edit.setProperty("staged", staged)
        self.edit.style().unpolish(self.edit)
        self.edit.style().polish(self.edit)
        tips = [f"song.ini key: {self.key}"]
        if self.hint:
            tips.append(self.hint)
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


class Inspector(QWidget):
    """Shows the selected songs, and stages edits to all of them at once."""

    stage_requested = Signal(list, str)
    add_field_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.records: list[SongRecord] = []
        self.rows: dict[str, FieldRow] = {}
        self._built_keys: list[str] = []
        self._images_shown: tuple[object, ...] = ()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(8, 8, 8, 8)

        self.title = QLabel("No songs selected")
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

        self.details = QLabel()
        self.details.setWordWrap(True)
        self.details.setTextFormat(Qt.TextFormat.RichText)
        self.details.setOpenExternalLinks(False)
        self.details.linkActivated.connect(lambda link: QDesktopServices.openUrl(QUrl(link)))
        self.body.addWidget(self.details)

        self.tracks = QTreeWidget()
        self.tracks.setHeaderLabels(
            ["Instrument", "Difficulty", "Notes", "Peak NPS", "SP", "Avg mult", "Solos"]
        )
        self.tracks.headerItem().setToolTip(4, "Star power phrases")
        self.tracks.headerItem().setToolTip(
            5, "Average multiplier on the best star power path, with Clone Hero's rules"
        )
        self.tracks.setRootIsDecorated(False)
        self.tracks.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.body.addWidget(self.tracks)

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
        self.refresh()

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
                self.tracks.addTopLevelItem(
                    QTreeWidgetItem(
                        [
                            track.instrument,
                            track.difficulty,
                            f"{track.notes:,}",
                            f"{track.peak_nps:g}",
                            str(track.star_power),
                            ""
                            if track.star_power_multiplier is None
                            else f"{track.star_power_multiplier:.3f}x",
                            str(track.solos),
                        ]
                    )
                )
            for column in range(7):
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

    def _show_title(self) -> None:
        records = self.records
        if not records:
            self.title.setText("No songs selected")
        elif len(records) == 1:
            self.title.setText(records[0].title())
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
            art = record.album_art
            layout.addWidget(self._image(art, 220, "Album art", ALBUM_SIZES, "512x512"), 0, 0, 1, 2)
            for number, path in enumerate(record.backgrounds[:4]):
                layout.addWidget(
                    self._image(path, 160, path.name, BACKGROUND_SIZES, "720p, 1080p or 1440p"),
                    1 + number // 2,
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
        """Stage a value for every selected song that can take it."""
        changes: list[Change] = []
        for record in self.records:
            old = record.value(key)
            # Clearing a box that showed "Not set" does not add a blank key.
            if record.editable and old != value and not (value == "" and old is None):
                changes.append((record, key, value))
        if changes:
            count = len({id(change[0]) for change in changes})
            text = f"{description} ({count:,} songs)" if count > 1 else description
            self.stage_requested.emit(changes, text)
        elif key in self.rows:
            self.rows[key].update_from(self.records)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
