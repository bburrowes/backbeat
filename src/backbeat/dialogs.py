"""Dialogs: confirming, reviewing changes, choosing options and listing problems."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from typing import Final, Literal

from chartography.edit import CHOICES, SAFE
from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QImageReader,
    QKeySequence,
    QPixmap,
    QShortcut,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from backbeat.backups import Run
from backbeat.convert import OPUS_RATE, Codec, Target
from backbeat.fields import BY_KEY, FIELDS, GROUPS, OTHER_GROUP, can_write
from backbeat.fields import label as field_label
from backbeat.ignores import IssueKey
from backbeat.jobs import PathDrawing, timestamp
from backbeat.rules import (
    AUDIO_FORMATS,
    DEFAULT,
    OFF,
    OWN_CHECKS,
    OWN_FIXES,
    REQUIRED_SEVERITIES,
    SONG_LENGTH,
    Rules,
    default_fix,
    fix_options,
    fixable,
)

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
    warning: str | None = None,
) -> bool:
    """Ask before doing something that Edit > Undo cannot undo.

    Every action that writes files or throws away edits goes through here, so
    none can skip the question. Written files can only be put back from their
    backup, with File > Revert changes. Cancel is the default, so Enter does not
    confirm by accident.

    Args:
        parent: Window to show the question over.
        title: What is about to happen.
        summary: How much will change.
        confirm: Text of the button that goes ahead.
        backup: Folder that originals will be copied to, or ``None`` if there
            is no copy, as when throwing away unsaved edits.
        warning: Shown in red above the summary, in place of how to undo it.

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
            "This cannot be undone with Edit ▸ Undo. Original files will be copied to:\n"
            f"{backup}\nTo undo it later, use File ▸ Revert changes…"
        )
    if warning is None:
        box.setInformativeText(f"{summary}\n\n{undo}")
    else:
        red = box.palette().brightText().color().name()  # Readable on dark and light.
        details = escape(summary).replace("\n", "<br>")
        box.setInformativeText(
            f'<p style="color: {red}"><b>{escape(warning)}</b></p><p>{details}</p>'
        )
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
    # Changes that can be left out before going ahead: the text, and a key to know it by.
    choices: list[tuple[str, object]] = field(default_factory=list)
    # Lines shown under a heading of their own, below the choices, such as the files.
    groups: list[tuple[str, list[str]]] = field(default_factory=list)


class ReviewDialog(QDialog):
    """Lists every change before anything is written.

    An item's ``choices`` are ticked, and can be unticked to leave them out, one
    at a time or a whole song at once. ``kept`` gives the keys still ticked.
    """

    _KEY = Qt.ItemDataRole.UserRole + 1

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

        self._choosing = any(item.choices for item in items)
        if self._choosing:
            tip = QLabel(
                "Untick anything to leave it out. What changes in each file is worked out "
                "again for what is left ticked."
            )
            tip.setWordWrap(True)
            layout.addWidget(tip)
            self.heading = heading

        tree = QTreeWidget()
        tree.setHeaderHidden(True)
        tree.setUniformRowHeights(True)
        checkable = Qt.ItemFlag.ItemIsUserCheckable
        for item in [*bad, *good]:
            top = QTreeWidgetItem([item.title])
            if item.error is not None:
                top.setForeground(0, QBrush(ERROR_COLOUR))
                top.addChild(QTreeWidgetItem([item.error]))
                top.setExpanded(True)
            if item.choices:
                # Ticking the song ticks all of its changes; a few ticked shows as part.
                # Kept in step by _changed: Qt's own tri-state needs every row to have
                # a box, and the files and headings do not.
                top.setFlags(top.flags() | checkable)
                for text, key in item.choices:
                    child = QTreeWidgetItem([text])
                    child.setFlags(child.flags() | checkable)
                    child.setCheckState(0, Qt.CheckState.Checked)
                    child.setData(0, self._KEY, key)
                    top.addChild(child)
                # A box is only drawn once there is a state to show.
                top.setCheckState(0, Qt.CheckState.Checked)
            for line in item.lines:
                top.addChild(QTreeWidgetItem([line]))
            for heading_text, lines in item.groups:
                if not lines:
                    continue
                group = QTreeWidgetItem([heading_text])
                group.setForeground(0, self.palette().placeholderText())
                # Not a change of its own, so it cannot be ticked, or tick the song.
                group.setFlags(group.flags() & ~checkable)
                for line in lines:
                    group.addChild(QTreeWidgetItem([line]))
                top.addChild(group)
            tree.addTopLevelItem(top)
        if len(items) <= 50:
            tree.expandAll()
        self.tree = tree
        layout.addWidget(tree, 1)
        self._total = len(self.kept())
        self._syncing = False
        tree.itemChanged.connect(self._changed)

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
        self._summary = summary

    def kept(self) -> list[object]:
        """The keys of the choices still ticked, in order."""
        found = []
        for number in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(number)
            assert top is not None
            for index in range(top.childCount()):
                child = top.child(index)
                if child is None:
                    continue
                key = child.data(0, self._KEY)
                if key is not None and child.checkState(0) == Qt.CheckState.Checked:
                    found.append(key)
        return found

    @property
    def everything_kept(self) -> bool:
        """Whether nothing was unticked."""
        return len(self.kept()) == self._total

    def _changed(self, item: QTreeWidgetItem, _column: int) -> None:
        """Keep a song's box and its changes' boxes in step."""
        if self._syncing:
            return
        self._syncing = True
        try:
            parent = item.parent()
            if parent is None:  # A song: tick or untick all of its changes.
                state = item.checkState(0)
                if state != Qt.CheckState.PartiallyChecked:
                    for child in self._choice_items(item):
                        child.setCheckState(0, state)
            elif item.data(0, self._KEY) is not None:  # A change: show it on its song.
                states = {child.checkState(0) for child in self._choice_items(parent)}
                parent.setCheckState(
                    0, states.pop() if len(states) == 1 else Qt.CheckState.PartiallyChecked
                )
        finally:
            self._syncing = False
        self._ticked()

    def _choice_items(self, song: QTreeWidgetItem) -> list[QTreeWidgetItem]:
        children = (song.child(n) for n in range(song.childCount()))
        return [c for c in children if c is not None and c.data(0, self._KEY) is not None]

    def _ticked(self) -> None:
        if not self._choosing:
            return
        kept = len(self.kept())
        self.accept_button.setEnabled(kept > 0)
        if kept == self._total:
            self.heading.setText(self._summary)
        else:
            self.heading.setText(
                f"{kept:,} of {self._total:,} ticked. The files to change are worked out "
                "again when you go ahead."
            )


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


class ConvertAudioDialog(QDialog):
    """Options for converting songs' audio to another format."""

    def __init__(self, parent: QWidget | None, songs: int, start: Target | None = None) -> None:
        super().__init__(parent)
        start = start or Target()
        self.setWindowTitle("Convert audio")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self._form = form
        layout.addLayout(form)
        self.codec = NoWheelComboBox()
        self.codec.addItem("Opus (.opus)", "opus")
        self.codec.addItem("Ogg Vorbis (.ogg)", "vorbis")
        self.codec.setCurrentIndex(max(self.codec.findData(start.codec), 0))
        form.addRow("Format:", self.codec)
        self.bitrate = NoWheelSpinBox()
        self.bitrate.setDecimals(0)
        self.bitrate.setRange(32, 256)
        self.bitrate.setSingleStep(16)
        self.bitrate.setSuffix(" kbps")
        self.bitrate.setValue(start.bitrate // 1000)
        self.bitrate.setToolTip("For the whole file, every channel together")
        form.addRow("Bitrate:", self.bitrate)
        self.quality = NoWheelSpinBox()
        self.quality.setDecimals(0)
        self.quality.setRange(0, 10)
        self.quality.setValue(start.quality)
        self.quality.setToolTip("10 is the best, and the largest files")
        form.addRow("Quality:", self.quality)
        self.rate = QLabel()
        form.addRow("Sample rate:", self.rate)
        self.lossy = QCheckBox("Also convert files that are already lossy, such as MP3")
        self.lossy.setToolTip(
            "Each lossy encoding loses some quality, so these are left alone unless ticked"
        )
        layout.addWidget(self.lossy)
        info = QLabel(
            f"Converts every audio file in {_plural(songs, 'selected song')}, preview and "
            "crowd too. Each file is decoded and encoded once, straight from the original. "
            "Files already in the chosen format are left as they are. A file whose name "
            "changes, such as song.wav to song.opus, replaces the old one, which is kept in "
            "the backup."
        )
        info.setWordWrap(True)
        layout.addWidget(info)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton("Review changes…", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.codec.currentIndexChanged.connect(self._show_options)
        self._show_options()

    def _show_options(self) -> None:
        opus = self.codec.currentData() == "opus"
        self._form.setRowVisible(self.bitrate, opus)
        self._form.setRowVisible(self.quality, not opus)
        self.rate.setText(
            f"{OPUS_RATE:,} Hz, which Opus needs: other rates are resampled once. "
            "Complexity 10, Opus's best."
            if opus
            else "Kept as it is, so nothing is resampled."
        )

    def target(self) -> Target:
        """The format chosen."""
        codec: Codec = "opus" if self.codec.currentData() == "opus" else "vorbis"
        return Target(
            codec,
            bitrate=round(self.bitrate.value()) * 1000,
            quality=round(self.quality.value()),
            convert_lossy=self.lossy.isChecked(),
        )


class ExplicitDialog(QDialog):
    """Options for marking explicit lyrics."""

    def __init__(self, parent: QWidget | None, songs: int) -> None:
        super().__init__(parent)
        self.setWindowTitle("Check explicit lyrics")
        layout = QVBoxLayout(self)
        text = QLabel(
            f"Sets explicit_lyrics = True for the {_plural(songs, 'selected song')} whose "
            "charted lyrics have strong profanity or slurs. Songs without charted lyrics are not "
            "marked, so check those by hand.\n\nThe results are staged, so you can review and undo "
            "them before saving. The list of slurs, from github.com/dsojevic/profanity-list, "
            "is included, so no internet connection is needed."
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


class NoWheelComboBox(QComboBox):
    """A dropdown that the scroll wheel does not change, so scrolling a page of
    them never changes a setting by accident. The wheel scrolls the page instead."""

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802 - Qt's name.
        event.ignore()


class NoWheelSpinBox(QDoubleSpinBox):
    """A number box that the scroll wheel does not change, like ``NoWheelComboBox``."""

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802 - Qt's name.
        event.ignore()


CHECK_OPTIONS: Final = (
    (DEFAULT, "Default"),
    ("Error", "Error"),
    ("Warning", "Warning"),
    ("Info", "Info"),
    (OFF, "Off"),
)
"""How serious a check that is not Bridge's is: its default, a severity, or off."""


class SettingsDialog(QDialog):
    """Backbeat's settings.

    The Fixes page chooses how to fix each kind of mistake that can be fixed, or
    to leave it alone. The Checks page tunes the checks that are not Bridge's:
    the star power multiplier range, and how serious each of the others is.
    """

    def __init__(
        self, parent: QWidget | None, choices: Mapping[str, str], rules: Rules | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.resize(760, 560)
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)
        self.tabs = tabs

        page = QWidget()
        form = QFormLayout(page)
        intro = QLabel(
            "How Fix problems… deals with each kind of mistake. Choose Make no changes to "
            "leave that kind alone."
        )
        intro.setWordWrap(True)
        form.addRow(intro)
        self.boxes: dict[str, QComboBox] = {}
        groups = (
            ("One obvious fix", {**SAFE, **OWN_FIXES}, "Fixed unless you choose otherwise."),
            ("More than one fix", CHOICES, "Left alone until you choose a fix."),
        )
        for heading, codes, note in groups:
            title = QLabel(f"<b>{heading}</b>")
            title.setToolTip(note)
            form.addRow(title)
            for code in sorted(codes, key=lambda c: FIX_NAMES.get(c, c)):
                box = NoWheelComboBox()
                for option, text in fix_options(code).items():
                    box.addItem(text, option)
                box.setCurrentIndex(max(box.findData(choices.get(code, default_fix(code))), 0))
                box.setToolTip(code)
                label = QLabel(FIX_NAMES.get(code, code))
                label.setToolTip(code)
                form.addRow(label, box)
                self.boxes[code] = box
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        tabs.addTab(scroll, "Fixes")
        tabs.addTab(self._checks_page(rules or Rules()), "Checks")
        tabs.addTab(self._required_page(rules or Rules()), "Required fields")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _checks_page(self, rules: Rules) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        intro = QLabel(
            "How serious the checks that are not Bridge's are, for the ❌/⚠️ column and "
            "Check for mistakes. Bridge's own checks always keep Bridge's severity, so "
            "results match it. Info is listed in Check for mistakes but not in the column; "
            "Off hides a check completely."
        )
        intro.setWordWrap(True)
        form.addRow(intro)

        form.addRow(QLabel("<b>Average star power multiplier on Expert</b>"))
        self.multiplier_low = NoWheelSpinBox()
        self.multiplier_high = NoWheelSpinBox()
        for spin, start in (
            (self.multiplier_low, rules.multiplier_low),
            (self.multiplier_high, rules.multiplier_high),
        ):
            spin.setDecimals(2)
            spin.setSingleStep(0.1)
            spin.setSuffix("x")
            spin.setRange(1.0, 10.0)
            spin.setValue(start)
        # The range cannot be turned inside out.
        self.multiplier_low.valueChanged.connect(self.multiplier_high.setMinimum)
        self.multiplier_high.valueChanged.connect(self.multiplier_low.setMaximum)
        self.multiplier_high.setMinimum(self.multiplier_low.value())
        self.multiplier_low.setMaximum(self.multiplier_high.value())
        form.addRow("Flag below", self.multiplier_low)
        form.addRow("Flag above", self.multiplier_high)
        self.multiplier_severity = NoWheelComboBox()
        for value, text in CHECK_OPTIONS[1:]:  # Backbeat's own: there is no other default.
            self.multiplier_severity.addItem(text, value)
        index = self.multiplier_severity.findData(rules.multiplier_severity)
        self.multiplier_severity.setCurrentIndex(max(index, 0))
        form.addRow("Flag as", self.multiplier_severity)

        form.addRow(QLabel("<b>song_length against the audio</b>"))
        self.length_tolerance = NoWheelSpinBox()
        self.length_tolerance.setDecimals(0)
        self.length_tolerance.setRange(0, 60000)
        self.length_tolerance.setSingleStep(100)
        self.length_tolerance.setSuffix(" ms")
        self.length_tolerance.setValue(rules.length_tolerance_ms)
        self.length_tolerance.setToolTip(
            "How far song_length may be from how long the longest audio file lasts"
        )
        form.addRow("Allowed difference", self.length_tolerance)
        self.length_severity = NoWheelComboBox()
        for value, text in CHECK_OPTIONS[1:]:
            self.length_severity.addItem(text, value)
        index = self.length_severity.findData(rules.length_severity)
        self.length_severity.setCurrentIndex(max(index, 0))
        form.addRow("Flag as", self.length_severity)

        form.addRow(QLabel("<b>preview_start_time near the end of the song</b>"))
        self.preview_seconds = NoWheelSpinBox()
        self.preview_seconds.setDecimals(0)
        self.preview_seconds.setRange(1, 600)
        self.preview_seconds.setSuffix(" s")
        self.preview_seconds.setValue(rules.preview_seconds)
        self.preview_seconds.setToolTip(
            "The preview in game ends early if it starts closer than this to the end of the "
            "song. Songs this long or shorter are not flagged."
        )
        form.addRow("Flag if less than", self.preview_seconds)
        self.preview_severity = NoWheelComboBox()
        for value, text in CHECK_OPTIONS[1:]:
            self.preview_severity.addItem(text, value)
        index = self.preview_severity.findData(rules.preview_severity)
        self.preview_severity.setCurrentIndex(max(index, 0))
        form.addRow("Flag as", self.preview_severity)

        form.addRow(QLabel("<b>Audio formats</b>"))
        note = QLabel(
            "Audio files in a format not ticked are flagged, one issue per file. The format "
            "is read from the file itself, so an .ogg file holding Opus counts as Opus."
        )
        note.setWordWrap(True)
        form.addRow(note)
        self.audio_boxes: dict[str, QCheckBox] = {}
        row = QHBoxLayout()
        for codec, name in AUDIO_FORMATS.items():
            tick = QCheckBox(name)
            tick.setChecked(codec in rules.audio_allowed)
            row.addWidget(tick)
            self.audio_boxes[codec] = tick
        row.addStretch(1)
        form.addRow("Allowed", row)
        self.audio_severity = NoWheelComboBox()
        for value, text in CHECK_OPTIONS[1:]:
            self.audio_severity.addItem(text, value)
        index = self.audio_severity.findData(rules.audio_severity)
        self.audio_severity.setCurrentIndex(max(index, 0))
        form.addRow("Flag others as", self.audio_severity)

        form.addRow(QLabel("<b>chartography's own checks</b>"))
        note = QLabel("Default is how chartography reports each one.")
        note.setStyleSheet("color: gray")
        form.addRow(note)
        self.check_boxes: dict[str, QComboBox] = {}
        for code, name in sorted(OWN_CHECKS.items(), key=lambda item: item[1]):
            box = NoWheelComboBox()
            for value, text in CHECK_OPTIONS:
                box.addItem(text, value)
            box.setCurrentIndex(max(box.findData(rules.severities.get(code, DEFAULT)), 0))
            box.setToolTip(code)
            label = QLabel(name)
            label.setToolTip(code)
            form.addRow(label, box)
            self.check_boxes[code] = box
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        return scroll

    def _required_page(self, rules: Rules) -> QWidget:
        """Which ``song.ini`` fields must have a value, and how serious it is when not."""
        page = QWidget()
        form = QFormLayout(page)
        self.required_form = form
        intro = QLabel(
            "Flag songs whose song.ini has no value for a field, or leaves it blank. "
            "Values are checked as they will be saved, so staged edits count."
        )
        intro.setWordWrap(True)
        form.addRow(intro)
        self.required_boxes: dict[str, QComboBox] = {}
        for group in GROUPS:
            form.addRow(QLabel(f"<b>{group}</b>"))
            for known in FIELDS:
                if known.group == group:
                    self._add_required_row(known.key, rules.required.get(known.key))
        form.addRow(QLabel(f"<b>{OTHER_GROUP}</b>"))
        others = [key for key in rules.required if key not in BY_KEY]
        for key in sorted(others):
            self._add_required_row(key, rules.required[key])
        self.other_field = QLineEdit()
        self.other_field.setPlaceholderText("Another song.ini key")
        add = QPushButton("Add")
        add.clicked.connect(self.add_required_field)
        self.other_field.returnPressed.connect(self.add_required_field)
        row = QHBoxLayout()
        row.addWidget(self.other_field, 1)
        row.addWidget(add)
        self._other_row = QWidget()
        self._other_row.setLayout(row)
        form.addRow(self._other_row)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        return scroll

    def _add_required_row(self, key: str, severity: str | None, at: int = -1) -> None:
        box = NoWheelComboBox()
        box.addItem("Not required", "")
        for option in REQUIRED_SEVERITIES:
            box.addItem(option, option)
        box.setCurrentIndex(max(box.findData(severity or ""), 0))
        box.setToolTip(key)
        name = QLabel(key if key not in BY_KEY else f"{field_label(key)}  ({key})")
        name.setToolTip(key)
        self.required_form.insertRow(at, name, box)
        self.required_boxes[key] = box

    def add_required_field(self) -> None:
        """Add the key typed in, as required, if it is a key and not listed yet."""
        key = self.other_field.text().strip().lower()
        if not can_write(key):
            return
        if key not in self.required_boxes:
            # Just above the box to type in, which is the last row.
            self._add_required_row(key, "Warning", self.required_form.rowCount() - 1)
        self.required_boxes[key].setFocus()
        self.other_field.clear()

    def choices(self) -> dict[str, str]:
        """The chosen way to fix each kind."""
        return {code: str(box.currentData()) for code, box in self.boxes.items()}

    def rules(self) -> Rules:
        """The chosen rules for checks that are not Bridge's."""
        return Rules(
            severities={code: str(box.currentData()) for code, box in self.check_boxes.items()},
            multiplier_low=round(self.multiplier_low.value(), 2),
            multiplier_high=round(self.multiplier_high.value(), 2),
            multiplier_severity=str(self.multiplier_severity.currentData()),
            length_tolerance_ms=round(self.length_tolerance.value()),
            length_severity=str(self.length_severity.currentData()),
            preview_seconds=float(round(self.preview_seconds.value())),
            preview_severity=str(self.preview_severity.currentData()),
            audio_allowed=frozenset(c for c, box in self.audio_boxes.items() if box.isChecked()),
            audio_severity=str(self.audio_severity.currentData()),
            required={
                key: str(box.currentData())
                for key, box in self.required_boxes.items()
                if box.currentData()
            },
        )


class RevertDialog(QDialog):
    """Every save that can be undone, newest first. One is chosen to revert."""

    def __init__(self, parent: QWidget | None, runs: Sequence[Run], folder: Path) -> None:
        super().__init__(parent)
        self.setWindowTitle("Revert changes")
        self.resize(800, 480)
        self.runs = list(runs)
        layout = QVBoxLayout(self)
        intro = QLabel(
            f"Each save copies the original files to {folder} first. Reverting puts them back, "
            "except files that have changed again since, which are left alone. Reverting is a "
            "save too, so it can be reverted."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setHeaderLabels(["When", "What", "Files"])
        for run in self.runs:
            item = QTreeWidgetItem(
                [run.time.strftime("%Y-%m-%d %H:%M:%S"), run.title, str(len(run.entries))]
            )
            item.setToolTip(1, "\n".join(str(entry.path) for entry in run.entries[:30]))
            self.tree.addTopLevelItem(item)
        for column in range(3):
            self.tree.resizeColumnToContents(column)
        newest = self.tree.topLevelItem(0)
        if newest is not None:
            self.tree.setCurrentItem(newest)
        layout.addWidget(self.tree, 1)
        if not self.runs:
            layout.addWidget(QLabel("Nothing has been saved yet."))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.revert_button = buttons.addButton("Revert…", QDialogButtonBox.ButtonRole.AcceptRole)
        self.revert_button.setEnabled(bool(self.runs))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.tree.itemDoubleClicked.connect(lambda *_: self.accept())

    def chosen(self) -> Run | None:
        """The save to revert."""
        item = self.tree.currentItem()
        return self.runs[self.tree.indexOfTopLevelItem(item)] if item is not None else None


FIX_NAMES: Final = {
    SONG_LENGTH: "song_length that does not match the audio",
    "invalid-audio": "Audio without the name of a part",
    "empty-star-power": "Star power phrase with no notes",
    "empty-solo-section": "Solo with no notes",
    "empty-flex-lane": "Roll, tremolo or trill lane with no notes",
    "overlapping-phrases": "Phrases that overlap",
    "bad-end-event": "End event in the wrong place",
    "duplicate-note": "The same note twice",
    "orphan-modifier": "Modifier without a note",
    "unfinished-note": "Note that never ends",
    "bad-line": "Line in the chart that cannot be read",
    "bad-sustain-gap": "Note too close to the end of a sustain",
    "overlapping-sustain": "Sustain that overlaps the next note in its lane",
    "baby-sustain": "Sustain too short to hold",
    "extra-value": "Rating for an instrument that is not charted",
    "invalid-chart": "Chart with the wrong file name",
    "invalid-ini": "song.ini with the wrong file name",
    "invalid-metadata": "song.ini without a [song] line",
    "no-metadata": "No song.ini",
    "album-art-size": "Album art of the wrong size",
    "background-size": "Background of the wrong size",
    "uneven-star-power": "Star power differs between difficulties",
    "bad-star-power": "Star power ignored because of multiplier_note",
    "invalid-value": "Bad value in song.ini",
    "unmatched-solo": "Solo start or end without its partner",
    "unknown-event": "Unusable event",
    "unknown-note": "Unknown note type",
    "unknown-phrase": "Unknown phrase type",
    "five-lane-note": "5-lane drum note on a 4-lane kit",
    "broken-note": "Note too close to the one before",
    "bad-ini-line": "Line in song.ini that cannot be read",
    "multiple-chart": "More than one chart",
    "multiple-ini-files": "More than one .ini file",
    "multiple-album-art": "More than one album art file",
    "multiple-audio": "More than one file for an audio stem",
    "multiple-video": "More than one video",
}
"""Names for people of the kinds of mistake that can be fixed."""


class LyricsDialog(QDialog):
    """A song's lyrics, one line for each phrase. The text can be selected and copied."""

    def __init__(self, parent: QWidget | None, title: str, lines: list[str] | str) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Lyrics: {title}")
        self.resize(520, 640)
        layout = QVBoxLayout(self)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        font = self.text.font()
        font.setPointSizeF(font.pointSizeF() * 1.15)
        self.text.setFont(font)
        if isinstance(lines, str):  # Why they could not be read.
            self.text.setPlainText(lines)
        elif not lines:
            self.text.setPlainText("This song has no lyrics.")
        else:
            self.text.setPlainText("\n".join(lines))
        layout.addWidget(self.text, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        copy = buttons.addButton("Copy", QDialogButtonBox.ButtonRole.ActionRole)
        copy.setEnabled(isinstance(lines, list) and bool(lines))
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.text.toPlainText()))
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)


class PathDialog(QDialog):
    """The best star power path for one track: its notation, activations and drawing."""

    def __init__(self, parent: QWidget | None, title: str, drawing: PathDrawing) -> None:
        super().__init__(parent)
        self.drawing = drawing
        self.song_title = title
        part = f"{drawing.difficulty} {drawing.instrument}"
        self.setWindowTitle(f"Star power path: {title} ({part})")
        self.resize(1100, 850)
        layout = QVBoxLayout(self)

        facts = [f"<b>{part}</b>", f"Path: <b>{drawing.notation or 'none'}</b>"]
        score = f"Score: {drawing.score:,}"
        if drawing.solo_bonus:
            score += f" ({drawing.solo_bonus:,} from solos)"
        facts.append(score)
        if drawing.average is not None:
            facts.append(f"Average multiplier: {drawing.average:.3f}x")
        summary = QLabel("&nbsp;&nbsp;·&nbsp;&nbsp;".join(facts))
        summary.setTextFormat(Qt.TextFormat.RichText)
        summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(summary)
        note = QLabel(
            "Clone Hero's rules, hitting every note. The score includes solo bonuses, and the "
            "average multiplier leaves them out, as the game does."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: palette(placeholder-text);")
        layout.addWidget(note)

        drums = any(row.skipped_fills is not None for row in drawing.activations)
        self.activations = QTreeWidget()
        self.activations.setRootIsDecorated(False)
        labels = ["#", "Activate", "Ends", "Phrases", "Overlapped", "Gain"]
        if drums:
            labels.append("Fills skipped")
        self.activations.setHeaderLabels(labels)
        for number, row in enumerate(drawing.activations, start=1):
            values = [
                str(number),
                timestamp(row.start),
                timestamp(row.end),
                str(row.phrases),
                str(row.overlapped),
                f"{row.gain:,}",
            ]
            if drums:
                values.append(str(row.skipped_fills or 0))
            self.activations.addTopLevelItem(QTreeWidgetItem(values))
        if drawing.unused_phrases:
            unused = f"{_plural(drawing.unused_phrases, 'phrase')} unused at the end"
            self.activations.addTopLevelItem(QTreeWidgetItem(["", unused]))
        for column in range(len(labels)):
            self.activations.resizeColumnToContents(column)
        rows = min(self.activations.topLevelItemCount(), 8)
        self.activations.setFixedHeight(
            self.activations.header().sizeHint().height()
            + rows * max(self.activations.sizeHintForRow(0), 1)
            + 6
        )
        layout.addWidget(self.activations)

        pages = QWidget()
        stack = QVBoxLayout(pages)
        stack.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        for data in drawing.pages:
            image = QPixmap()
            image.loadFromData(data, "PNG")
            page = QLabel()
            page.setPixmap(image)
            stack.addWidget(page)
        scroll = QScrollArea()
        scroll.setWidget(pages)
        scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(scroll, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        save = buttons.addButton("Save images…", QDialogButtonBox.ButtonRole.ActionRole)
        save.setEnabled(bool(drawing.pages))
        save.clicked.connect(self._save)
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)

    def page_names(self, folder: Path) -> list[Path]:
        """Where each page is saved in a folder."""
        safe = "".join("_" if c in '<>:"/\\|?*' else c for c in self.song_title).strip()
        part = f"{self.drawing.difficulty} {self.drawing.instrument}"
        count = len(self.drawing.pages)
        return [
            folder / (f"{safe} - {part}" + (f" - {n}" if count > 1 else "") + ".png")
            for n in range(1, count + 1)
        ]

    def _save(self) -> None:
        name = QFileDialog.getExistingDirectory(self, "Save the path's images in")
        if name:
            self.save_to(Path(name))

    def save_to(self, folder: Path) -> bool:
        """Write the pages as PNG files, asking first if that replaces any."""
        names = self.page_names(folder)
        existing = [path for path in names if path.exists()]
        if existing:
            summary = f"{_plural(len(existing), 'file')} in {folder} will be replaced."
            title = "Replace existing images?"
            if not confirm_irreversible(self, title, summary, confirm="Replace", backup=None):
                return False
        for path, data in zip(names, self.drawing.pages, strict=True):
            path.write_bytes(data)
        return True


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
    time: str = ""  # Where in the song, such as 1:05.250, for problems in the chart.
    section: str = ""
    problem: object = None  # The jobs.Problem, to fix it.
    ignored: bool = False  # The person chose to ignore it in this song.

    @property
    def key(self) -> IssueKey:
        """What the issue is known by, to ignore it: its code, source and tick."""
        tick = getattr(self.problem, "tick", None)
        return (self.code, self.source, tick if isinstance(tick, int) else None)


def fix_label(code: str, choices: Mapping[str, str]) -> str:
    """Whether a kind of mistake would be fixed, in a few words.

    >>> fix_label("empty-star-power", {})
    'Yes'
    >>> fix_label("empty-star-power", {"empty-star-power": "ignore"})
    'Ignored in Settings'
    >>> fix_label("broken-note", {}), fix_label("no-sections", {})
    ('Ignored in Settings', 'No')
    """
    if code not in SAFE and code not in CHOICES and code not in OWN_FIXES:
        return "No"
    if not fixable(code, choices):
        return "Ignored in Settings"
    return "Yes, as set in Settings" if code in CHOICES else "Yes"


class ProblemsDialog(QDialog):
    """Mistakes found in songs. Double-click one to select its song.

    Problems can be selected, several at once, and fixed from the right-click
    menu or the Fix button. Selecting a song selects all of its problems.
    """

    song_chosen = Signal(object)
    fix_requested = Signal(list)  # The ProblemRows to fix.
    ignore_requested = Signal(list, bool)  # ProblemRows, and whether to ignore or stop.
    rescan_requested = Signal(list)  # The songs to read and check again.

    _ORDER: Final = {"Error": 0, "Warning": 1, "Info": 2}
    _ROW: Final = Qt.ItemDataRole.UserRole + 1  # Which of self.rows an item is.

    def __init__(
        self, parent: QWidget | None, choices: Callable[[], Mapping[str, str]] | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Mistakes found")
        self.resize(1000, 600)
        self.rows: list[ProblemRow] = []
        self._choices = choices or dict
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.summary = QLabel("Checking…")
        self.level = QComboBox()
        self.level.addItem("Errors, warnings and info", 2)
        self.level.addItem("Errors and warnings", 1)
        self.level.addItem("Errors only", 0)
        self.level.currentIndexChanged.connect(self._fill)
        self.show_ignored = QCheckBox("Show ignored")
        self.show_ignored.setChecked(True)
        self.show_ignored.setToolTip(
            "Issues you chose to ignore, greyed out. Right-click one to stop ignoring it"
        )
        self.show_ignored.toggled.connect(self._fill)
        top.addWidget(self.summary, 1)
        top.addWidget(self.show_ignored)
        top.addWidget(self.level)
        layout.addLayout(top)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Song / problem", "Time", "Severity", "Code", "File", "Fix"])
        self.tree.headerItem().setToolTip(
            1, "Where in the song the problem is, in minutes and seconds, for problems in the chart"
        )
        self.tree.headerItem().setToolTip(
            5, "Whether Backbeat can fix it. Choose how to fix some kinds in Settings"
        )
        # Every column can be dragged wider, so long messages can be read. Double-click a
        # column's edge to fit it to its text, and scroll sideways past the window's edge.
        header = self.tree.header()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        for column, width in enumerate((500, 80, 70, 170, 110, 150)):
            header.resizeSection(column, width)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        self.tree.itemDoubleClicked.connect(self._chosen)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.tree.itemSelectionChanged.connect(self._show_fix_button)
        layout.addWidget(self.tree, 1)
        # Ctrl+A selects every problem shown, wherever the focus is in this window.
        select_all = QShortcut(QKeySequence(QKeySequence.StandardKey.SelectAll), self)
        select_all.setContext(Qt.ShortcutContext.WindowShortcut)
        select_all.activated.connect(self.select_all)
        bottom = QHBoxLayout()
        self.rescan_button = QPushButton("Rescan listed songs")
        self.rescan_button.setToolTip(
            "Read the songs again, after a change outside Backbeat, and check them again now. "
            "Their star power is worked out again too"
        )
        self.rescan_button.clicked.connect(self._ask_to_rescan)
        bottom.addWidget(self.rescan_button)
        bottom.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.fix_button = buttons.addButton("Fix selected…", QDialogButtonBox.ButtonRole.ActionRole)
        self.fix_button.setToolTip("Fix the selected problems that Backbeat can fix")
        self.fix_button.clicked.connect(self._ask_to_fix)
        buttons.rejected.connect(self.close)
        bottom.addWidget(buttons)
        layout.addLayout(bottom)
        self.songs_checked = 0
        self._show_fix_button()

    # --- Fixing

    def select_all(self) -> None:
        """Select every problem shown, ready to fix, as Ctrl+A does."""
        self.tree.setFocus()
        self.tree.selectAll()

    def selected_rows(self) -> list[ProblemRow]:
        """The selected problems. A selected song counts as all of its problems shown."""
        indexes: dict[int, None] = {}
        for item in self.tree.selectedItems():
            children = [item.child(n) for n in range(item.childCount())] or [item]
            for child in children:
                number = child.data(0, self._ROW) if child is not None else None
                if number is not None:
                    indexes[number] = None
        return [self.rows[number] for number in indexes]

    def fixable_rows(self) -> list[ProblemRow]:
        """The selected problems that would be fixed."""
        choices = self._choices()
        return [
            row for row in self.selected_rows() if not row.ignored and fixable(row.code, choices)
        ]

    def replace(self, song: object, rows: Sequence[ProblemRow]) -> None:
        """Show a song's problems again, after it was fixed."""
        self.rows = [row for row in self.rows if row.song is not song] + list(rows)
        self._fill()

    def rescan_songs(self) -> list[object]:
        """The songs the Rescan button reads again: those selected, or else every one listed."""
        items: list[QTreeWidgetItem | None] = list(self.tree.selectedItems()) or [
            self.tree.topLevelItem(n) for n in range(self.tree.topLevelItemCount())
        ]
        songs: dict[int, object] = {}
        for item in items:
            song = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
            if song is not None:
                songs.setdefault(id(song), song)
        return list(songs.values())

    def _show_fix_button(self) -> None:
        count = len(self.fixable_rows())
        self.fix_button.setEnabled(bool(count))
        self.fix_button.setText(f"Fix {_plural(count, 'problem')}…" if count else "Fix selected…")
        songs = len(self.rescan_songs())
        if self.tree.selectedItems():
            self.rescan_button.setText("Rescan song" if songs == 1 else f"Rescan {songs:,} songs")
        else:
            self.rescan_button.setText("Rescan listed songs")
        self.rescan_button.setEnabled(bool(songs))

    def _ask_to_rescan(self) -> None:
        songs = self.rescan_songs()
        if songs:
            self.rescan_requested.emit(songs)

    def _ask_to_fix(self) -> None:
        rows = self.fixable_rows()
        if rows:
            self.fix_requested.emit(rows)

    def _menu(self, point: QPoint) -> None:
        self.selection_menu().exec(self.tree.viewport().mapToGlobal(point))

    def selection_menu(self) -> QMenu:
        """The right-click menu for the selected problems: fixing and ignoring them."""
        menu = QMenu(self)
        rows = self.fixable_rows()
        action = menu.addAction(
            f"Fix {_plural(len(rows), 'selected problem')}…" if rows else "Fix selected problems…"
        )
        action.setEnabled(bool(rows))
        action.triggered.connect(self._ask_to_fix)
        selected = self.selected_rows()
        if selected and not rows:
            menu.addAction(
                "None of these can be fixed, or they are ignored in Settings"
            ).setEnabled(False)
        # Ignoring: for issues that will stay as they are, so they stop being counted.
        shown = [row for row in selected if not row.ignored]
        hidden = [row for row in selected if row.ignored]
        if shown or hidden:
            menu.addSeparator()
        if shown:
            text = "Ignore this issue" if len(shown) == 1 else f"Ignore {len(shown):,} issues"
            ignore = menu.addAction(text)
            ignore.setToolTip("Stop counting it for this song. It is kept between runs")
            ignore.triggered.connect(lambda: self.ignore_requested.emit(shown, True))
        if hidden:
            text = (
                "Stop ignoring this issue"
                if len(hidden) == 1
                else f"Stop ignoring {len(hidden):,} issues"
            )
            menu.addAction(text).triggered.connect(
                lambda: self.ignore_requested.emit(hidden, False)
            )
        return menu

    def add(self, rows: Sequence[ProblemRow]) -> None:
        """Add problems as they are found."""
        self.rows.extend(rows)
        self._fill()

    def finish(self, songs: int) -> None:
        """Say that checking is over."""
        self.songs_checked = songs
        bad = len({id(row.song) for row in self.rows if not row.ignored})
        self.summary.setText(
            f"Checked {_plural(songs, 'song')}: {_plural(bad, 'song')} with problems."
        )

    def _fill(self) -> None:
        limit = self.level.currentData()
        choices = self._choices()
        self.tree.clear()
        songs: dict[int, QTreeWidgetItem] = {}
        for number, row in enumerate(self.rows):
            if self._ORDER.get(row.severity, 2) > limit:
                continue
            if row.ignored and not self.show_ignored.isChecked():
                continue
            top = songs.get(id(row.song))
            if top is None:
                top = QTreeWidgetItem([row.title])
                top.setData(0, Qt.ItemDataRole.UserRole, row.song)
                songs[id(row.song)] = top
                self.tree.addTopLevelItem(top)
            fix = "" if row.ignored else fix_label(row.code, choices)
            severity = "Ignored" if row.ignored else row.severity
            child = QTreeWidgetItem([row.message, row.time, severity, row.code, row.source, fix])
            child.setData(0, Qt.ItemDataRole.UserRole, row.song)
            child.setData(0, self._ROW, number)
            option = choices.get(row.code, default_fix(row.code))
            child.setToolTip(
                5, fix_options(row.code).get(option, "Backbeat cannot fix this; it needs a person")
            )
            child.setToolTip(0, row.message)  # The whole message, however narrow the column.
            child.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if row.section:
                child.setToolTip(1, f"In {row.section}")
            if row.ignored:  # Greyed out, and not counted.
                grey = self.palette().placeholderText()
                for column in range(6):
                    child.setForeground(column, grey)
                child.setToolTip(2, f"A {row.severity.lower()} you chose to ignore in this song")
            elif row.severity == "Error":
                child.setForeground(2, QBrush(ERROR_COLOUR))
            elif row.severity == "Warning":
                child.setForeground(2, QBrush(WARNING_COLOUR))
            top.addChild(child)
        if len(songs) <= 30:
            self.tree.expandAll()
        self._show_fix_button()

    def _chosen(self, item: QTreeWidgetItem, _column: int) -> None:
        song = item.data(0, Qt.ItemDataRole.UserRole)
        if song is not None:
            self.song_chosen.emit(song)
