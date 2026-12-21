"""Dialogs: confirming, reviewing changes, choosing options and listing problems."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QImageReader, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from backbeat.fields import can_write

RELEASED_WARNING: Final = (
    "Only edit charts you are preparing for release. Clone Hero and YARG treat an edited copy "
    "of a released chart as a different song, with its own leaderboard."
)
WARNING_COLOUR: Final = QColor(255, 176, 32)
ERROR_COLOUR: Final = QColor(240, 80, 80)


# --- Confirming


def _plural(count: int, word: str, plural: str | None = None) -> str:
    return f"{count:,} {word if count == 1 else plural or word + 's'}"


def files_summary(songs: int, changed: int, created: int) -> str:
    """Describe how many files a change writes.

    >>> files_summary(3, 4, 1)
    '4 files will be changed and 1 file created, in 3 songs.'
    """
    parts = []
    if changed:
        parts.append(f"{_plural(changed, 'file')} will be changed")
    if created:
        parts.append(
            f"{_plural(created, 'file')} created"
            if changed
            else f"{_plural(created, 'file')} will be created"
        )
    return f"{' and '.join(parts) or 'No files will be changed'}, in {_plural(songs, 'song')}."


def confirm_irreversible(
    parent: QWidget | None,
    title: str,
    summary: str,
    *,
    confirm: str,
    backup: Path | None,
) -> bool:
    """Ask before doing something that Backbeat cannot undo.

    Every action that writes files or throws away edits goes through here, so
    none can skip the question. Cancel is the default, so Enter does not
    confirm by accident.

    Args:
        parent: Window to show the question over.
        title: What is about to happen.
        summary: How much will change.
        confirm: Text of the button that goes ahead.
        backup: Folder that originals will be copied to, or ``None`` if there
            is no copy, as when throwing away unsaved edits.

    Returns:
        Whether to go ahead.
    """
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle(title)
    box.setText(f"<b>{title}</b>")
    if backup is None:
        undo = "This cannot be undone, and there is no backup."
    else:
        undo = (
            "This cannot be undone in Backbeat. Original files will be copied to:\n"
            f"{backup}\nso they can be restored by hand."
        )
    box.setInformativeText(f"{summary}\n\n{undo}")
    go = box.addButton(confirm, QMessageBox.ButtonRole.DestructiveRole)
    cancel = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    return _run(box) is go


def _run(box: QMessageBox) -> object:
    """Show a question and give the button pressed. Tests replace this."""
    box.exec()
    return box.clickedButton()


# --- Reviewing changes


@dataclass(slots=True)
class ReviewItem:
    """What would change in one song."""

    title: str
    lines: list[str] = field(default_factory=list)
    error: str | None = None
    files: int = 0
    created: int = 0


class ReviewDialog(QDialog):
    """Lists every change before anything is written."""

    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        items: Sequence[ReviewItem],
        *,
        accept: str = "Save…",
        note: str = RELEASED_WARNING,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(760, 560)
        layout = QVBoxLayout(self)

        good = [item for item in items if item.error is None and item.files]
        bad = [item for item in items if item.error is not None]
        self.songs = len(good)
        self.files = sum(item.files - item.created for item in good)
        self.created = sum(item.created for item in good)
        summary = files_summary(self.songs, self.files, self.created)
        if bad:
            summary += (
                f" {_plural(len(bad), 'song')} cannot be changed, and will be left as they are."
            )
        heading = QLabel(summary)
        heading.setWordWrap(True)
        layout.addWidget(heading)

        tree = QTreeWidget()
        tree.setHeaderHidden(True)
        tree.setUniformRowHeights(True)
        for item in [*bad, *good]:
            top = QTreeWidgetItem([item.title])
            if item.error is not None:
                top.setForeground(0, QBrush(ERROR_COLOUR))
                top.addChild(QTreeWidgetItem([item.error]))
                top.setExpanded(True)
            for line in item.lines:
                top.addChild(QTreeWidgetItem([line]))
            tree.addTopLevelItem(top)
        if len(items) <= 50:
            tree.expandAll()
        self.tree = tree
        layout.addWidget(tree, 1)

        if note:
            warning = QLabel(note)
            warning.setWordWrap(True)
            warning.setStyleSheet(f"color: {WARNING_COLOUR.name()};")
            layout.addWidget(warning)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.accept_button = buttons.addButton(accept, QDialogButtonBox.ButtonRole.AcceptRole)
        self.accept_button.setEnabled(bool(good))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


# --- Options


Fit = Literal["crop", "pad", "stretch"]
_FITS: Final = (
    ("crop", "Crop: fill the size and cut off what sticks out"),
    ("pad", "Pad: show the whole picture with black bars"),
    ("stretch", "Stretch: fill the size and distort the picture"),
)


class ImageDialog(QDialog):
    """Options for resizing or replacing images."""

    def __init__(
        self, parent: QWidget | None, *, replace: Literal["album", "background"] | None
    ) -> None:
        super().__init__(parent)
        self.kind = replace
        self.source: Path | None = None
        what = {"album": "album art", "background": "background"}.get(replace or "", "")
        self.setWindowTitle(f"Replace {what}" if replace else "Resize images")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)

        if replace:
            row = QHBoxLayout()
            self.path_edit = QLineEdit()
            self.path_edit.setReadOnly(True)
            self.path_edit.setPlaceholderText("Choose a picture")
            browse = QPushButton("Browse…")
            browse.clicked.connect(self._browse)
            row.addWidget(self.path_edit, 1)
            row.addWidget(browse)
            form.addRow("Picture:", row)
            self.preview = QLabel()
            self.preview.setFixedHeight(160)
            self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
            form.addRow("", self.preview)
            size = (
                "512x512"
                if replace == "album"
                else "720p, 1080p or 1440p, whichever needs no enlarging"
            )
            text = (
                f"The picture becomes {size}. Existing {what} files keep their name and format. "
                f"Songs without one get a new file."
            )
            if replace == "background":
                text += " Numbered backgrounds such as background2.jpg are left alone."
        else:
            text = (
                "Album art becomes 512x512, unless it is 500x500. Backgrounds become the "
                "largest of 720p, 1080p and 1440p that needs no enlarging. Images that already "
                "have a size games accept are left alone."
            )
        self.fit = QComboBox()
        for value, description in _FITS:
            self.fit.addItem(description, value)
        form.addRow("Wrong shape:", self.fit)
        info = QLabel(text)
        info.setWordWrap(True)
        layout.addWidget(info)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.ok = buttons.addButton("Review changes…", QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok.setEnabled(not replace)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @property
    def fit_value(self) -> Fit:
        """The chosen fit."""
        value: Fit = self.fit.currentData()
        return value

    def set_source(self, path: Path) -> None:
        """Use this picture."""
        self.source = path
        self.path_edit.setText(str(path))
        reader = QImageReader(str(path))
        size = reader.size()
        if size.isValid() and size.width() > 0:
            reader.setScaledSize(size.scaled(240, 160, Qt.AspectRatioMode.KeepAspectRatio))
        image = reader.read()
        if image.isNull():
            self.preview.setText("This picture could not be read")
            self.ok.setEnabled(False)
            return
        self.preview.setPixmap(QPixmap.fromImage(image))
        self.preview.setToolTip(f"{size.width()}x{size.height()}")
        self.ok.setEnabled(True)

    def _browse(self) -> None:
        name, _ = QFileDialog.getOpenFileName(
            self, "Choose a picture", "", "Images (*.png *.jpg *.jpeg *.bmp *.gif *.webp)"
        )
        if name:
            self.set_source(Path(name))


class ExplicitDialog(QDialog):
    """Options for marking explicit lyrics."""

    def __init__(self, parent: QWidget | None, songs: int) -> None:
        super().__init__(parent)
        self.setWindowTitle("Mark explicit lyrics")
        layout = QVBoxLayout(self)
        text = QLabel(
            f"Sets explicit_lyrics = True for the {_plural(songs, 'selected song')} whose "
            "charted lyrics have strong profanity or slurs. Songs without charted lyrics are not "
            "marked, so check those by hand.\n\nThe results are staged, so you can review and undo "
            "them before saving. The first time, a list of slurs is downloaded from "
            "github.com/dsojevic/profanity-list."
        )
        text.setWordWrap(True)
        layout.addWidget(text)
        self.mark_clean = QCheckBox("Also set explicit_lyrics = False for songs with clean lyrics")
        self.overwrite = QCheckBox("Replace values that are already set")
        layout.addWidget(self.mark_clean)
        layout.addWidget(self.overwrite)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class AddFieldDialog(QDialog):
    """Asks for a new ``song.ini`` key and its value."""

    def __init__(self, parent: QWidget | None, songs: int) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add field")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.key = QLineEdit()
        self.key.setPlaceholderText("for example: loading_phrase")
        self.value = QLineEdit()
        form.addRow("Key:", self.key)
        form.addRow("Value:", self.value)
        layout.addLayout(form)
        layout.addWidget(QLabel(f"Applies to {_plural(songs, 'selected song')}."))
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setEnabled(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.key.textChanged.connect(lambda text: self.ok.setEnabled(can_write(text.strip())))


# --- Problems


@dataclass(frozen=True, slots=True)
class ProblemRow:
    """One problem, for ``ProblemsDialog``."""

    song: object
    title: str
    severity: str
    code: str
    message: str
    source: str


class ProblemsDialog(QDialog):
    """Mistakes found in songs. Double-click one to select its song."""

    song_chosen = Signal(object)

    _ORDER: Final = {"Error": 0, "Warning": 1, "Info": 2}

    def __init__(self, parent: QWidget | None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Mistakes found")
        self.resize(900, 600)
        self.rows: list[ProblemRow] = []
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.summary = QLabel("Checking…")
        self.level = QComboBox()
        self.level.addItem("Errors, warnings and info", 2)
        self.level.addItem("Errors and warnings", 1)
        self.level.addItem("Errors only", 0)
        self.level.currentIndexChanged.connect(self._fill)
        top.addWidget(self.summary, 1)
        top.addWidget(self.level)
        layout.addLayout(top)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Song / problem", "Severity", "Code", "File"])
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.itemDoubleClicked.connect(self._chosen)
        layout.addWidget(self.tree, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)

    def add(self, rows: Sequence[ProblemRow]) -> None:
        """Add problems as they are found."""
        self.rows.extend(rows)
        self._fill()

    def finish(self, songs: int) -> None:
        """Say that checking is over."""
        bad = len({id(row.song) for row in self.rows})
        self.summary.setText(
            f"Checked {_plural(songs, 'song')}: {_plural(bad, 'song')} with problems."
        )

    def _fill(self) -> None:
        limit = self.level.currentData()
        self.tree.clear()
        songs: dict[int, QTreeWidgetItem] = {}
        for row in self.rows:
            if self._ORDER.get(row.severity, 2) > limit:
                continue
            top = songs.get(id(row.song))
            if top is None:
                top = QTreeWidgetItem([row.title])
                top.setData(0, Qt.ItemDataRole.UserRole, row.song)
                songs[id(row.song)] = top
                self.tree.addTopLevelItem(top)
            child = QTreeWidgetItem([row.message, row.severity, row.code, row.source])
            child.setData(0, Qt.ItemDataRole.UserRole, row.song)
            if row.severity == "Error":
                child.setForeground(1, QBrush(ERROR_COLOUR))
            elif row.severity == "Warning":
                child.setForeground(1, QBrush(WARNING_COLOUR))
            top.addChild(child)
        if len(songs) <= 30:
            self.tree.expandAll()

    def _chosen(self, item: QTreeWidgetItem, _column: int) -> None:
        song = item.data(0, Qt.ItemDataRole.UserRole)
        if song is not None:
            self.song_chosen.emit(song)
