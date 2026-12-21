"""The main window: the song list, the inspector, menus and background work."""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, Literal

from chartography.edit import FileEdit, edit_ini, replace_image, resize_images
from chartography.library import scan
from PySide6.QtCore import (
    QByteArray,
    QItemSelection,
    QItemSelectionModel,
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

from backbeat import jobs
from backbeat.dialogs import (
    AddFieldDialog,
    ExplicitDialog,
    ImageDialog,
    ProblemRow,
    ProblemsDialog,
    ReviewDialog,
    ReviewItem,
    confirm_irreversible,
    files_summary,
)
from backbeat.fields import label
from backbeat.inspector import Change, Inspector
from backbeat.songs import SongRecord, read_record
from backbeat.table import COLUMNS, RECORD_ROLE, THUMB, SongModel, SongProxy, Thumbnails
from backbeat.theme import apply_theme
from backbeat.workers import Worker

ANALYSIS_COLUMNS = {"instruments", "notes", "nps", "length"}


def default_backup_folder() -> Path:
    """Where originals are copied before they are changed."""
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"], "Backbeat", "backups")
    return Path.home() / ".local" / "share" / "backbeat" / "backups"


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
        self.settings = settings or QSettings("Backbeat", "Backbeat")
        self.root: Path | None = None
        self.auto_analyse = True
        self._task: Worker | None = None
        self._analysis: Worker | None = None
        self._problems: ProblemsDialog | None = None
        self.undo_stack = QUndoStack(self)
        self.undo_stack.cleanChanged.connect(lambda _clean: self.update_status())

        self.thumbnails = Thumbnails()
        self.model = SongModel(self.thumbnails, self)
        self.model.edit_requested.connect(
            lambda record, key, value: self.stage([(record, key, value)], f"Edit {label(key)}")
        )
        self.proxy = SongProxy(self)
        self.proxy.setSourceModel(self.model)

        self._build_list()
        self.inspector = Inspector()
        self.inspector.stage_requested.connect(self.stage)
        self.inspector.add_field_requested.connect(self.add_field)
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
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        table.setSortingEnabled(True)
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
        self.open_backups_action = a("Open backup folder", self.open_backup_folder)
        self.quit_action = a("&Quit", self.close, QKeySequence.StandardKey.Quit)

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

        self.explicit_action = a("Mark &explicit lyrics…", self.mark_explicit)
        self.resize_action = a("&Resize images…", lambda: self.change_images(None))
        self.album_action = a("Replace &album art…", lambda: self.change_images("album"))
        self.background_action = a("Replace &background…", lambda: self.change_images("background"))
        self.check_action = a("&Check for mistakes", self.check_songs)
        self.reveal_action = a("Open song &folder", self.reveal_selected, "Ctrl+E")

        self.dark_action = QAction("&Dark mode", self, checkable=True)
        self.dark_action.toggled.connect(self.set_dark)

    def _build_menus(self) -> None:
        bar = self.menuBar()
        file = bar.addMenu("&File")
        file.addActions([self.open_action, self.rescan_action, self.save_action])
        file.addSeparator()
        file.addActions([self.backup_action, self.open_backups_action])
        file.addSeparator()
        file.addAction(self.quit_action)
        edit = bar.addMenu("&Edit")
        edit.addActions([self.undo_action, self.redo_action])
        edit.addSeparator()
        edit.addActions([self.select_all_action, self.select_none_action, self.find_action])
        edit.addSeparator()
        edit.addActions([self.add_field_action, self.discard_action])
        songs = bar.addMenu("&Songs")
        self._add_song_actions(songs)
        view = bar.addMenu("&View")
        view.addAction(self.dark_action)
        self.columns_menu = view.addMenu("&Columns")
        self.columns_menu.aboutToShow.connect(lambda: self._fill_columns(self.columns_menu))

    def _add_song_actions(self, menu: QMenu) -> None:
        menu.addActions([self.explicit_action, self.check_action])
        menu.addSeparator()
        menu.addActions([self.resize_action, self.album_action, self.background_action])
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

    def _fill_columns(self, menu: QMenu) -> None:
        menu.clear()
        header = self.table.horizontalHeader()
        for number, column in enumerate(COLUMNS):
            action = menu.addAction(column.title or "Album art")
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
        header = self.settings.value("window/columns")
        if isinstance(header, QByteArray):
            self.table.horizontalHeader().restoreState(header)
            self.table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self.dark_action.setChecked(bool(self.settings.value("view/dark", True, type=bool)))
        self.set_dark(self.dark_action.isChecked())

    def _remember(self) -> None:
        self.settings.setValue("window/geometry", self.saveGeometry())
        self.settings.setValue("window/splitter", self.splitter.saveState())
        self.settings.setValue("window/columns", self.table.horizontalHeader().saveState())
        self.settings.sync()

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
        """A new folder for the originals of one save."""
        return self.backup_folder / datetime.now().strftime("%Y-%m-%d %H-%M-%S")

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
        self.inspector.set_records(self.selected_records())
        self.update_status()

    def _apply_search(self) -> None:
        self.proxy.set_search(self.search.text())
        self._selection_timer.start()
        self.update_status()

    def _focus_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()

    # --- Staging

    def stage(self, changes: Sequence[Change], text: str) -> None:
        """Stage edits as one step that can be undone."""
        changes = [change for change in changes if change[0].editable]
        if changes:
            self.undo_stack.push(StageCommand(self, changes, text))

    def songs_changed(self, records: Iterable[SongRecord]) -> None:
        """Show that songs changed."""
        self.model.refresh(records)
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
        changes: list[Change] = [
            (record, key, record.disk.get(key))
            for record in self.selected_records()
            for key in list(record.staged)
        ]
        if changes:
            self.stage(changes, "Discard edits")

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
        ):
            action.setEnabled(bool(selected) and not busy)
        self.add_field_action.setEnabled(bool(selected))
        self.discard_action.setEnabled(any(r.dirty for r in self.inspector.records))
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
        for worker in (self._task, self._analysis):
            if worker is not None:
                worker.cancel()
                worker.wait()
        self._task = None
        self._analysis = None
        self.analysis_label.setText("")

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

    def start_analysis(self) -> None:
        """Read the notes of every song in the background."""
        records = [
            record
            for record in self.model.records
            if record.scan_error is None and record.stats is None
        ]
        if not records:
            return
        by_chart = {record.chart: record for record in records}
        workers = jobs.default_workers(len(records))
        worker = Worker(
            lambda: jobs.run_in_pool(jobs.analyse, list(by_chart), workers), batch_seconds=0.25
        )
        self._analysis = worker
        self._analysed = 0

        def arrived(batch: list[tuple[Path, Any]]) -> None:
            changed = []
            for chart, result in batch:
                record = by_chart[chart]
                if isinstance(result, BaseException):
                    record.analysis_error = f"Notes could not be read: {jobs.describe(result)}"
                else:
                    record.stats = result
                changed.append(record)
            self._analysed += len(batch)
            self.analysis_label.setText(f"Reading notes {self._analysed:,} / {len(records):,}")
            self.model.refresh(changed)
            if any(record in self.inspector.records for record in changed):
                self.inspector.refresh_details()

        def finished() -> None:
            if self._analysis is worker:
                self._analysis = None
                self.analysis_label.setText("")
                column = self.proxy.sortColumn()
                if column >= 0 and COLUMNS[column].id in ANALYSIS_COLUMNS:
                    self.proxy.resort()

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
            jobs.fetch_word_list()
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
            self.stage(changes, "Mark explicit lyrics")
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
                elif result:
                    lines = [
                        change.path.name
                        + ": "
                        + ("new file" if change.creates else ", ".join(change.changes))
                        for change in result
                    ]
                    created = sum(change.creates for change in result)
                    items.append(
                        ReviewItem(record.title(), lines, files=len(result), created=created)
                    )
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
                if not isinstance(result, BaseException) and result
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
                    changed += len(result)
                    for change in result:
                        self.thumbnails.forget(change.path)
                record.reload()
                records.append(record)
            self.model.refresh(records)

        def finished(_worker: Worker) -> None:
            self.inspector.refresh(images=True)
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

    def check_songs(self) -> None:
        """Look for mistakes in the selected songs."""
        records = self.selected_records()
        if not records or not self._ensure_idle():
            return
        by_folder = {record.folder: record for record in records}
        dialog = ProblemsDialog(self)
        dialog.song_chosen.connect(lambda record: self.select_records([record]))
        self._problems = dialog
        dialog.show()

        def arrived(batch: list[tuple[Path, Any]]) -> None:
            rows = []
            for folder, result in batch:
                record = by_folder[folder]
                if isinstance(result, BaseException):
                    rows.append(
                        ProblemRow(
                            record,
                            record.title(),
                            "Error",
                            "not-checked",
                            jobs.describe(result),
                            "",
                        )
                    )
                    continue
                for problem in result:
                    rows.append(
                        ProblemRow(
                            record,
                            record.title(),
                            problem.severity,
                            problem.code,
                            problem.message,
                            problem.source,
                        )
                    )
            dialog.add(rows)

        worker = Worker(
            lambda: jobs.run_in_pool(
                jobs.check, list(by_folder), jobs.default_workers(len(by_folder))
            )
        )
        worker.results.connect(arrived)
        self._start(
            worker, "Checking songs", len(by_folder), lambda _w: dialog.finish(len(by_folder))
        )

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
