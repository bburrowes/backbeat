"""The main window: the song list, the inspector, menus and background work."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, Literal

from chartography.edit import (
    CHOICES,
    SAFE,
    FileEdit,
    edit_ini,
    replace_image,
    resize_images,
)
from chartography.library import scan
from PySide6.QtCore import (
    QByteArray,
    QItemSelection,
    QItemSelectionModel,
    QLocale,
    QPoint,
    QSettings,
    QSize,
    Qt,
    QTimer,
    QUrl,
)
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QIcon,
    QKeySequence,
    QUndoCommand,
    QUndoStack,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QSplitter,
    QTableView,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from backbeat import backups, jobs, paths
from backbeat.audio import (
    SYSTEM_DEFAULT,
    StreamFactory,
    audio_formats,
    length,
    output_devices,
    song_audio,
    sound_card,
)
from backbeat.backups import Entry
from backbeat.cache import MultiplierCache
from backbeat.convert import Converted, ConvertJob, Target
from backbeat.dialogs import (
    RELEASED_WARNING,
    AddFieldDialog,
    ConvertAudioDialog,
    ExplicitDialog,
    ImageDialog,
    LyricsDialog,
    PathDialog,
    ProblemRow,
    ProblemsDialog,
    RevertDialog,
    ReviewDialog,
    ReviewItem,
    SettingsDialog,
    confirm_irreversible,
    files_summary,
)
from backbeat.fields import label
from backbeat.ignores import IgnoreList
from backbeat.inspector import Change, Inspector
from backbeat.paths import data_folder
from backbeat.player import DEFAULT_VOLUME
from backbeat.rules import (
    AUDIO_FORMATS,
    DEFAULT,
    OWN_CHECKS,
    OWN_FIXES,
    REQUIRED_SEVERITIES,
    Rules,
    default_fix,
)
from backbeat.songs import SongRecord, fill, read_record
from backbeat.stats_window import StatsDialog
from backbeat.table import (
    COLUMN_IDS,
    COLUMNS,
    MULTIPLIER_COLUMNS,
    RECORD_ROLE,
    THUMB,
    TRACK_STAT_COLUMNS,
    RichTextDelegate,
    SongModel,
    SongProxy,
    Thumbnails,
    column_name,
)
from backbeat.tags import StripJob, Stripped
from backbeat.theme import apply_theme
from backbeat.workers import Worker

ANALYSIS_COLUMNS = {"instruments", "length", "problems", *TRACK_STAT_COLUMNS}
FIXED_COLUMNS = ("problems", "art")  # Their width never changes.
COLUMN_LAYOUT = "window/column_layout"  # Where the columns' layout is saved.
FixItem = tuple[Path, tuple[jobs.Problem, ...]]  # A song folder and the problems to fix in it.
APP_ICON = Path(__file__).parent / "icons" / "backbeat.png"
CREATOR = 'Bryan "python" Burrowes'
CREDITS = "Bass drum icon by Magnific. Difficulty icons from Clone Hero."
LICENCE = "MIT License. The icons belong to their makers and are not covered by it."


def app_icon() -> QIcon:
    """Backbeat's icon, for its windows and the taskbar."""
    return QIcon(str(APP_ICON))


def default_backup_folder() -> Path:
    """Where originals are copied before they are changed."""
    return data_folder() / "backups"


def multiplier_workers() -> int:
    """Processes for working out multipliers: half the computer, so it stays usable."""
    return max(1, (os.cpu_count() or 2) // 2)


class StageCommand(QUndoCommand):
    """Staged edits to any number of songs, undone in one step."""

    def __init__(self, window: MainWindow, changes: Sequence[Change], text: str) -> None:
        super().__init__(text)
        self._window = window
        self._changes = [(record, key.lower(), value) for record, key, value in changes]
        self._before = [(record, key, record.staged_state(key)) for record, key, _ in self._changes]
        self._records = list({id(record): record for record, _, _ in self._changes}.values())

    def redo(self) -> None:
        for record, key, value in self._changes:
            record.stage(key, value)
        self._window.songs_changed(self._records)

    def undo(self) -> None:
        for record, key, state in reversed(self._before):
            record.restore(key, state)
        self._window.songs_changed(self._records)


class MainWindow(QMainWindow):
    """Backbeat's window."""

    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        self.setWindowIcon(app_icon())
        self.settings = settings or paths.settings()  # Beside the program, if portable.
        self.rules = self.read_rules()  # How much checks that are not Bridge's count.
        # Issues chosen to be ignored, song by song.
        default_ignores = data_folder() / "ignored.json"
        self.ignores = IgnoreList(Path(str(self.settings.value("ignores/file", default_ignores))))
        self.root: Path | None = None
        self.auto_analyse = True
        self._task: Worker | None = None
        self._analysis: Worker | None = None
        self._problems: ProblemsDialog | None = None
        # Each song the errors window checked, by id, with its result.
        self._checked: dict[int, tuple[SongRecord, Any]] = {}
        self._backup_folders: set[Path] = set()  # Given out, so none is given twice.
        # One process, kept for later requests, so each one does not wait for it to start.
        self._multiplier_pool: ProcessPoolExecutor | None = None
        self._multiplier_workers: list[Worker] = []  # Drawing paths.
        # Every song's multipliers, worked out in the background after a scan.
        self._multipliers: Worker | None = None
        self._multiplier_feed: jobs.Feed[Path] | None = None
        self._multiplier_records: dict[Path, SongRecord] = {}
        self._multiplier_settings: dict[Path, dict[str, str]] = {}  # song.ini, by chart.
        self._multiplier_fresh: set[Path] = set()  # Worked out again, not taken from the cache.
        self._multiplier_count = self._multiplier_total = 0
        self._lyric_workers: list[Worker] = []
        self._lyrics_dialogs: list[LyricsDialog] = []  # Kept, so they are not deleted.
        self._path_dialogs: list[PathDialog] = []
        self._stats_dialogs: list[StatsDialog] = []
        self.undo_stack = QUndoStack(self)
        self.undo_stack.cleanChanged.connect(lambda _clean: self.update_status())

        self.thumbnails = Thumbnails()
        self.model = SongModel(self.thumbnails, self)
        self.model.edit_requested.connect(self.edit_cell)
        self.proxy = SongProxy(self)
        self.proxy.setSourceModel(self.model)

        self._build_list()
        self.inspector = Inspector(audio_stream=self.audio_stream)
        self.inspector.audio.set_volume(
            int(str(self.settings.value("audio/volume", DEFAULT_VOLUME)))
        )
        self.inspector.audio.volume_changed.connect(
            lambda percent: self.settings.setValue("audio/volume", percent)
        )
        self.inspector.stage_requested.connect(self.stage)
        self.inspector.message.connect(lambda text: self.statusBar().showMessage(text, 10000))
        self.inspector.add_field_requested.connect(self.add_field)
        self.inspector.path_requested.connect(self.draw_path)
        self.inspector.lyrics_requested.connect(self.show_lyrics)
        self.inspector.stats_requested.connect(self.show_stats)
        self.inspector.errors_requested.connect(lambda record: self.check_songs([record]))
        self.inspector.setMinimumWidth(320)

        self.splitter = QSplitter()
        self.splitter.addWidget(self._list_panel)
        self.splitter.addWidget(self.inspector)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([1000, 420])
        self.setCentralWidget(self.splitter)

        self._build_status()
        self._build_actions()
        self._build_menus()
        self.setAcceptDrops(True)
        self.resize(1500, 900)
        self._restore()
        self.update_status()

    # --- Building

    def _build_list(self) -> None:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(6, 6, 0, 0)
        top = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(
            "Search name, artist, album, genre, charter, instrument…  (Ctrl+F)"
        )
        self.search.setClearButtonEnabled(True)
        self._search_timer = QTimer(self, singleShot=True, interval=150)
        self.search.textChanged.connect(self._search_timer.start)
        self._search_timer.timeout.connect(self._apply_search)
        top.addWidget(self.search, 1)
        layout.addLayout(top)

        table = QTableView()
        table.setModel(self.proxy)
        table.setItemDelegate(RichTextDelegate(table))  # Colours and italics in metadata.
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        table.setAlternatingRowColors(True)
        table.setWordWrap(False)
        table.setShowGrid(False)
        table.setIconSize(QSize(THUMB, THUMB))
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(THUMB + 6)
        header = table.horizontalHeader()
        header.setSectionsMovable(True)
        header.setHighlightSections(False)
        header.setStretchLastSection(True)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._column_menu)
        for number, column in enumerate(COLUMNS):
            header.resizeSection(number, column.width)
            header.setSectionHidden(number, not column.visible)
        for fixed in FIXED_COLUMNS:
            header.setSectionResizeMode(COLUMN_IDS[fixed], QHeaderView.ResizeMode.Fixed)
        header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        table.setSortingEnabled(True)
        # A third click on a column goes back to folder order: ascending, descending, none.
        self._sort_before: tuple[int, Qt.SortOrder] = (-1, Qt.SortOrder.AscendingOrder)
        header.sectionPressed.connect(self._remember_sort)
        header.sectionClicked.connect(self._cycle_sort)
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(self._song_menu)
        self._selection_timer = QTimer(self, singleShot=True, interval=40)
        self._selection_timer.timeout.connect(self._selection_changed)
        table.selectionModel().selectionChanged.connect(lambda *_: self._selection_timer.start())
        self.table = table
        layout.addWidget(table, 1)
        self._list_panel = panel

    def _build_status(self) -> None:
        bar = self.statusBar()
        self.status_label = QLabel()
        bar.addWidget(self.status_label, 1)
        self.analysis_label = QLabel()
        bar.addPermanentWidget(self.analysis_label)
        # Checking every song for mistakes and reading its notes, after a scan.
        self.analysis_progress = QProgressBar()
        self.analysis_progress.setMaximumWidth(180)
        self.analysis_progress.setTextVisible(False)
        self.analysis_progress.hide()
        bar.addPermanentWidget(self.analysis_progress)
        # Working out every song's average star power multipliers, after a scan.
        self.multiplier_label = QLabel()
        bar.addPermanentWidget(self.multiplier_label)
        self.multiplier_progress = QProgressBar()
        self.multiplier_progress.setMaximumWidth(180)
        self.multiplier_progress.setTextVisible(False)
        self.multiplier_progress.hide()
        bar.addPermanentWidget(self.multiplier_progress)
        self.task_label = QLabel()
        self.progress = QProgressBar()
        self.progress.setMaximumWidth(180)
        self.progress.setTextVisible(False)
        self.cancel_button = QToolButton()
        self.cancel_button.setText("Cancel")
        self.cancel_button.clicked.connect(self.cancel_task)
        for widget in (self.task_label, self.progress, self.cancel_button):
            bar.addPermanentWidget(widget)
            widget.hide()

    def _action(
        self,
        text: str,
        slot: Callable[[], Any],
        shortcut: QKeySequence | QKeySequence.StandardKey | str | None = None,
        tip: str = "",
    ) -> QAction:
        action = QAction(text, self)
        action.triggered.connect(lambda _checked=False: slot())
        if shortcut is not None:
            action.setShortcut(QKeySequence(shortcut))
        if tip:
            action.setStatusTip(tip)
        self.addAction(action)
        return action

    def _build_actions(self) -> None:
        a = self._action
        self.open_action = a("&Open folder…", self.choose_folder, QKeySequence.StandardKey.Open)
        self.rescan_action = a("&Rescan", self.rescan, "F5", "Read every song again")
        self.save_action = a(
            "&Save…", self.save, QKeySequence.StandardKey.Save, "Review and save staged edits"
        )
        self.backup_action = a("Choose backup folder…", self.choose_backup_folder)
        self.revert_action = a(
            "&Revert changes…", self.revert_changes, tip="Undo an earlier save, fix or image change"
        )
        self.settings_action = a(
            "Se&ttings…", self.open_settings, QKeySequence.StandardKey.Preferences
        )
        self.open_backups_action = a("Open backup folder", self.open_backup_folder)
        self.clean_backups_action = a(
            "&Clean up backup folder…",
            self.clean_up_backups,
            tip="Delete every backup, to free disk space",
        )
        self.quit_action = a("&Quit", self.close, QKeySequence.StandardKey.Quit)
        self.about_action = a("&About Backbeat", self.show_about)
        self.folder_order_action = a("Sort by &folder order", self.clear_sort)

        self.undo_action = self.undo_stack.createUndoAction(self, "&Undo")
        self.undo_action.setShortcut(QKeySequence.StandardKey.Undo)
        self.redo_action = self.undo_stack.createRedoAction(self, "&Redo")
        self.redo_action.setShortcuts(QKeySequence.StandardKey.Redo)
        self.addActions([self.undo_action, self.redo_action])
        self.select_all_action = a(
            "Select &all songs", self.select_all, QKeySequence.StandardKey.SelectAll
        )
        self.select_none_action = a("Select &none", self.table.clearSelection, "Ctrl+Shift+A")
        self.find_action = a("&Find", self._focus_search, QKeySequence.StandardKey.Find)
        self.add_field_action = a("Add &field to selected…", self.add_field)
        self.discard_action = a(
            "&Discard edits to selected songs", self.discard_selected, tip="Can be undone"
        )
        self.discard_all_action = a(
            "Discard a&ll edits",
            self.discard_all,
            tip="Drop every unsaved edit in every song, shown or not. Can be undone",
        )

        self.explicit_action = a("Check &explicit lyrics…", self.mark_explicit)
        self.resize_action = a("&Resize images…", lambda: self.change_images(None))
        self.album_action = a("Replace &album art…", lambda: self.change_images("album"))
        self.background_action = a("Replace &background…", lambda: self.change_images("background"))
        self.check_action = a("&Check for mistakes", self.check_songs)
        self.convert_action = a(
            "Con&vert audio…",
            self.convert_audio,
            tip="Convert the selected songs' audio to Opus or Ogg Vorbis",
        )
        self.clear_tags_action = a(
            "C&lear audio metadata…",
            self.clear_audio_tags,
            tip="Remove tags and pictures from the selected songs' audio files. The audio "
            "itself is not changed",
        )
        self.reveal_action = a("Open song &folder", self.reveal_selected, "Ctrl+E")
        self.rescan_selected_action = a(
            "Rescan &selected songs",
            self.rescan_selected,
            "Shift+F5",
            "Read the selected songs again, and work out their checks and star power again",
        )

        self.dark_action = QAction("&Dark mode", self, checkable=True)
        self.dark_action.toggled.connect(self.set_dark)

    def _build_menus(self) -> None:
        bar = self.menuBar()
        file = bar.addMenu("&File")
        file.addActions([self.open_action, self.rescan_action, self.save_action])
        file.addSeparator()
        file.addAction(self.revert_action)
        file.addActions([self.backup_action, self.open_backups_action, self.clean_backups_action])
        file.addSeparator()
        file.addAction(self.quit_action)
        edit = bar.addMenu("&Edit")
        edit.addActions([self.undo_action, self.redo_action])
        edit.addSeparator()
        edit.addActions([self.select_all_action, self.select_none_action, self.find_action])
        edit.addSeparator()
        edit.addActions([self.add_field_action, self.discard_action, self.discard_all_action])
        edit.addSeparator()
        edit.addAction(self.settings_action)
        songs = bar.addMenu("&Songs")
        self._add_song_actions(songs)
        view = bar.addMenu("&View")
        view.addAction(self.dark_action)
        view.addAction(self.folder_order_action)
        self.columns_menu = view.addMenu("&Columns")
        self.audio_menu = view.addMenu("&Audio output")
        self.audio_menu.aboutToShow.connect(self._fill_audio_menu)
        self.columns_menu.aboutToShow.connect(lambda: self._fill_columns(self.columns_menu))
        help_menu = bar.addMenu("&Help")
        help_menu.addAction(self.about_action)

    def _remember_sort(self, _section: int) -> None:
        # Pressed comes before Qt flips the order, so this is the sort before the click.
        self._sort_before = (self.proxy.sortColumn(), self.proxy.sortOrder())

    def _cycle_sort(self, section: int) -> None:
        if self._sort_before == (section, Qt.SortOrder.DescendingOrder):
            self.clear_sort()

    def clear_sort(self) -> None:
        """Go back to folder order, the order the songs were found in."""
        self.table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self.proxy.sort(-1)

    def about_box(self) -> QMessageBox:
        """The About window, with credits."""
        box = QMessageBox(self)
        box.setWindowTitle("About Backbeat")
        box.setIconPixmap(app_icon().pixmap(64, 64))
        box.setText("<b>Backbeat</b>")
        box.setInformativeText(
            "View and bulk edit Clone Hero charts.\n\n"
            f"Created by {CREATOR}.\n\n"
            "Uses chartography to read, check and edit songs.\n\n"
            f"{CREDITS}\n\n"
            f"{LICENCE}"
        )
        return box

    def show_about(self) -> None:
        """Show the About window."""
        self.about_box().exec()

    def _add_song_actions(self, menu: QMenu) -> None:
        menu.addActions([self.explicit_action, self.check_action, self.rescan_selected_action])
        menu.addSeparator()
        menu.addActions([self.resize_action, self.album_action, self.background_action])
        menu.addActions([self.convert_action, self.clear_tags_action])
        menu.addSeparator()
        menu.addActions([self.add_field_action, self.discard_action, self.reveal_action])

    def _song_menu(self, point: QPoint) -> None:
        menu = QMenu(self)
        self._add_song_actions(menu)
        menu.exec(self.table.viewport().mapToGlobal(point))

    def _column_menu(self, point: QPoint) -> None:
        menu = QMenu(self)
        self._fill_columns(menu)
        menu.exec(self.table.horizontalHeader().mapToGlobal(point))

    # --- Audio output

    @property
    def audio_device(self) -> str:
        """The name of the sound card chosen for playing songs, or "" for Windows' own."""
        return str(self.settings.value("audio/device", ""))

    def audio_stream(self) -> StreamFactory:
        """Streams on the chosen sound card. Chosen by name, as numbers change."""
        chosen = self.audio_device
        if chosen:
            try:
                for number, name in output_devices():
                    if name == chosen:
                        return sound_card(number)
            except Exception:  # No sound system at all: the player says so when it plays.
                pass
        return sound_card()

    def set_audio_device(self, name: str) -> None:
        """Play songs on this sound card from now on, or on Windows' own if ""."""
        self.settings.setValue("audio/device", name)
        self.inspector.audio.stop()  # The next play opens the new one.

    def _fill_audio_menu(self) -> None:
        menu = self.audio_menu
        menu.clear()
        chosen = self.audio_device
        try:
            devices = [name for _, name in output_devices() if name != SYSTEM_DEFAULT]
        except Exception as error:  # No sound system, or it failed to start.
            menu.addAction(f"No sound cards: {error}").setEnabled(False)
            return
        system = menu.addAction("Windows default")
        system.setCheckable(True)
        system.setChecked(not chosen or chosen not in devices)
        system.triggered.connect(lambda: self.set_audio_device(""))
        menu.addSeparator()
        for name in devices:
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(name == chosen)
            action.triggered.connect(lambda _checked=False, n=name: self.set_audio_device(n))

    def _fill_columns(self, menu: QMenu) -> None:
        menu.clear()
        header = self.table.horizontalHeader()
        for number, column in enumerate(COLUMNS):
            action = menu.addAction(column_name(column))
            action.setCheckable(True)
            action.setChecked(not header.isSectionHidden(number))
            action.toggled.connect(lambda on, n=number: header.setSectionHidden(n, not on))

    # --- Settings

    def _restore(self) -> None:
        geometry = self.settings.value("window/geometry")
        if isinstance(geometry, QByteArray):
            self.restoreGeometry(geometry)
        splitter = self.settings.value("window/splitter")
        if isinstance(splitter, QByteArray):
            self.splitter.restoreState(splitter)
        # Qt's own header state stores columns by position, so it goes wrong when
        # columns are added or removed. It is replaced by COLUMN_LAYOUT.
        self.settings.remove("window/columns")
        self._restore_columns()
        self.dark_action.setChecked(bool(self.settings.value("view/dark", True, type=bool)))
        self.set_dark(self.dark_action.isChecked())

    def _remember(self) -> None:
        self.settings.setValue("window/geometry", self.saveGeometry())
        self.settings.setValue("window/splitter", self.splitter.saveState())
        self.settings.setValue(COLUMN_LAYOUT, json.dumps(self._column_layout()))
        self.settings.sync()

    def _column_layout(self) -> list[dict[str, Any]]:
        """Each column's place, width and visibility, by its name."""
        header = self.table.horizontalHeader()
        return [
            {
                "id": column.id,
                "position": header.visualIndex(number),
                "width": header.sectionSize(number),
                "hidden": header.isSectionHidden(number),
            }
            for number, column in enumerate(COLUMNS)
        ]

    def _restore_columns(self) -> None:
        """Put columns back as they were, matched by name.

        Columns that are new since then keep their usual place, width and
        visibility, and columns that no longer exist are ignored.
        """
        try:
            saved = json.loads(str(self.settings.value(COLUMN_LAYOUT, "[]")))
            by_id = {item["id"]: item for item in saved if isinstance(item, dict)}
        except (ValueError, TypeError, KeyError):
            return
        header = self.table.horizontalHeader()
        for number, column in enumerate(COLUMNS):
            item = by_id.get(column.id)
            if item is None:
                continue
            header.setSectionHidden(number, bool(item.get("hidden", not column.visible)))
            width = item.get("width")
            if column.id not in FIXED_COLUMNS and isinstance(width, int) and width >= 20:
                header.resizeSection(number, width)

        def place(number: int) -> float:
            item = by_id.get(COLUMNS[number].id)
            position = item.get("position") if item else None
            # A new column goes just before the one that follows it by default.
            return float(position) if isinstance(position, int) else number - 0.5

        for visual, number in enumerate(sorted(range(len(COLUMNS)), key=place)):
            header.moveSection(header.visualIndex(number), visual)

    def set_dark(self, dark: bool) -> None:
        """Use dark or light colours."""
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_theme(app, dark)
        self.settings.setValue("view/dark", dark)

    @property
    def backup_folder(self) -> Path:
        """Folder that holds a subfolder of originals for each save."""
        value = self.settings.value("backup/folder", "")
        return Path(str(value)) if value else default_backup_folder()

    def new_backup_folder(self) -> Path:
        """A new folder for the originals of one save, never one used before.

        Two saves in the same second, such as a fix and a quick revert, must not
        share one: the second would keep the first's copies instead of its own.
        """
        name = datetime.now().strftime("%Y-%m-%d %H-%M-%S")
        folder, number = self.backup_folder / name, 2
        while folder.exists() or folder in self._backup_folders:
            folder, number = self.backup_folder / f"{name} ({number})", number + 1
        self._backup_folders.add(folder)  # Not made until something is saved in it.
        return folder

    def choose_backup_folder(self) -> None:
        """Ask where backups go."""
        name = QFileDialog.getExistingDirectory(self, "Backup folder", str(self.backup_folder))
        if name:
            self.settings.setValue("backup/folder", name)

    def open_backup_folder(self) -> None:
        """Show the backups in Explorer."""
        folder = self.backup_folder
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def clean_up_backups(self) -> None:
        """Delete every backup, after showing how much space they take and asking."""
        if not self._ensure_idle():
            return
        root = self.backup_folder
        title = "Clean up backup folder"
        folders = backups.stored(root)
        if not folders:
            self.inform(title, f"There are no backups in:\n{root}")
            return
        sizes: list[int] = []

        def measured(worker: Worker) -> None:
            if worker.cancelled or len(sizes) != len(folders):  # Stopped, or failed and said so.
                return
            count = f"{len(folders):,} backup{'s' if len(folders) != 1 else ''}"
            summary = (
                f"Backup folder: {root}\nDisk space used: {_data_size(sum(sizes))}, in {count}\n\n"
                "Your songs are not touched, and neither is anything else in this folder."
            )
            if confirm_irreversible(
                self,
                f"{title}?",
                summary,
                confirm="Delete backups",
                backup=None,
                warning=(
                    "This will permanently delete the files from the disk. "
                    "Backbeat will not be able to restore from them anymore."
                ),
            ):
                self._delete_backups(folders, sizes, title)

        worker = Worker(lambda: (backups.size(folder) for folder in folders))
        worker.results.connect(sizes.extend)
        self._start(worker, "Measuring backups", len(folders), measured)

    def _delete_backups(self, folders: list[Path], sizes: list[int], title: str) -> None:
        results: list[str | None] = []  # Each folder's error, if any, in order.

        def work() -> Iterator[str | None]:
            for folder in folders:
                try:
                    backups.delete(folder)
                    yield None
                except OSError as error:  # Shown, and the others are still deleted.
                    yield f"{folder.name}: {error}"

        def finished(_worker: Worker) -> None:
            left = [folder for folder in folders if folder.exists()]
            freed = sum(
                size for folder, size in zip(folders, sizes, strict=True) if folder not in left
            )
            self.statusBar().showMessage(
                f"Backups deleted: {len(folders) - len(left):,}, freeing {_data_size(freed)}", 10000
            )
            errors = [error for error in results if error]
            if errors:
                self.inform(
                    title,
                    f"Not fully deleted ({len(errors):,}):\n\n" + "\n".join(errors[:20]),
                    warning=True,
                )

        worker = Worker(work)
        worker.results.connect(results.extend)
        self._start(worker, "Deleting backups", len(folders), finished)

    # --- Things tests replace

    def run_dialog(self, dialog: QDialog) -> bool:
        """Show a dialog and wait. Gives whether it was accepted."""
        return dialog.exec() == QDialog.DialogCode.Accepted

    def inform(self, title: str, text: str, *, warning: bool = False) -> None:
        """Tell the person something."""
        if warning:
            QMessageBox.warning(self, title, text)
        else:
            QMessageBox.information(self, title, text)

    # --- Selection

    def selected_records(self) -> list[SongRecord]:
        """Selected songs, in list order. Hidden songs are never included."""
        rows = self.selected_rows()
        return [self.proxy.index(row, 0).data(RECORD_ROLE) for row in rows]

    def selected_rows(self) -> list[int]:
        """Rows of the list that are selected, in order.

        Read from the selection's ranges, because asking Qt for selected rows
        checks every cell, which is slow for thousands of songs.
        """
        rows: set[int] = set()
        selection = self.table.selectionModel().selection()
        for number in range(selection.count()):
            part = selection.at(number)
            rows.update(range(part.top(), part.bottom() + 1))
        return sorted(rows)

    def select_all(self) -> None:
        """Select every song that is shown."""
        self.table.selectAll()
        self.table.setFocus()

    def select_records(self, records: Iterable[SongRecord]) -> None:
        """Select these songs and show the first."""
        selection = QItemSelection()
        first = None
        for record in records:
            row = self.model.row_of(record)
            if row is None:
                continue
            index = self.proxy.mapFromSource(self.model.index(row, 0))
            if not index.isValid():
                self.search.clear()
                self._apply_search()
                index = self.proxy.mapFromSource(self.model.index(row, 0))
            selection.select(index, index)
            first = first or index
        flags = (
            QItemSelectionModel.SelectionFlag.ClearAndSelect
            | QItemSelectionModel.SelectionFlag.Rows
        )
        self.table.selectionModel().select(selection, flags)
        if first is not None:
            self.table.selectionModel().setCurrentIndex(
                first, QItemSelectionModel.SelectionFlag.NoUpdate
            )
            self.table.scrollTo(first)

    def _selection_changed(self) -> None:
        records = self.selected_records()
        self.inspector.set_records(records)
        if self._multiplier_feed is not None:  # The selected songs' multipliers come first.
            self._multiplier_feed.promote(r.chart for r in records if not r.multipliers_done)
        self.update_status()

    def _apply_search(self) -> None:
        self.proxy.set_search(self.search.text())
        self._selection_timer.start()
        self.update_status()

    def _focus_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()

    # --- Staging

    def edit_cell(self, record: SongRecord, key: str, typed: str | None) -> None:
        """Stage what was typed into one cell of the list.

        As in the panel, ``=other_key`` copies the song's own value of another
        field, and ``==`` starts a value that really begins with ``=``.
        """
        filled = fill([record], typed)
        if filled.source is not None and filled.missing:
            self.statusBar().showMessage(f"This song has no {filled.source}.", 8000)
            self.model.refresh([record])  # Show the value it still has.
            return
        description = (
            f"Copy {label(filled.source)} to {label(key)}"
            if filled.source is not None
            else f"Edit {label(key)}"
        )
        self.stage([(record, key, value) for record, value in filled.values], description)

    def stage(self, changes: Sequence[Change], text: str) -> None:
        """Stage edits as one step that can be undone."""
        changes = [change for change in changes if change[0].editable]
        if changes:
            self.undo_stack.push(StageCommand(self, changes, text))

    def songs_changed(self, records: Iterable[SongRecord]) -> None:
        """Show that songs changed."""
        records = list(records)
        self._recount(records)  # An edit to song_length can fix, or make, a mistake.
        self.model.refresh(records)
        self._refresh_problem_rows(records)
        self.inspector.refresh()
        self.update_status()

    def dirty_records(self) -> list[SongRecord]:
        """Songs with unsaved edits."""
        return [record for record in self.model.records if record.dirty]

    def add_field(self) -> None:
        """Add a key to every selected song."""
        records = [record for record in self.selected_records() if record.editable]
        if not records:
            return
        dialog = AddFieldDialog(self, len(records))
        if self.run_dialog(dialog):
            key = dialog.key.text().strip().lower()
            value = dialog.value.text().strip()
            self.stage([(record, key, value) for record in records], f"Add {key}")

    def discard_selected(self) -> None:
        """Drop the unsaved edits of the selected songs. This can be undone."""
        self._discard(self.selected_records(), "Discard edits")

    def discard_all(self) -> None:
        """Drop every unsaved edit, in every song, shown or not. This can be undone."""
        self._discard(self.dirty_records(), "Discard all edits")

    def _discard(self, records: Iterable[SongRecord], text: str) -> None:
        changes: list[Change] = [
            (record, key, record.disk.get(key)) for record in records for key in list(record.staged)
        ]
        if changes:
            self.stage(changes, text)

    def _may_discard(self, action: str) -> bool:
        dirty = self.dirty_records()
        if not dirty:
            return True
        edits = sum(len(record.staged) for record in dirty)
        summary = (
            f"{edits:,} unsaved edits to {len(dirty):,} songs will be lost. "
            "Save first to keep them."
        )
        return confirm_irreversible(
            self, f"{action} and lose unsaved edits?", summary, confirm="Discard edits", backup=None
        )

    # --- Status

    def update_status(self) -> None:
        """Show counts in the status bar and title."""
        total = len(self.model.records)
        shown = self.proxy.rowCount()
        selected = len(self.selected_rows())
        dirty = self.dirty_records()
        parts = [f"{total:,} songs"]
        if shown != total:
            parts.append(f"{shown:,} shown")
        if selected:
            parts.append(f"{selected:,} selected")
        if dirty:
            parts.append(f"{len(dirty):,} with unsaved edits")
        self.status_label.setText("   ·   ".join(parts))
        name = self.root.name if self.root else "No folder"
        self.setWindowTitle(f"{name}[*] — Backbeat")
        self.setWindowModified(bool(dirty))
        busy = self._task is not None
        self.save_action.setEnabled(bool(dirty) and not busy)
        for action in (
            self.explicit_action,
            self.resize_action,
            self.album_action,
            self.background_action,
            self.check_action,
            self.rescan_selected_action,
            self.convert_action,
            self.clear_tags_action,
        ):
            action.setEnabled(bool(selected) and not busy)
        self.add_field_action.setEnabled(bool(selected))
        self.discard_action.setEnabled(any(r.dirty for r in self.inspector.records))
        self.discard_all_action.setEnabled(bool(dirty))
        self.rescan_action.setEnabled(self.root is not None and not busy)

    # --- Background work

    @property
    def busy(self) -> bool:
        """Whether a task other than analysis is running."""
        return self._task is not None

    @property
    def analysing(self) -> bool:
        """Whether notes are still being read."""
        return self._analysis is not None

    def _start(
        self, worker: Worker, text: str, total: int | None, done: Callable[[Worker], None]
    ) -> None:
        self._task = worker
        self._task_count = 0
        self._task_total = total
        self.task_label.setText(text)
        self.progress.setRange(0, total or 0)
        self.progress.setValue(0)
        for widget in (self.task_label, self.progress, self.cancel_button):
            widget.show()
        worker.results.connect(self._count_progress)
        worker.failed.connect(
            lambda message: self.inform("Something went wrong", message, warning=True)
        )
        worker.finished.connect(lambda: self._task_finished(worker, done))
        self.update_status()
        worker.start()

    def _count_progress(self, batch: list[Any]) -> None:
        self._task_count += len(batch)
        if self._task_total:
            self.progress.setValue(self._task_count)
        self.task_label.setText(self.task_label.text().split(" (")[0] + f" ({self._task_count:,})")

    def _task_finished(self, worker: Worker, done: Callable[[Worker], None]) -> None:
        if self._task is worker:
            self._task = None
        for widget in (self.task_label, self.progress, self.cancel_button):
            widget.hide()
        done(worker)
        self.update_status()

    def cancel_task(self) -> None:
        """Stop the running task."""
        if self._task is not None:
            self._task.cancel()
            self.task_label.setText("Stopping…")

    def stop_all(self) -> None:
        """Stop every background job and wait for it."""
        workers = (
            self._task,
            self._analysis,
            self._multipliers,
            *self._multiplier_workers,
            *self._lyric_workers,
        )
        for worker in workers:
            if worker is not None:
                worker.cancel()
                worker.wait()
        self._task = None
        self._analysis = None
        self._multipliers = None
        self._multiplier_feed = None
        self._multiplier_fresh.clear()
        self.multiplier_label.setText("")
        self.multiplier_progress.hide()
        self._multiplier_workers = []
        self._lyric_workers = []
        if self._multiplier_pool is not None:
            self._multiplier_pool.shutdown(cancel_futures=True)
            self._multiplier_pool = None
        self.analysis_label.setText("")
        self.analysis_progress.hide()

    @property
    def calculating(self) -> bool:
        """Whether a star power multiplier is being worked out."""
        return bool(self._multiplier_workers)

    def show_lyrics(self, record: SongRecord) -> None:
        """Show a song's lyrics in a window of their own, one line for each phrase."""
        found: list[list[str] | str] = []

        def work() -> Iterator[list[str] | str]:
            try:
                yield jobs.lyric_lines(record.chart)
            except Exception as error:  # Shown in the window instead.
                yield jobs.describe(error)

        def finished() -> None:
            if worker in self._lyric_workers:
                self._lyric_workers.remove(worker)
            if worker.cancelled:  # Another folder was opened, or the window closed.
                return
            result = found[0] if found else "The lyrics could not be read."
            dialog = LyricsDialog(self, record.title(), result)
            self._lyrics_dialogs.append(dialog)
            dialog.finished.connect(lambda _code: self._lyrics_dialogs.remove(dialog))
            dialog.show()

        worker = Worker(work)
        worker.results.connect(found.extend)
        worker.finished.connect(finished)
        self._lyric_workers.append(worker)
        worker.start()

    def show_stats(self, record: SongRecord) -> None:
        """Show every statistic of a song in a window of its own.

        The whole chart is read in another process, so the window stays responsive.
        """
        pool = self._star_power_pool()
        found: list[jobs.SongDetails | str] = []

        def work() -> Iterator[jobs.SongDetails | str]:
            try:
                yield pool.submit(jobs.song_details, record.chart).result()
            except Exception as error:  # Shown in the window instead.
                yield jobs.describe(error)

        def finished() -> None:
            if worker in self._lyric_workers:
                self._lyric_workers.remove(worker)
            if worker.cancelled:  # Another folder was opened, or the window closed.
                return
            result = found[0] if found else "The song could not be read."
            dialog = StatsDialog(self, record.title(), result, record.multipliers)
            self._stats_dialogs.append(dialog)
            dialog.finished.connect(lambda _code: self._stats_dialogs.remove(dialog))
            dialog.show()

        worker = Worker(work)
        worker.results.connect(found.extend)
        worker.finished.connect(finished)
        self._lyric_workers.append(worker)  # Stopped with the other small jobs.
        worker.start()

    def _star_power_pool(self) -> ProcessPoolExecutor:
        if self._multiplier_pool is None:
            self._multiplier_pool = ProcessPoolExecutor(1)
        return self._multiplier_pool

    def draw_path(self, record: SongRecord, instrument: str, difficulty: str) -> None:
        """Find and draw the best star power path for one track, in another process."""
        part = (instrument, difficulty)
        if part in record.drawing:
            return
        pool = self._star_power_pool()
        record.drawing.add(part)
        found: list[jobs.PathDrawing | str] = []

        def work() -> Iterator[jobs.PathDrawing | str]:
            try:
                yield pool.submit(jobs.draw_path, record.chart, instrument, difficulty).result()
            except Exception as error:  # Shown, and the button can be pressed again.
                yield jobs.describe(error)

        def finished() -> None:
            record.drawing.discard(part)
            if worker in self._multiplier_workers:
                self._multiplier_workers.remove(worker)
            if record in self.inspector.records:
                self.inspector.refresh_details()
            if worker.cancelled or not found:
                return
            result = found[0]
            if isinstance(result, str):
                self.inform("Star power path", f"{record.title()}: {result}", warning=True)
                return
            # The path gives the average multiplier too, so the table can show it.
            record.multipliers[part] = result.average
            if record in self.inspector.records:
                self.inspector.refresh_details()
            dialog = PathDialog(self, record.title(), result)
            self._path_dialogs.append(dialog)
            dialog.finished.connect(lambda _code: self._path_dialogs.remove(dialog))
            dialog.show()

        worker = Worker(work)
        worker.results.connect(found.extend)
        worker.finished.connect(finished)
        self._multiplier_workers.append(worker)
        self.inspector.refresh_details()
        worker.start()

    @property
    def multiplier_file(self) -> Path:
        """Where worked out multipliers are saved, so they are not worked out again."""
        default = data_folder() / "multipliers.sqlite3"
        return Path(str(self.settings.value("cache/multipliers", str(default))))

    @property
    def working_out_multipliers(self) -> bool:
        """Whether songs' multipliers are being worked out in the background."""
        return self._multipliers is not None

    def start_multipliers(self, again: Sequence[SongRecord] = (), fresh: bool = False) -> None:
        """Work out every song's average star power multipliers, in the background.

        Every instrument at every difficulty. Songs whose files have not changed
        since last time use the saved results. The others are worked out in
        other processes, the selected songs first; selecting songs later moves
        them to the front.

        Args:
            again: Songs whose files changed, to work out again. Every song not
                worked out yet is done as well.
            fresh: Work ``again`` out even if the saved results look current.
        """
        settings = {record.chart: dict(record.disk) for record in self.model.records}
        if fresh:
            self._multiplier_fresh.update(record.chart for record in again)
        for record in again:
            record.multipliers.clear()
            record.multipliers_done = False
        if self._multipliers is not None and self._multiplier_feed is not None:
            # Running: changed songs join it, at the front. Songs it misses, because it
            # was just ending, are picked up when it ends.
            self._multiplier_settings.update(settings)
            self._multiplier_records.update((record.chart, record) for record in again)
            self._multiplier_feed.add((record.chart for record in again), first=True)
            self._multiplier_total += len(again)
            self._show_multiplier_progress()
            return
        records = [record for record in self.model.records if not record.multipliers_done]
        if not records:
            return
        chosen = {id(record) for record in self.selected_records()}
        records.sort(key=lambda record: id(record) not in chosen)  # Selected first.
        charts = [record.chart for record in records]
        self._multiplier_records = {record.chart: record for record in records}
        self._multiplier_settings = settings
        feed = jobs.Feed(charts)
        self._multiplier_feed = feed
        file = self.multiplier_file
        stamps: dict[Path, str | None] = {}

        def stamp(chart: Path) -> str | None:  # In the work's thread.
            try:
                status = chart.stat()
            except OSError:
                return None
            found = self._multiplier_settings.get(chart, {})
            return jobs.multiplier_stamp(status.st_size, status.st_mtime_ns, found)

        def work() -> Iterator[tuple[Path, jobs.Multipliers | BaseException]]:
            try:
                saved: MultiplierCache | None = MultiplierCache(file)
            except (OSError, sqlite3.Error):  # Worked out every time, then.
                saved = None
            try:
                if saved is not None:
                    for chart in charts:
                        if worker.cancelled:
                            return
                        if chart in self._multiplier_fresh:
                            continue
                        now = stamp(chart)
                        found = saved.get(chart, now) if now else None
                        if found is not None and feed.discard(chart):
                            yield chart, found

                def started(chart: Path) -> None:
                    stamps[chart] = stamp(chart)  # Before it is read, in case it changes.

                for chart, result in jobs.run_from_feed(
                    jobs.all_multipliers,
                    feed,
                    multiplier_workers(),
                    stop=lambda: worker.cancelled,
                    started=started,
                ):
                    now = stamps.pop(chart, None)
                    if saved is not None and now and not isinstance(result, BaseException):
                        with contextlib.suppress(sqlite3.Error):  # Worked out again next time.
                            saved.put(chart, now, result)
                    yield chart, result
            finally:
                if saved is not None:
                    saved.close()

        def arrived(batch: list[tuple[Path, jobs.Multipliers | BaseException]]) -> None:
            changed = []
            for chart, result in batch:
                record = self._multiplier_records.get(chart)
                if record is None:
                    continue
                self._multiplier_fresh.discard(chart)
                if not isinstance(result, BaseException):  # A song it fails on stays blank.
                    record.multipliers.update(result)
                record.multipliers_done = True
                changed.append(record)
            self._multiplier_count += len(batch)
            self._show_multiplier_progress()
            self._recount(changed)  # Out of range, they are mistakes.
            self.model.refresh(changed)
            self._refresh_problem_rows(changed)
            if any(record in self.inspector.records for record in changed):
                self.inspector.refresh_details()

        def finished() -> None:
            if self._multipliers is not worker:
                return
            self._multipliers = None
            self._multiplier_feed = None
            self.multiplier_label.setText("")
            self.multiplier_progress.hide()
            column = self.proxy.sortColumn()
            if column >= 0 and COLUMNS[column].id in MULTIPLIER_COLUMNS:
                self.proxy.resort()
            # Songs that changed while this ran. Only after progress, so work that keeps
            # failing does not start again forever.
            waiting = any(not record.multipliers_done for record in self.model.records)
            if not worker.cancelled and self._multiplier_count and waiting:
                self.start_multipliers()

        worker = Worker(work)
        worker.failed.connect(
            lambda message: self.statusBar().showMessage(
                f"Star power multipliers stopped: {message}", 15000
            )
        )
        self._multipliers = worker
        self._multiplier_count = 0
        self._multiplier_total = len(records)
        self._show_multiplier_progress()
        worker.results.connect(arrived)
        worker.finished.connect(finished)
        worker.start()

    def _show_multiplier_progress(self) -> None:
        done, total = self._multiplier_count, self._multiplier_total
        self.multiplier_label.setText(f"Star power {done:,} / {total:,}")
        self.multiplier_label.setToolTip(
            "Working out every song's average star power multiplier. Selected songs go first."
        )
        self.multiplier_progress.setRange(0, total)
        self.multiplier_progress.setValue(done)
        self.multiplier_progress.show()

    def _ensure_idle(self) -> bool:
        if self._task is not None:
            self.inform("Busy", "Wait for the current task to finish, or cancel it.")
            return False
        return True

    # --- Scanning

    def choose_folder(self) -> None:
        """Ask for a folder of songs."""
        start = str(self.root) if self.root else str(self.settings.value("library/folder", ""))
        name = QFileDialog.getExistingDirectory(self, "Choose a folder of songs", start)
        if name:
            self.open_folder(Path(name))

    def rescan(self) -> None:
        """Read the current folder again."""
        if self.root is not None:
            self.open_folder(self.root)

    def rescan_selected(self) -> None:
        """Read the selected songs again: see ``rescan_songs``."""
        self.rescan_songs(self.selected_records())

    def rescan_songs(self, records: Sequence[SongRecord]) -> bool:
        """Read songs again, and check them and work out their star power again.

        For songs changed outside Backbeat. Their ``song.ini`` and images are read
        again; staged edits are kept. Star power multipliers are worked out again
        even if the saved ones look current.

        Returns:
            Whether they were read again: not while another task runs.
        """
        records = list(records)
        if not records or not self._ensure_idle():
            return False
        for record in records:
            if record.album_art is not None:
                self.thumbnails.forget(record.album_art)
            record.reload()
            if record.album_art is not None:
                self.thumbnails.forget(record.album_art)
            record.audio_seconds = None  # The audio may have changed too.
            record.audio_formats = None
            record.analysis_error = None
        self.songs_changed(records)
        self.inspector.refresh(images=True)
        self.start_analysis(records)
        self.start_multipliers(records, fresh=True)
        self.statusBar().showMessage(f"Rescanning {len(records):,} songs", 5000)
        return True

    def _rescan_from_problems(self, songs: Sequence[object]) -> None:
        """Rescan songs from the errors window, and show their problems again at once."""
        dialog = self._problems
        records = [song for song in songs if isinstance(song, SongRecord)]
        if dialog is None or not self.rescan_songs(records):
            return
        by_folder = {record.folder: record for record in records}

        def arrived(batch: list[tuple[Path, Any]]) -> None:
            for folder, result in batch:
                record = by_folder[folder]
                dialog.replace(record, self._problem_rows(record, result))
            self.model.refresh(by_folder[folder] for folder, _ in batch)

        worker = Worker(
            lambda: jobs.run_in_pool(
                jobs.check, list(by_folder), jobs.default_workers(len(by_folder))
            )
        )
        worker.results.connect(arrived)
        self._start(
            worker,
            "Checking songs again",
            len(by_folder),
            lambda _w: dialog.finish(dialog.songs_checked),
        )

    def open_folder(self, folder: Path) -> bool:
        """Show the songs in a folder."""
        if not folder.is_dir():
            self.inform("Not a folder", f"{folder} is not a folder.", warning=True)
            return False
        if not self._ensure_idle() or not self._may_discard(
            "Open the folder again" if folder == self.root else "Open another folder"
        ):
            return False
        self.stop_all()
        self.root = folder
        self.settings.setValue("library/folder", str(folder))
        self.undo_stack.clear()
        self.model.clear()
        self.thumbnails.clear()
        self.inspector.set_records([])
        worker = Worker(lambda: _scan(folder))
        worker.results.connect(self.model.add)
        worker.results.connect(lambda _batch: self.update_status())
        self._start(worker, "Finding songs", None, self._scan_done)
        return True

    def _scan_done(self, worker: Worker) -> None:
        self.proxy.resort()
        self.statusBar().showMessage(f"Found {len(self.model.records):,} songs", 5000)
        if self.auto_analyse and not worker.cancelled:
            self.start_analysis()
            self.start_multipliers()

    def _recheck(self, records: Iterable[SongRecord]) -> None:
        """Count mistakes and work out multipliers again in songs whose files changed.

        Only what was already done, or is under way, is done again.
        """
        records = list(records)
        again = [record for record in records if record.found is not None]
        if again:
            self.start_analysis(again)
        working = self._multiplier_feed is not None
        stale = [record for record in records if record.multipliers_done or working]
        if stale:
            self.start_multipliers(stale)

    def start_analysis(self, again: Sequence[SongRecord] = ()) -> None:
        """Check songs for mistakes and read their notes, in the background.

        Args:
            again: Songs to check again because their files changed. Every song
                not checked yet is checked as well.
        """
        for record in again:
            record.found = None
        self._recount(again)
        if self._analysis is not None:
            return  # Songs waiting are picked up when the running analysis ends.
        records = [record for record in self.model.records if record.found is None]
        if not records:
            return
        by_chart = {record.chart: record for record in records}
        workers = jobs.default_workers(len(records))
        worker = Worker(
            lambda: jobs.run_in_pool(jobs.analyse, list(by_chart), workers), batch_seconds=0.25
        )
        self._analysis = worker
        self._analysed = 0
        self.analysis_label.setText(f"Checking songs 0 / {len(records):,}")
        self.analysis_progress.setRange(0, len(records))
        self.analysis_progress.setValue(0)
        self.analysis_progress.show()

        def arrived(batch: list[tuple[Path, Any]]) -> None:
            changed = []
            for chart, result in batch:
                record = by_chart[chart]
                if isinstance(result, BaseException):  # The check itself failed.
                    record.analysis_error = f"Song could not be checked: {jobs.describe(result)}"
                    record.found = (("Error", "not-checked", "", None),)
                else:
                    record.found = result.found
                    record.audio_seconds = result.audio_seconds
                    record.audio_formats = result.audio_formats
                    if result.stats is not None:
                        record.stats, record.analysis_error = result.stats, None
                    elif record.scan_error is None:
                        record.analysis_error = f"Notes could not be read: {result.error}"
                changed.append(record)
            self._recount(changed)
            self._analysed += len(batch)
            self.analysis_label.setText(f"Checking songs {self._analysed:,} / {len(records):,}")
            self.analysis_progress.setValue(self._analysed)
            self.model.refresh(changed)
            if any(record in self.inspector.records for record in changed):
                self.inspector.refresh_details()
            self.update_status()

        def finished() -> None:
            if self._analysis is worker:
                self._analysis = None
                self.analysis_label.setText("")
                self.analysis_progress.hide()
                column = self.proxy.sortColumn()
                if column >= 0 and COLUMNS[column].id in ANALYSIS_COLUMNS:
                    self.proxy.resort()
                if not worker.cancelled and any(r.found is None for r in self.model.records):
                    self.start_analysis()  # Songs that changed while this one ran.

        worker.results.connect(arrived)
        worker.finished.connect(finished)
        worker.start()

    # --- Saving song.ini

    def save(self) -> None:
        """Review the staged edits, ask, and write them."""
        dirty = self.dirty_records()
        if not dirty or not self._ensure_idle():
            return
        plans: list[tuple[SongRecord, FileEdit | None, str | None]] = []
        worker = Worker(lambda: (_plan_ini(record) for record in dirty))
        worker.results.connect(plans.extend)
        self._start(worker, "Preparing changes", len(dirty), lambda w: self._review_ini(plans, w))

    def _review_ini(
        self, plans: list[tuple[SongRecord, FileEdit | None, str | None]], worker: Worker
    ) -> None:
        if worker.cancelled:
            return
        items, ready, unchanged = [], [], []
        for record, edit, error in plans:
            if edit is not None and not edit.changed:
                unchanged.append(record)  # Values that mean the same as what is saved.
                continue
            item = ReviewItem(record.title(), error=error)
            if edit is not None:
                item.lines = [line for line in edit.changes]
                item.files, item.created = 1, int(edit.creates)
                ready.append((record, edit))
            items.append(item)
        if unchanged:
            for record in unchanged:
                record.staged.clear()
            self.songs_changed(unchanged)
        if not items:
            self.statusBar().showMessage("Nothing needed saving", 5000)
            return
        dialog = ReviewDialog(self, "Review changes to song.ini", items, accept="Save…")
        if not self.run_dialog(dialog):
            return
        backup = self.new_backup_folder()
        summary = files_summary(dialog.songs, dialog.files, dialog.created)
        if not confirm_irreversible(
            self, "Save changes to song.ini?", summary, confirm="Save", backup=backup
        ):
            return
        failures: list[tuple[SongRecord, str]] = []

        def arrived(batch: list[tuple[SongRecord, str | None]]) -> None:
            for record, error in batch:
                record.save_error = error
                if error is None:
                    record.reload()
                else:
                    failures.append((record, error))
            self.songs_changed([record for record, _ in batch])

        def finished(_worker: Worker) -> None:
            self.undo_stack.clear()
            failed = {id(record) for record, _ in failures}
            backups.record(
                backup,
                "Save song.ini changes",
                (Entry.of(edit) for record, edit in ready if id(record) not in failed),
            )
            self._recheck(record for record, _ in ready)
            saved = len(ready) - len(failures)
            self.statusBar().showMessage(f"Saved {saved:,} songs. Originals are in {backup}", 10000)
            if failures:
                lines = "\n".join(f"{record.title()}: {error}" for record, error in failures[:20])
                self.inform(
                    "Some songs were not saved",
                    f"{len(failures):,} songs kept their unsaved edits:\n\n{lines}",
                    warning=True,
                )

        saver = Worker(lambda: (_save(record, edit, backup) for record, edit in ready))
        saver.results.connect(arrived)
        self._start(saver, "Saving", len(ready), finished)

    # --- Bulk actions

    def mark_explicit(self) -> None:
        """Stage explicit_lyrics from each selected song's lyrics."""
        records = [record for record in self.selected_records() if record.editable]
        if not records or not self._ensure_idle():
            return
        dialog = ExplicitDialog(self, len(records))
        if not self.run_dialog(dialog):
            return
        job = jobs.ExplicitJob(dialog.mark_clean.isChecked(), dialog.overwrite.isChecked())
        by_folder = {record.folder: record for record in records}
        results: list[tuple[Path, Any]] = []

        def work() -> Iterator[tuple[Path, Any]]:
            yield from jobs.run_in_pool(job, list(by_folder), jobs.default_workers(len(by_folder)))

        def finished(worker: Worker) -> None:
            changes: list[Change] = []
            marked = {"True": 0, "False": 0}
            errors = []
            for folder, result in results:
                record = by_folder[folder]
                if isinstance(result, BaseException):
                    errors.append(f"{record.title()}: {jobs.describe(result)}")
                elif result.value is not None:
                    if record.value("explicit_lyrics") != result.value:
                        changes.append((record, "explicit_lyrics", result.value))
                        marked[result.value] = marked.get(result.value, 0) + 1
            self.stage(changes, "Check explicit lyrics")
            text = (
                f"Checked {len(results):,} songs. Staged explicit_lyrics = True for "
                f"{marked['True']:,} and False for {marked['False']:,}. Review them, then save."
            )
            if worker.cancelled:
                text = "Stopped early. " + text
            if errors:
                text += f"\n\n{len(errors):,} songs could not be checked:\n" + "\n".join(
                    errors[:15]
                )
            self.inform("Explicit lyrics", text, warning=bool(errors))

        worker = Worker(work)
        worker.results.connect(results.extend)
        self._start(worker, "Checking lyrics", len(by_folder), finished)

    def change_images(self, replace: Literal["album", "background"] | None) -> None:
        """Resize or replace images in the selected songs, after review and confirmation."""
        records = self.selected_records()
        if not records or not self._ensure_idle():
            return
        dialog = ImageDialog(self, replace=replace)
        if not self.run_dialog(dialog):
            return
        function: Callable[[Path], Any]
        if replace is None:
            function = partial(resize_images, fit=dialog.fit_value)
            title, verb = "Resize images", "Resize"
        else:
            assert dialog.source is not None
            function = partial(
                replace_image, source=dialog.source, kind=replace, fit=dialog.fit_value
            )
            title = "Replace album art" if replace == "album" else "Replace background"
            verb = "Replace"
        by_folder = {record.folder: record for record in records}
        planned: list[tuple[Path, Any]] = []

        def reviewed(worker: Worker) -> None:
            if worker.cancelled:
                return
            items = []
            for folder, result in planned:
                record = by_folder[folder]
                if isinstance(result, BaseException):
                    items.append(ReviewItem(record.title(), error=jobs.describe(result)))
                elif result.changes:
                    lines = [
                        change.path.name
                        + ": "
                        + ("new file" if change.creates else ", ".join(change.changes))
                        for change in result.changes
                    ]
                    created = sum(change.creates for change in result.changes)
                    count = len(result.changes)
                    items.append(ReviewItem(record.title(), lines, files=count, created=created))
            if not any(item.files for item in items):
                self.inform(
                    title,
                    "No images need changing."
                    + (" Some songs could not be read." if items else ""),
                )
                return
            review = ReviewDialog(self, title, items, accept=f"{verb}…")
            if not self.run_dialog(review):
                return
            backup = self.new_backup_folder()
            summary = files_summary(review.songs, review.files, review.created)
            if not confirm_irreversible(self, f"{title}?", summary, confirm=verb, backup=backup):
                return
            folders = [
                folder
                for folder, result in planned
                if not isinstance(result, BaseException) and result.changes
            ]
            self._apply_images(function, folders, by_folder, backup, title)

        worker = Worker(
            lambda: jobs.run_in_pool(
                jobs.EditJob(function), list(by_folder), jobs.default_workers(len(by_folder))
            )
        )
        worker.results.connect(planned.extend)
        self._start(worker, "Preparing images", len(by_folder), reviewed)

    def _apply_images(
        self,
        function: Callable[[Path], Any],
        folders: list[Path],
        by_folder: dict[Path, SongRecord],
        backup: Path,
        title: str,
    ) -> None:
        errors: list[str] = []
        changed = 0

        def arrived(batch: list[tuple[Path, Any]]) -> None:
            nonlocal changed
            records = []
            for folder, result in batch:
                record = by_folder[folder]
                if isinstance(result, BaseException):
                    errors.append(f"{record.title()}: {jobs.describe(result)}")
                else:
                    changed += len(result.changes)
                    for change in result.changes:
                        self.thumbnails.forget(change.path)
                    backups.record(backup, title, (c.entry() for c in result.changes))
                    errors.extend(f"{record.title()}: {error}" for error in result.errors)
                record.reload()
                records.append(record)
            self.model.refresh(records)

        def finished(_worker: Worker) -> None:
            self.inspector.refresh(images=True)
            self._recheck(by_folder[folder] for folder in folders)
            self.statusBar().showMessage(
                f"{title}: {changed:,} files written. Originals are in {backup}", 10000
            )
            if errors:
                self.inform(
                    title,
                    f"{len(errors):,} songs were not changed:\n\n" + "\n".join(errors[:20]),
                    warning=True,
                )

        job = jobs.EditJob(function, backup=str(backup))
        worker = Worker(lambda: jobs.run_in_pool(job, folders, jobs.default_workers(len(folders))))
        worker.results.connect(arrived)
        self._start(worker, "Writing images", len(folders), finished)

    # --- Converting audio

    def convert_target(self) -> Target:
        """The format last chosen for converting audio, from Settings."""
        default = Target()
        codec = str(self.settings.value("convert/codec", default.codec))

        def number(key: str, fallback: int) -> int:
            try:
                return int(float(str(self.settings.value(key, fallback))))
            except ValueError:
                return fallback

        return Target(
            "vorbis" if codec == "vorbis" else "opus",
            bitrate=number("convert/bitrate", default.bitrate),
            quality=number("convert/quality", default.quality),
        )

    def convert_audio(self) -> None:
        """Convert the selected songs' audio, after review and confirmation."""
        records = self.selected_records()
        if not records or not self._ensure_idle():
            return
        dialog = ConvertAudioDialog(self, len(records), self.convert_target())
        if not self.run_dialog(dialog):
            return
        target = dialog.target()
        self.settings.setValue("convert/codec", target.codec)
        self.settings.setValue("convert/bitrate", target.bitrate)
        self.settings.setValue("convert/quality", target.quality)
        title = f"Convert audio to {target.describe()}"
        by_folder = {record.folder: record for record in records}
        planned: list[tuple[Path, Converted | BaseException]] = []

        def reviewed(worker: Worker) -> None:
            if worker.cancelled:
                return
            items = []
            for folder, result in planned:
                record = by_folder[folder]
                if isinstance(result, BaseException):
                    items.append(ReviewItem(record.title(), error=jobs.describe(result)))
                    continue
                converting = [step for step in result.steps if step.output is not None]
                left = [step.describe() for step in result.steps if step.output is None]
                if not converting and not left:
                    continue
                # A new name makes a file, and replaces the original, which is removed.
                renamed = sum(step.output != step.source for step in converting)
                items.append(
                    ReviewItem(
                        record.title(),
                        [step.describe() for step in converting],
                        files=len(converting) + renamed,
                        created=renamed,
                        groups=[("Left as they are", left)] if left else [],
                    )
                )
            if not any(item.files for item in items):
                reasons = [line for item in items for _, lines in item.groups for line in lines]
                self.inform(
                    title,
                    "No audio needs converting."
                    + ("\n\n" + "\n".join(reasons[:20]) if reasons else ""),
                )
                return
            review = ReviewDialog(self, title, items, accept="Convert…")
            if not self.run_dialog(review):
                return
            backup = self.new_backup_folder()
            summary = files_summary(review.songs, review.files, review.created)
            if not confirm_irreversible(
                self, f"{title}?", summary, confirm="Convert", backup=backup
            ):
                return
            folders = [
                folder
                for folder, result in planned
                if not isinstance(result, BaseException)
                and any(step.output is not None for step in result.steps)
            ]
            self._apply_conversion(target, folders, by_folder, backup, title)

        worker = Worker(
            lambda: jobs.run_in_pool(
                ConvertJob(target), list(by_folder), jobs.default_workers(len(by_folder))
            )
        )
        worker.results.connect(planned.extend)
        self._start(worker, "Looking at audio", len(by_folder), reviewed)

    def clear_audio_tags(self) -> None:
        """Remove the metadata from the selected songs' audio, after review and confirmation.

        The audio itself is copied as it is, so no quality is lost.
        """
        records = self.selected_records()
        if not records or not self._ensure_idle():
            return
        title = "Clear audio metadata"
        by_folder = {record.folder: record for record in records}
        planned: list[tuple[Path, Stripped | BaseException]] = []

        def reviewed(worker: Worker) -> None:
            if worker.cancelled:
                return
            items = []
            for folder, result in planned:
                record = by_folder[folder]
                if isinstance(result, BaseException):
                    items.append(ReviewItem(record.title(), error=jobs.describe(result)))
                    continue
                changing = [s for s in result.steps if s.removed and s.skip is None]
                left = [s.describe() for s in result.steps if s.skip is not None]
                if changing or left:
                    items.append(
                        ReviewItem(
                            record.title(),
                            [s.describe() for s in changing],
                            files=len(changing),
                            groups=[("Left alone", left)] if left else [],
                        )
                    )
            if not any(item.files for item in items):
                reasons = [line for item in items for _, lines in item.groups for line in lines]
                self.inform(
                    title,
                    "No audio files have metadata to remove."
                    + ("\n\n" + "\n".join(reasons[:20]) if reasons else ""),
                )
                return
            review = ReviewDialog(self, title, items, accept="Clear…")
            if not self.run_dialog(review):
                return
            backup = self.new_backup_folder()
            summary = files_summary(review.songs, review.files, review.created)
            summary += " The audio itself is copied as it is, so no quality is lost."
            if not confirm_irreversible(self, f"{title}?", summary, confirm="Clear", backup=backup):
                return
            folders = [
                folder
                for folder, result in planned
                if not isinstance(result, BaseException)
                and any(s.removed and s.skip is None for s in result.steps)
            ]
            self._apply_strip(folders, by_folder, backup, title)

        worker = Worker(
            lambda: jobs.run_in_pool(
                StripJob(), list(by_folder), jobs.default_workers(len(by_folder))
            )
        )
        worker.results.connect(planned.extend)
        self._start(worker, "Looking at audio", len(by_folder), reviewed)

    def _apply_strip(
        self, folders: list[Path], by_folder: dict[Path, SongRecord], backup: Path, title: str
    ) -> None:
        self.inspector.audio.stop()  # Windows will not replace a file that is open.
        errors: list[str] = []
        changed = 0

        def arrived(batch: list[tuple[Path, Stripped | BaseException]]) -> None:
            nonlocal changed
            records = []
            for folder, result in batch:
                record = by_folder[folder]
                if isinstance(result, BaseException):
                    errors.append(f"{record.title()}: {jobs.describe(result)}")
                else:
                    backups.record(backup, title, result.entries)
                    changed += len(result.entries)
                    errors.extend(f"{record.title()}: {error}" for error in result.errors)
                records.append(record)
            self.songs_changed(records)

        def finished(_worker: Worker) -> None:
            self.inspector.reload_audio()
            self.statusBar().showMessage(
                f"{title}: {changed:,} files cleared. Originals are in {backup}", 10000
            )
            if errors:
                self.inform(
                    title,
                    f"{len(errors):,} files were not changed:\n\n" + "\n".join(errors[:20]),
                    warning=True,
                )

        job = StripJob(backup=str(backup))
        worker = Worker(lambda: jobs.run_in_pool(job, folders, jobs.default_workers(len(folders))))
        worker.results.connect(arrived)
        self._start(worker, "Clearing audio metadata", len(folders), finished)

    def _apply_conversion(
        self,
        target: Target,
        folders: list[Path],
        by_folder: dict[Path, SongRecord],
        backup: Path,
        title: str,
    ) -> None:
        self.inspector.audio.stop()  # Windows will not replace a file that is open.
        errors: list[str] = []
        converted = 0

        def arrived(batch: list[tuple[Path, Converted | BaseException]]) -> None:
            nonlocal converted
            records = []
            for folder, result in batch:
                record = by_folder[folder]
                if isinstance(result, BaseException):
                    errors.append(f"{record.title()}: {jobs.describe(result)}")
                else:
                    backups.record(backup, title, result.entries)
                    converted += sum(entry.action != "removed" for entry in result.entries)
                    errors.extend(f"{record.title()}: {error}" for error in result.errors)
                record.reload()
                record.audio_seconds = None  # Read again from the new files.
                record.audio_formats = None
                records.append(record)
            self.songs_changed(records)

        def finished(_worker: Worker) -> None:
            self.inspector.reload_audio()
            self._recheck(by_folder[folder] for folder in folders)
            self.statusBar().showMessage(
                f"{title}: {converted:,} files converted. Originals are in {backup}", 10000
            )
            if errors:
                self.inform(
                    title,
                    f"{len(errors):,} files were not converted:\n\n" + "\n".join(errors[:20]),
                    warning=True,
                )

        job = ConvertJob(target, backup=str(backup))
        worker = Worker(lambda: jobs.run_in_pool(job, folders, jobs.default_workers(len(folders))))
        worker.results.connect(arrived)
        self._start(worker, "Converting audio", len(folders), finished)

    def check_songs(self, records: Sequence[SongRecord] | None = None) -> None:
        """Look for mistakes in songs, the selected ones unless others are given."""
        records = list(records) if records is not None else self.selected_records()
        if not records or not self._ensure_idle():
            return
        by_folder = {record.folder: record for record in records}
        dialog = ProblemsDialog(self, choices=self.fix_choices)
        if len(records) == 1:
            dialog.setWindowTitle(f"Mistakes in {records[0].title()}")
        dialog.song_chosen.connect(lambda record: self.select_records([record]))
        dialog.fix_requested.connect(self.fix_problems)
        dialog.ignore_requested.connect(self.set_ignored)
        dialog.rescan_requested.connect(self._rescan_from_problems)
        self._problems = dialog
        dialog.show()

        self._checked = {}

        def arrived(batch: list[tuple[Path, Any]]) -> None:
            rows = []
            for folder, result in batch:
                rows += self._problem_rows(by_folder[folder], result)
            dialog.add(rows)
            self.model.refresh(by_folder[folder] for folder, _ in batch)

        worker = Worker(
            lambda: jobs.run_in_pool(
                jobs.check, list(by_folder), jobs.default_workers(len(by_folder))
            )
        )
        worker.results.connect(arrived)
        self._start(
            worker, "Checking songs", len(by_folder), lambda _w: dialog.finish(len(by_folder))
        )

    def _problem_rows(self, record: SongRecord, result: Any) -> list[ProblemRow]:
        """Rows for the errors window from a song's check, updating its counts too.

        The result is kept, so the rows can be made again when Settings change or
        multipliers arrive. Settings decide the severity of checks that are not
        Bridge's, and checks turned off are left out. Star power multipliers out of
        range are added, if they are known yet.
        """
        self._checked[id(record)] = (record, result)
        rules = self.rules
        multipliers = [
            ProblemRow(record, record.title(), p.severity, p.code, p.message, p.instrument)
            for p in rules.multiplier_problems(record.multipliers)
        ]
        if record.audio_seconds is None:  # Not checked in the background yet.
            record.audio_seconds = length(song_audio(record.folder)) or None
        if record.audio_formats is None:
            record.audio_formats = audio_formats(record.folder)
        for own in rules.song_problems(record.value, record.audio_seconds, record.audio_formats):
            multipliers.append(
                ProblemRow(
                    record,
                    record.title(),
                    own.severity,
                    own.code,
                    own.message,
                    own.source,
                    # So it can be fixed, as the problems from the check are.
                    problem=jobs.Problem(own.severity, own.code, own.message, own.source)
                    if own.code in OWN_FIXES
                    else None,
                )
            )
        if isinstance(result, BaseException):
            message = jobs.describe(result)
            failed = ProblemRow(record, record.title(), "Error", "not-checked", message, "")
            return self._mark_ignored(record, [failed, *multipliers])
        # The same check as in the background, so its counts can be updated.
        record.found = tuple((p.severity, p.code, p.source, p.tick) for p in result)
        self._recount([record])
        rows = []
        for problem in result:
            severity = rules.severity(problem.code, problem.severity)
            if severity is None:  # Turned off in Settings.
                continue
            rows.append(
                ProblemRow(
                    record,
                    record.title(),
                    severity,
                    problem.code,
                    problem.message,
                    problem.source,
                    jobs.timestamp(problem.seconds),
                    problem.section,
                    problem,
                )
            )
        return self._mark_ignored(record, multipliers + rows)

    def _mark_ignored(self, record: SongRecord, rows: list[ProblemRow]) -> list[ProblemRow]:
        """The rows, with the issues ignored in this song marked."""
        ignored = self.ignores.of(record.folder)
        return [replace(row, ignored=True) if row.key in ignored else row for row in rows]

    def set_ignored(self, rows: Sequence[ProblemRow], ignored: bool) -> None:
        """Ignore issues in their songs, or stop ignoring them. Kept between runs.

        Ignored issues are not counted, so a song whose only issues are ignored
        shows no ❌ or ⚠️. The errors window still lists them, greyed out.
        """
        by_song: dict[int, tuple[SongRecord, list[ProblemRow]]] = {}
        for row in rows:
            if isinstance(row.song, SongRecord):
                by_song.setdefault(id(row.song), (row.song, []))[1].append(row)
        for record, found in by_song.values():
            self.ignores.set(record.folder, [row.key for row in found], ignored)
        records = [record for record, _ in by_song.values()]
        self._recount(records)
        self.model.refresh(records)
        self._refresh_problem_rows(records)
        self.update_status()

    def _refresh_problem_rows(self, records: Sequence[SongRecord]) -> None:
        """Update the open errors window for songs whose multipliers or values changed."""
        dialog = self._problems
        if dialog is None:
            return
        for record in records:
            if id(record) in self._checked:
                dialog.replace(record, self._problem_rows(*self._checked[id(record)]))

    # --- Rules for checks that are not Bridge's

    def read_rules(self) -> Rules:
        """The person's choices for checks that are not Bridge's, from Settings."""
        default = Rules()

        def number(key: str, fallback: float) -> float:
            try:
                return float(str(self.settings.value(key, fallback)))
            except ValueError:
                return fallback

        return Rules(
            severities={
                code: str(self.settings.value(f"checks/{code}", DEFAULT)) for code in OWN_CHECKS
            },
            multiplier_low=number("checks/multiplier_low", default.multiplier_low),
            multiplier_high=number("checks/multiplier_high", default.multiplier_high),
            multiplier_severity=str(
                self.settings.value("checks/multiplier_severity", default.multiplier_severity)
            ),
            length_tolerance_ms=round(
                number("checks/length_tolerance", default.length_tolerance_ms)
            ),
            length_severity=str(
                self.settings.value("checks/length_severity", default.length_severity)
            ),
            preview_seconds=number("checks/preview_seconds", default.preview_seconds),
            preview_severity=str(
                self.settings.value("checks/preview_severity", default.preview_severity)
            ),
            required=self._read_required(),
            audio_allowed=self._read_audio_allowed(default.audio_allowed),
            audio_severity=str(
                self.settings.value("checks/audio_severity", default.audio_severity)
            ),
        )

    def _read_audio_allowed(self, default: frozenset[str]) -> frozenset[str]:
        """The allowed audio formats from Settings, kept as a JSON list: ``["opus"]``."""
        saved = self.settings.value("checks/audio_allowed")
        if saved is None:
            return default
        try:
            codecs = json.loads(str(saved))
        except ValueError:
            return default
        if not isinstance(codecs, list):
            return default
        return frozenset(str(codec) for codec in codecs if codec in AUDIO_FORMATS)

    def _read_required(self) -> dict[str, str]:
        """The required fields from Settings, kept as JSON: ``{"album": "Error"}``."""
        try:
            saved = json.loads(str(self.settings.value("checks/required", "{}")))
        except ValueError:
            return {}
        if not isinstance(saved, dict):
            return {}
        return {
            str(key).lower(): severity
            for key, severity in saved.items()
            if severity in REQUIRED_SEVERITIES
        }

    def save_rules(self, rules: Rules) -> None:
        """Keep the choices, and count every song's mistakes again with them."""
        for code in OWN_CHECKS:
            self.settings.setValue(f"checks/{code}", rules.severities.get(code, DEFAULT))
        self.settings.setValue("checks/multiplier_low", rules.multiplier_low)
        self.settings.setValue("checks/multiplier_high", rules.multiplier_high)
        self.settings.setValue("checks/multiplier_severity", rules.multiplier_severity)
        self.settings.setValue("checks/length_tolerance", rules.length_tolerance_ms)
        self.settings.setValue("checks/length_severity", rules.length_severity)
        self.settings.setValue("checks/preview_seconds", rules.preview_seconds)
        self.settings.setValue("checks/preview_severity", rules.preview_severity)
        self.settings.setValue("checks/required", json.dumps(dict(rules.required)))
        self.settings.setValue("checks/audio_allowed", json.dumps(sorted(rules.audio_allowed)))
        self.settings.setValue("checks/audio_severity", rules.audio_severity)
        self.rules = rules
        self._recount(self.model.records)
        self.model.refresh(self.model.records)
        if self.proxy.sortColumn() == COLUMN_IDS["problems"]:
            self.proxy.resort()
        self._refresh_problem_rows([record for record, _ in self._checked.values()])
        self.update_status()

    def _recount(self, records: Iterable[SongRecord]) -> None:
        """Count errors and warnings again, with the rules and multipliers known now."""
        rules = self.rules
        for record in records:
            counts = rules.count(
                record.found,
                record.multipliers,
                record.value,
                record.audio_seconds,
                self.ignores.of(record.folder),
                record.audio_formats or (),
            )
            record.errors, record.warnings = counts if counts is not None else (None, None)

    # --- Fixing problems

    def fix_choices(self) -> dict[str, str]:
        """How to fix each kind of mistake that can be fixed, from Settings."""
        return {
            code: str(self.settings.value(f"fixes/{code}", default_fix(code)))
            for code in (*SAFE, *OWN_FIXES, *CHOICES)
        }

    def open_settings(self) -> None:
        """Show the Settings dialog, and keep what is chosen."""
        dialog = SettingsDialog(self, self.fix_choices(), self.rules)
        if not self.run_dialog(dialog):
            return
        for code, choice in dialog.choices().items():
            self.settings.setValue(f"fixes/{code}", choice)
        self.save_rules(dialog.rules())
        if self._problems is not None:
            self._problems._fill()  # The Fix column depends on the choices.

    def fix_problems(self, rows: Sequence[ProblemRow]) -> None:
        """Fix chosen problems, after a review and a confirmation, keeping the originals."""
        if not self._ensure_idle():
            return
        problems: dict[Path, list[jobs.Problem]] = {}
        records: dict[Path, SongRecord] = {}
        for row in rows:
            if isinstance(row.problem, jobs.Problem) and isinstance(row.song, SongRecord):
                problems.setdefault(row.song.folder, []).append(row.problem)
                records[row.song.folder] = row.song
        if not problems:
            return
        choices = tuple(sorted(self.fix_choices().items()))
        items = [(folder, tuple(found)) for folder, found in problems.items()]

        def reviewed(planned: list[tuple[FixItem, Any]]) -> None:
            review_items = []
            ready = []
            for item, result in planned:
                record = records[item[0]]
                if isinstance(result, BaseException):
                    error = jobs.describe(result)
                    review_items.append(ReviewItem(record.title(), error=error))
                    continue
                # Each fix can be unticked; files and what is not fixed are only shown.
                ticks: list[tuple[str, object]] = [
                    (_fix_line(problem, what, "Fix"), (item[0], problem))
                    for problem, what in result.fixed
                ]
                files = [_change_line(change) for change in result.changes]
                skipped = [_fix_line(problem, why, "Not fixed") for problem, why in result.skipped]
                created = sum(change.creates for change in result.changes)
                review_items.append(
                    ReviewItem(
                        record.title(),
                        files=len(result.changes),
                        created=created,
                        choices=ticks,
                        groups=[
                            ("Files that will change", files),
                            ("Will not be fixed", skipped),
                        ],
                    )
                )
                if result.changes:
                    ready.append(item)
            if not ready:
                details = "\n".join(
                    line for item in review_items for line in item.lines[:5] or [item.error or ""]
                )
                self.inform("Fix problems", f"Nothing needs changing.\n\n{details}")
                return
            backup = self.new_backup_folder()
            note = (
                f"{RELEASED_WARNING}\n\nOriginal files will be copied to {backup}. To undo "
                "these fixes later, use File ▸ Revert changes…"
            )
            review = ReviewDialog(self, "Fix problems", review_items, accept="Fix…", note=note)
            if not self.run_dialog(review):
                return
            if review.everything_kept:
                summary = files_summary(review.songs, review.files, review.created)
                self._confirm_fixes(choices, ready, records, backup, summary)
                return
            # Some were unticked: plan again for the rest, so the files counted, and
            # then changed, are only theirs.
            kept = set(review.kept())
            fewer = [
                (folder, tuple(p for p in found if (folder, p) in kept)) for folder, found in ready
            ]
            fewer = [(folder, found) for folder, found in fewer if found]
            if fewer:
                self._plan_fixes(choices, fewer, lambda again: replanned(again, backup))

        def replanned(planned: list[tuple[FixItem, Any]], backup: Path) -> None:
            ready = [item for item, result in planned if getattr(result, "changes", None)]
            if not ready:
                self.inform("Fix problems", "Nothing that is still ticked needs changing.")
                return
            results = [result for item, result in planned if item in ready]
            files = sum(len(result.changes) for result in results)
            created = sum(change.creates for result in results for change in result.changes)
            summary = files_summary(len(ready), files - created, created)
            self._confirm_fixes(choices, ready, records, backup, summary)

        self._plan_fixes(choices, items, reviewed)

    def _plan_fixes(
        self,
        choices: tuple[tuple[str, str], ...],
        items: list[FixItem],
        then: Callable[[list[tuple[FixItem, Any]]], None],
    ) -> None:
        """Work out what fixing would change, without changing anything, then go on."""
        planned: list[tuple[FixItem, Any]] = []

        def finished(worker: Worker) -> None:
            if not worker.cancelled:
                then(planned)

        worker = Worker(
            lambda: jobs.run_in_pool(jobs.FixJob(choices), items, jobs.default_workers(len(items)))
        )
        worker.results.connect(planned.extend)
        self._start(worker, "Planning fixes", len(items), finished)

    def _confirm_fixes(
        self,
        choices: tuple[tuple[str, str], ...],
        items: list[FixItem],
        records: dict[Path, SongRecord],
        backup: Path,
        summary: str,
    ) -> None:
        if confirm_irreversible(self, "Fix these problems?", summary, confirm="Fix", backup=backup):
            self._apply_fixes(choices, items, records, backup)

    def _apply_fixes(
        self,
        choices: tuple[tuple[str, str], ...],
        items: list[tuple[Path, tuple[jobs.Problem, ...]]],
        records: dict[Path, SongRecord],
        backup: Path,
    ) -> None:
        errors: list[str] = []
        fixed = 0

        def arrived(batch: list[tuple[tuple[Path, tuple[jobs.Problem, ...]], Any]]) -> None:
            nonlocal fixed
            changed = []
            for item, result in batch:
                record = records[item[0]]
                if isinstance(result, BaseException):
                    errors.append(f"{record.title()}: {jobs.describe(result)}")
                    continue
                fixed += len(result.fixed)
                backups.record(backup, "Fix problems", (c.entry() for c in result.changes))
                errors.extend(f"{record.title()}: {error}" for error in result.errors)
                for change in result.changes:
                    self.thumbnails.forget(change.path)
                record.reload()
                changed.append(record)
            self.model.refresh(changed)

        def finished(_worker: Worker) -> None:
            touched = list(records.values())
            self.inspector.refresh(images=True)
            self._recheck(touched)
            self.statusBar().showMessage(
                f"Fixed {fixed:,} problems. Originals are in {backup}", 10000
            )
            if errors:
                self.inform(
                    "Fix problems",
                    f"{len(errors):,} songs were not fixed:\n\n" + "\n".join(errors[:20]),
                    warning=True,
                )
            self._refresh_problems(touched)

        job = jobs.FixJob(choices, str(backup))
        worker = Worker(lambda: jobs.run_in_pool(job, items, jobs.default_workers(len(items))))
        worker.results.connect(arrived)
        self._start(worker, "Fixing", len(items), finished)

    def _refresh_problems(self, records: Sequence[SongRecord]) -> None:
        """Check songs again and show their problems in the open errors window."""
        dialog = self._problems
        if dialog is None or not records:
            return
        by_folder = {record.folder: record for record in records}

        def arrived(batch: list[tuple[Path, Any]]) -> None:
            for folder, result in batch:
                record = by_folder[folder]
                dialog.replace(record, self._problem_rows(record, result))
            self.model.refresh(by_folder[folder] for folder, _ in batch)

        worker = Worker(
            lambda: jobs.run_in_pool(
                jobs.check, list(by_folder), jobs.default_workers(len(by_folder))
            )
        )
        worker.results.connect(arrived)
        self._start(worker, "Checking again", len(by_folder), lambda _w: None)

    # --- Reverting

    def revert_changes(self) -> None:
        """Undo an earlier save, after a review and a confirmation."""
        dialog = RevertDialog(self, backups.runs(self.backup_folder), self.backup_folder)
        if not self.run_dialog(dialog):
            return
        run = dialog.chosen()
        if run is None or not self._ensure_idle():
            return
        steps = backups.plan_revert(run)
        by_folder: dict[Path, list[backups.Step]] = {}
        for step in steps:
            by_folder.setdefault(step.entry.path.parent, []).append(step)
        items = [
            ReviewItem(
                folder.name,
                [f"{step.entry.path.name}: {step.note}" for step in found],
                files=sum(step.edit is not None for step in found),
                created=sum(step.edit is not None and step.edit.creates for step in found),
            )
            for folder, found in by_folder.items()
        ]
        if not any(step.edit is not None for step in steps):
            lines = "\n".join(f"{s.entry.path}: {s.note}" for s in steps[:20])
            self.inform("Revert changes", f"Nothing can be reverted.\n\n{lines}")
            return
        when = run.time.strftime("%Y-%m-%d %H:%M")
        review = ReviewDialog(
            self, f"Revert: {run.title}, {when}", items, accept="Revert…", note=""
        )
        if not self.run_dialog(review):
            return
        backup = self.new_backup_folder()
        summary = files_summary(review.songs, review.files, review.created)
        if not confirm_irreversible(
            self, "Revert these changes?", summary, confirm="Revert", backup=backup
        ):
            return
        done = backups.revert(steps, backup, f"Revert {run.title}, {when}")
        errors = [f"{step.entry.path}: {error}" for step, error in done if error]
        by_path = {record.folder: record for record in self.model.records}
        touched = [by_path[folder] for folder in by_folder if folder in by_path]
        for step, _ in done:
            self.thumbnails.forget(step.entry.path)
        for record in touched:
            record.reload()
        self.songs_changed(touched)
        self.inspector.refresh(images=True)
        self._recheck(touched)
        self.statusBar().showMessage(f"Reverted {len(done) - len(errors):,} files", 10000)
        if errors:
            self.inform("Revert changes", "Some files were not reverted:\n\n" + "\n".join(errors))

    def reveal_selected(self) -> None:
        """Open the folder of the first selected song."""
        records = self.selected_records()
        if records:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(records[0].folder)))

    # --- Window events

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._may_discard("Quit"):
            event.ignore()
            return
        self.inspector.audio.stop()
        self._remember()
        self.stop_all()
        # The stack signals while it is destroyed, after this window is gone.
        with contextlib.suppress(RuntimeError, TypeError):  # Already done.
            self.undo_stack.cleanChanged.disconnect()
        event.accept()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        urls = event.mimeData().urls()
        if urls and Path(urls[0].toLocalFile()).is_dir():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls()
        if urls:
            self.open_folder(Path(urls[0].toLocalFile()))


def _data_size(size: int) -> str:
    """A size as Explorer shows it, such as "1.5 GB"."""
    return QLocale().formattedDataSize(size, 1, QLocale.DataSizeFormat.DataSizeTraditionalFormat)


def _fix_line(problem: jobs.Problem, what: str, verb: str) -> str:
    """A line of the fix review: the problem, where it is, and what happens."""
    where = f" at {jobs.timestamp(problem.seconds)}" if problem.seconds is not None else ""
    return f"{verb}: {problem.message}{where} ({problem.code}). {what}"


def _change_line(change: jobs.FileChange) -> str:
    """A line of the fix review for one file."""
    if change.creates:
        return f"{change.path.name}: new file"
    if change.removes:
        return f"{change.path.name}: removed, with a copy kept in the backup"
    details = "; ".join(change.changes[:6])
    more = f" and {len(change.changes) - 6} more" if len(change.changes) > 6 else ""
    return f"{change.path.name}: {details}{more}"


def _scan(folder: Path) -> Iterator[SongRecord]:
    for entry in scan(folder):
        error = jobs.describe(entry.error) if entry.error else None
        yield read_record(entry.path, entry.metadata, error)


def _plan_ini(record: SongRecord) -> tuple[SongRecord, FileEdit | None, str | None]:
    try:
        return record, edit_ini(record.folder, dict(record.staged), create=True), None
    except Exception as error:  # Shown in the review, and the song is left alone.
        return record, None, jobs.describe(error)


def _save(record: SongRecord, edit: FileEdit, backup: Path) -> tuple[SongRecord, str | None]:
    try:
        edit.save(backup=backup)
        return record, None
    except Exception as error:  # The song keeps its edits, and says why.
        return record, jobs.describe(error)
