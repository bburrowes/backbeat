from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile
from conftest import Answers, open_pack, picture, snapshot, wait_idle
from PIL import Image
from PySide6.QtCore import QByteArray, QItemSelectionModel, QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QHeaderView, QLabel, QLineEdit, QMenu

from backbeat import backups, jobs
from backbeat.completion import KEY_ROLE, FieldCompleter
from backbeat.convert import Target
from backbeat.dialogs import ConvertAudioDialog, ReviewDialog, SettingsDialog, fix_label
from backbeat.inspector import MULT_COLUMN, TRACK_COLUMNS, ArtHeader
from backbeat.rules import (
    AUDIO_FORMAT,
    HIGH_MULTIPLIER,
    LATE_PREVIEW,
    LOW_MULTIPLIER,
    MISSING_FIELD,
    OFF,
    SONG_LENGTH,
)
from backbeat.table import (
    CHARTED_ROLE,
    COLUMN_IDS,
    COLUMNS,
    DIFFICULTY_COLOURS,
    ERROR_ICON,
    ICON_ROLE,
    ICONS,
    RICH_ROLE,
    WARNING_ICON,
    difficulty_icon,
)
from backbeat.window import MainWindow

NAMES = ["Bravo", "Alpha", "Charlie", "Delta", "Echo", "Foxtrot"]


def names(window: MainWindow) -> list[str]:
    return [
        window.proxy.index(row, 0).data(Qt.ItemDataRole.UserRole + 2).name
        for row in range(window.proxy.rowCount())
    ]


def click(
    qtbot: Any,
    window: MainWindow,
    row: int,
    modifier: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> None:
    index = window.proxy.index(row, COLUMN_IDS["name"])
    rect = window.table.visualRect(index)
    qtbot.mouseClick(window.table.viewport(), Qt.MouseButton.LeftButton, modifier, rect.center())


def selected(window: MainWindow) -> list[str]:
    window._selection_changed()
    return [record.name for record in window.selected_records()]


def by_name(window: MainWindow, name: str) -> Any:
    return next(record for record in window.model.records if record.name == name)


def select(window: MainWindow, *wanted: str) -> None:
    window.select_records([by_name(window, name) for name in wanted])
    window._selection_changed()


# --- Finding and showing songs


def test_scanning_finds_every_song(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    assert names(window) == NAMES
    delta = by_name(window, "Delta")
    assert not delta.has_ini and delta.artist == "Wu"
    assert by_name(window, "Echo").format == "mid"
    assert not window.model.records[5].editable
    assert "6 songs" in window.status_label.text()


def test_shift_ctrl_click_and_select_all(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    click(qtbot, window, 0)
    click(qtbot, window, 2, Qt.KeyboardModifier.ShiftModifier)
    assert selected(window) == ["Bravo", "Alpha", "Charlie"]
    click(qtbot, window, 4, Qt.KeyboardModifier.ControlModifier)
    assert selected(window) == ["Bravo", "Alpha", "Charlie", "Echo"]
    click(qtbot, window, 1, Qt.KeyboardModifier.ControlModifier)
    assert selected(window) == ["Bravo", "Charlie", "Echo"]
    window.table.setFocus()
    QTest.keyClick(window.table, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    assert selected(window) == NAMES
    QTest.keyClick(window.table, Qt.Key.Key_Down)
    QTest.keyClick(window.table, Qt.Key.Key_Up, Qt.KeyboardModifier.ShiftModifier)
    assert len(selected(window)) == 2


def test_ctrl_a_in_a_text_box_selects_its_text(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    select(window, "Alpha")
    edit = window.inspector.rows["name"].edit
    edit.setFocus()
    QTest.keyClick(edit, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    assert edit.selectedText() == "Alpha"
    assert selected(window) == ["Alpha"]
    window.select_all_action.trigger()
    assert len(selected(window)) == 6


def test_sorting_is_numeric_with_blanks_last(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    column = COLUMN_IDS["diff_guitar"]
    window.table.sortByColumn(column, Qt.SortOrder.AscendingOrder)
    assert names(window)[:3] == ["Charlie", "Bravo", "Alpha"]  # 2, 4, 10: not as text.
    window.table.sortByColumn(column, Qt.SortOrder.DescendingOrder)
    assert names(window)[:3] == ["Alpha", "Bravo", "Charlie"]
    assert set(names(window)[3:]) == {"Delta", "Echo", "Foxtrot"}  # -1 and missing are blank.
    window.table.sortByColumn(COLUMN_IDS["year"], Qt.SortOrder.DescendingOrder)
    assert names(window)[:2] == ["Bravo", "Alpha"]
    window.table.sortByColumn(COLUMN_IDS["name"], Qt.SortOrder.AscendingOrder)
    assert names(window) == ["Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot"]


def test_a_third_click_goes_back_to_folder_order(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    open_pack(qtbot, window, pack)
    window.show()
    found = names(window)
    header = window.table.horizontalHeader()
    column = COLUMN_IDS["diff_guitar"]
    where = QPoint(header.sectionViewportPosition(column) + 5, header.height() // 2)
    orders = []
    for _ in range(3):
        QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=where)
        orders.append((window.proxy.sortColumn(), names(window)))
    assert orders[0][0] == orders[1][0] == column
    assert orders[0][1] != orders[1][1]  # Ascending, then descending.
    assert orders[2] == (-1, found)  # Then back to folder order.
    assert header.sortIndicatorSection() == -1

    window.table.sortByColumn(COLUMN_IDS["name"], Qt.SortOrder.DescendingOrder)
    assert names(window) != found
    window.folder_order_action.trigger()
    assert names(window) == found


def test_search_hides_songs_and_drops_them_from_the_selection(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    open_pack(qtbot, window, pack)
    window.select_all()
    window.search.setText("zed")
    window._apply_search()
    assert names(window) == ["Bravo"]
    assert selected(window) == ["Bravo"]
    window.search.setText("")
    window._apply_search()
    assert len(names(window)) == 6


def test_edits_reach_the_right_songs_after_sorting_and_searching(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    open_pack(qtbot, window, pack)
    window.table.sortByColumn(COLUMN_IDS["name"], Qt.SortOrder.DescendingOrder)
    window.search.setText("song")  # Only the folders named "A song", "B song" and "C song".
    window._apply_search()
    assert names(window) == ["Charlie", "Bravo", "Alpha"]
    click(qtbot, window, 0)
    click(qtbot, window, 1, Qt.KeyboardModifier.ShiftModifier)
    window._selection_changed()
    window.inspector.apply("genre", "Metal", "Set Genre")
    staged = {record.name for record in window.model.records if record.dirty}
    assert staged == {"Charlie", "Bravo"}


# --- Editing and saving


def test_bulk_edit_undo_and_save(
    qtbot: Any, window: MainWindow, pack: Path, tmp_path: Path, answers: Answers
) -> None:
    open_pack(qtbot, window, pack)
    window.select_all()
    window._selection_changed()
    window.inspector.apply("genre", "Rock", "Set Genre")
    window.inspector.apply("year", None, "Remove Year")
    dirty = {record.name for record in window.dirty_records()}
    assert dirty == {"Bravo", "Alpha", "Charlie", "Delta", "Echo"}  # Not the broken one.
    assert window.isWindowModified()
    window.undo_stack.undo()
    window.undo_stack.undo()
    assert not window.dirty_records()
    window.undo_stack.redo()
    window.undo_stack.redo()

    window.save()
    wait_idle(qtbot, window)
    assert not window.dirty_records()
    assert answers.asked[-1]["default"] == "Cancel"
    assert "2 files" not in answers.asked[-1]["text"]
    assert "4 files will be changed and 1 file created, in 5 songs." in answers.asked[-1]["text"]
    assert (pack / "A song" / "song.ini").read_bytes() == (
        b"[song]\r\nname = Bravo\r\nartist = Zed\r\ndiff_guitar = 4\r\ngenre = Rock\r\n"
    )
    assert (pack / "C song" / "song.ini").read_bytes() == (
        "[song]\nname = Charlie\nartist = Bj\u00f6rk\ndiff_guitar = 2\ngenre = Rock\n".encode(
            "cp1252"
        )
    )
    assert (pack / "D no ini" / "song.ini").read_bytes() == (
        b"[song]\r\nname = Delta\r\nartist = Wu\r\ngenre = Rock\r\n"
    )
    assert (pack / "F broken ini" / "song.ini").read_bytes() == b"name = Foxtrot\n"
    backups = [  # The originals, not the record of what was changed.
        path
        for path in (tmp_path / "backups").rglob("*")
        if path.is_file() and path.name != "changes.json"
    ]
    assert sorted(path.parent.name for path in backups) == ["A song", "B song", "C song", "E midi"]
    assert window.undo_stack.count() == 0
    assert by_name(window, "Delta").has_ini


def test_cancelling_the_confirmation_changes_nothing(
    qtbot: Any, window: MainWindow, pack: Path, tmp_path: Path, answers: Answers
) -> None:
    open_pack(qtbot, window, pack)
    before = snapshot(pack)
    window.select_all()
    window._selection_changed()
    window.inspector.apply("genre", "Rock", "Set Genre")
    answers.confirm = False
    window.save()
    wait_idle(qtbot, window)
    assert snapshot(pack) == before
    assert len(window.dirty_records()) == 5
    assert answers.asked[-1]["default"] == "Cancel"
    assert "File ▸ Revert changes" in answers.asked[-1]["text"]

    source = tmp_path / "art.png"
    picture(source, (800, 800))
    answers.before_dialog = lambda dialog: (
        getattr(dialog, "kind", None) and dialog.set_source(source)
    )
    window.change_images("album")
    wait_idle(qtbot, window)
    window.change_images(None)
    wait_idle(qtbot, window)
    assert snapshot(pack) == before
    assert not (tmp_path / "backups").exists()
    assert [ask["confirm"] for ask in answers.asked] == ["Save", "Replace", "Resize"]


def test_reviewing_without_accepting_changes_nothing(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    open_pack(qtbot, window, pack)
    before = snapshot(pack)
    select(window, "Alpha")
    window.inspector.apply("genre", "Rock", "Set Genre")
    answers.dialogs = False
    window.save()
    wait_idle(qtbot, window)
    assert snapshot(pack) == before and not answers.asked


def test_a_file_changed_on_disk_is_not_overwritten(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    open_pack(qtbot, window, pack)
    select(window, "Alpha", "Bravo")
    window.inspector.apply("genre", "Rock", "Set Genre")
    ini = pack / "B song" / "song.ini"
    answers.before_dialog = lambda _dialog: ini.write_bytes(b"[song]\nname = Changed\n")
    window.save()
    wait_idle(qtbot, window)
    alpha = by_name(window, "Alpha")
    assert alpha.dirty and "changed since" in (alpha.save_error or "")
    assert ini.read_bytes() == b"[song]\nname = Changed\n"
    assert not by_name(window, "Bravo").dirty
    assert answers.told and "not saved" in answers.told[-1][0]


def test_editing_a_cell_can_be_undone(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    index = window.proxy.index(1, COLUMN_IDS["artist"])
    assert window.proxy.setData(index, "Someone")
    alpha = by_name(window, "Alpha")
    assert alpha.value("artist") == "Someone"
    assert index.data(Qt.ItemDataRole.BackgroundRole) is not None
    window.undo_stack.undo()
    assert not alpha.dirty
    broken = window.proxy.index(5, COLUMN_IDS["artist"])
    assert not window.proxy.flags(broken) & Qt.ItemFlag.ItemIsEditable


def test_mixed_values_in_the_inspector(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    select(window, "Alpha", "Bravo")
    row = window.inspector.rows["year"]
    assert row.edit.text() == "" and row.edit.placeholderText() == "Multiple values (2)"
    assert window.inspector.rows["diff_guitar"].edit.placeholderText().startswith("Multiple")
    assert window.inspector.rows["genre"].edit.placeholderText() == "Not set"
    row.edit.setFocus()
    QTest.keyClicks(row.edit, "2020")
    QTest.keyClick(row.edit, Qt.Key.Key_Tab)
    assert by_name(window, "Alpha").value("year") == "2020"
    assert by_name(window, "Bravo").value("year") == "2020"
    assert row.edit.property("staged") is True


def test_escape_puts_back_the_value(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    select(window, "Alpha")
    edit = window.inspector.rows["name"].edit
    edit.setFocus()
    QTest.keyClicks(edit, "xyz")
    QTest.keyClick(edit, Qt.Key.Key_Escape)
    window.table.setFocus()
    assert edit.text() == "Alpha" and not by_name(window, "Alpha").dirty


def test_opening_another_folder_asks_first(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    open_pack(qtbot, window, pack)
    select(window, "Alpha")
    window.inspector.apply("genre", "Rock", "Set Genre")
    answers.confirm = False
    assert not window.open_folder(pack)
    assert by_name(window, "Alpha").dirty
    assert answers.asked[-1]["confirm"] == "Discard edits"
    assert "no backup" in answers.asked[-1]["text"]
    answers.confirm = True
    open_pack(qtbot, window, pack)
    assert not window.dirty_records()


def test_discarding_selected_edits_can_be_undone(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    open_pack(qtbot, window, pack)
    select(window, "Alpha", "Bravo")
    window.inspector.apply("genre", "Rock", "Set Genre")
    select(window, "Alpha")
    window.discard_selected()
    assert not by_name(window, "Alpha").dirty and by_name(window, "Bravo").dirty
    window.undo_stack.undo()
    assert by_name(window, "Alpha").dirty


def test_a_damaged_chart_is_listed_with_its_error(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    (pack / "A song" / "notes.chart").write_bytes(b"this is not a chart")
    open_pack(qtbot, window, pack)
    bravo = by_name(window, "Bravo")
    assert bravo.scan_error and bravo.editable


# --- Background work and bulk actions


def icon(window: MainWindow, record: Any) -> str:
    row = window.proxy.mapFromSource(window.model.index(window.model.row_of(record) or 0, 0)).row()
    return str(window.proxy.index(row, COLUMN_IDS["problems"]).data())


def test_the_side_panel_plays_the_selected_songs_audio(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    from test_audio import Card, tone

    tone(pack / "A song" / "song.ogg", 0.25, 1.0)
    ini = pack / "A song" / "song.ini"
    ini.write_bytes(ini.read_bytes() + b"preview_start_time = 400\r\n")
    open_pack(qtbot, window, pack)
    card = Card()
    audio = window.inspector.audio
    audio._stream = lambda: card  # Nothing is heard in tests.
    select(window, "Bravo")
    assert audio.isVisible()
    audio.toggle()
    assert audio.player is not None and audio.player.playing
    assert audio.player.position == pytest.approx(0.4)  # From song.ini's preview_start_time.
    assert audio.seek_bar.marker == 400
    window.inspector.refresh()  # The same song: it keeps playing.
    assert audio.player is not None and audio.player.playing
    # Editing the preview start moves the marker, but not while it plays.
    window.inspector.apply("preview_start_time", "700", "Set Preview start")
    assert audio.seek_bar.marker == 700 and audio.player.position < 0.6
    audio.toggle()  # Paused: the next edit moves where it plays from too.
    window.inspector.apply("preview_start_time", "200", "Set Preview start")
    assert audio.seek_bar.marker == 200 and audio.player.position == pytest.approx(0.2)
    window.undo_stack.undo()  # Undoing an edit moves it back.
    assert audio.seek_bar.marker == 700 and audio.player.position == pytest.approx(0.7)
    audio.toggle()
    select(window, "Alpha")  # No audio: the player stops and hides.
    assert audio.player is None and card.streams[0].closed and not audio.isVisible()
    # The chosen sound card is remembered by name.
    window.set_audio_device("Speakers")
    assert window.audio_device == "Speakers"
    window.set_audio_device("")
    assert window.audio_device == ""


def test_tags_in_metadata_are_drawn_as_formatting(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    ini = pack / "A song" / "song.ini"
    ini.write_bytes(ini.read_bytes() + b"charter = <color=#00ff00><b>Me</b></color>\r\n")
    open_pack(qtbot, window, pack)
    window.resize(1400, 600)
    bravo = by_name(window, "Bravo")
    row = window.proxy.mapFromSource(window.model.index(window.model.row_of(bravo) or 0, 0)).row()
    cell = window.proxy.index(row, COLUMN_IDS["charter"])
    assert cell.data() == "Me"  # Sorting and searching still use the plain text.
    assert cell.data(RICH_ROLE) == '<span style="color:#00ff00"><b>Me</b></span>'
    assert window.proxy.index(row, COLUMN_IDS["name"]).data(RICH_ROLE) is None  # No tags.
    # The cell really is drawn green.
    window.table.scrollTo(cell)
    QTest.qWait(50)
    picture = window.table.viewport().grab(window.table.visualRect(cell)).toImage()
    colours = {
        picture.pixelColor(x, y).name()
        for x in range(picture.width())
        for y in range(picture.height())
    }
    assert any(
        int(c[1:3], 16) < 80 and int(c[3:5], 16) > 180 and int(c[5:7], 16) < 80 for c in colours
    )
    # The side panel's title shows the formatting too.
    ini_name = pack / "A song" / "song.ini"
    ini_name.write_bytes(ini_name.read_bytes().replace(b"name = Bravo", b"name = <i>Bravo</i>"))
    open_pack(qtbot, window, pack)
    select(window, "Bravo")
    assert window.inspector.title.text() == "Zed - <i>Bravo</i>"


def test_every_icon_is_bundled() -> None:
    folders = {column.icons for column in COLUMNS if column.icons}
    assert len(folders) == 8
    for folder in folders:
        names = {path.stem for path in (ICONS / folder).glob("*.png")}
        assert names == {*map(str, range(19)), "Unspecified"}, folder


def test_difficulty_ratings_show_icons(qtbot: Any, window: MainWindow, pack: Path) -> None:
    assert [difficulty_icon(t) for t in ("", " ", "-1", "0", "18", "18.0", "19", "4.5", "x")] == [
        None, None, None, "0", "18", "18", "Unspecified", "Unspecified", "Unspecified",
    ]  # fmt: skip
    ini = pack / "C song" / "song.ini"
    ini.write_bytes(ini.read_bytes() + b"diff_drums = 25\n")
    open_pack(qtbot, window, pack)
    window.resize(1400, 600)
    guitar, drums = COLUMN_IDS["diff_guitar"], COLUMN_IDS["diff_drums"]

    def cell(name: str, column: int) -> Any:
        record = by_name(window, name)
        row = window.proxy.mapFromSource(window.model.index(window.model.row_of(record) or 0, 0))
        return window.proxy.index(row.row(), column)

    assert cell("Alpha", guitar).data(ICON_ROLE) == ("5-Fret Guitar", "10")
    assert cell("Charlie", drums).data(ICON_ROLE) == ("Drums", "Unspecified")  # Above 18.
    assert cell("Echo", guitar).data(ICON_ROLE) is None  # -1: no rating.
    assert cell("Delta", guitar).data(ICON_ROLE) is None  # Not set.
    assert "difficulty: 10" in cell("Alpha", guitar).data(Qt.ItemDataRole.ToolTipRole)
    # The icon is drawn: the cell is no longer one plain colour.
    window.table.scrollTo(cell("Alpha", guitar))
    QTest.qWait(50)
    target = cell("Alpha", guitar)
    picture = window.table.viewport().grab(window.table.visualRect(target)).toImage()
    colours = {
        picture.pixelColor(x, y).name()
        for x in range(0, picture.width(), 2)
        for y in range(0, picture.height(), 2)
    }
    assert len(colours) > 10


def test_every_column_is_centred_and_explicit_is_shown(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    open_pack(qtbot, window, pack)
    centre = int(Qt.AlignmentFlag.AlignCenter)
    for column in range(len(COLUMNS)):
        index = window.proxy.index(0, column)
        assert index.data(Qt.ItemDataRole.TextAlignmentRole) == centre, COLUMNS[column].id
    assert not window.table.horizontalHeader().isSectionHidden(COLUMN_IDS["explicit_lyrics"])
    # Columns without header text still have their own names in the column menu.
    window._fill_columns(window.columns_menu)
    names = [action.text() for action in window.columns_menu.actions()]
    assert names[:2] == ["Errors and warnings", "Album art"]
    assert len(set(names)) == len(names)


def test_column_layout_is_kept_by_name(qtbot: Any, tmp_path: Path, answers: Answers) -> None:
    settings = QSettings(str(tmp_path / "layout.ini"), QSettings.Format.IniFormat)
    # Qt's own state, saved by older versions, which puts widths on the wrong columns.
    settings.setValue("window/columns", QByteArray(b"old state"))
    saved = [
        {"id": "format", "position": 1, "width": 61, "hidden": False},
        {"id": "explicit_lyrics", "position": 3, "width": 75, "hidden": False},
        {"id": "diff_drums", "position": 12, "width": 56, "hidden": True},
        {"id": "gone", "position": 0, "width": 500, "hidden": False},  # No longer exists.
        {"id": "problems", "position": 0, "width": 400, "hidden": False},  # Fixed width.
    ]
    settings.setValue("window/column_layout", json.dumps(saved))
    window = MainWindow(settings)
    qtbot.addWidget(window)
    header = window.table.horizontalHeader()

    def width(column_id: str) -> int:
        return header.sectionSize(COLUMN_IDS[column_id])

    assert width("format") == 61 and width("explicit_lyrics") == 75
    assert width("instruments") == COLUMNS[COLUMN_IDS["instruments"]].width  # Not saved.
    assert width("problems") == COLUMNS[COLUMN_IDS["problems"]].width
    assert header.isSectionHidden(COLUMN_IDS["diff_drums"])
    assert not header.isSectionHidden(COLUMN_IDS["explicit_lyrics"])
    assert header.visualIndex(COLUMN_IDS["format"]) < header.visualIndex(COLUMN_IDS["name"])
    assert settings.value("window/columns") is None  # The old state is dropped.

    # Saving and restoring gives the same layout back.
    header.resizeSection(COLUMN_IDS["year"], 99)
    window._remember()
    again = MainWindow(settings)
    qtbot.addWidget(again)
    assert again._column_layout() == window._column_layout()


def test_album_art_is_redrawn_once_its_thumbnail_is_read(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    open_pack(qtbot, window, pack)
    changed: list[tuple[int, int]] = []
    window.model.dataChanged.connect(
        lambda first, last, roles=(): changed.append((first.column(), last.column()))
    )
    bravo = by_name(window, "Bravo")
    art = window.model.index(window.model.row_of(bravo) or 0, COLUMN_IDS["art"])
    window.thumbnails.forget(bravo.album_art)
    assert art.data(Qt.ItemDataRole.DecorationRole) is None  # Starts reading it.
    column = COLUMN_IDS["art"]
    # The art's own cell must be told, or it stays blank until the row is repainted.
    qtbot.waitUntil(lambda: (column, column) in changed, timeout=10000)
    assert art.data(Qt.ItemDataRole.DecorationRole) is not None


def test_songs_with_mistakes_show_an_icon(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    # Audio and a charter leave no errors. Alpha is then clean, and Bravo has a
    # background that cannot be read, which is a warning.
    for folder in ("A song", "B song"):
        (pack / folder / "song.ogg").write_bytes(b"")
        ini = pack / folder / "song.ini"
        ini.write_bytes(ini.read_bytes() + b"charter = Me\n")
    (pack / "A song" / "background.png").write_bytes(b"not a picture")
    open_pack(qtbot, window, pack)
    assert COLUMN_IDS["problems"] == 0  # On the left of the list.
    assert not hasattr(window, "problem_filter")  # No filter bar.
    bravo, delta = by_name(window, "Bravo"), by_name(window, "Delta")
    assert icon(window, delta) == ""  # Not checked yet.
    window.start_analysis()
    assert window.analysis_progress.isVisible()  # Checking shows its progress.
    assert window.analysis_progress.maximum() == 6
    qtbot.waitUntil(lambda: not window.analysing, timeout=60000)
    assert not window.analysis_progress.isVisible()
    for record in window.model.records:
        assert record.errors is not None and record.warnings is not None
        wanted = "\u274c" if record.errors else ("\u26a0\ufe0f" if record.warnings else "")
        assert icon(window, record) == wanted
    assert icon(window, delta) == "\u274c"  # No song.ini, and no audio.
    assert bravo.errors == 0 and bravo.warnings and icon(window, bravo) == "\u26a0\ufe0f"
    alpha = by_name(window, "Alpha")
    assert alpha.errors == alpha.warnings == 0 and icon(window, alpha) == ""
    # Sorting by the icons puts errors first, then warnings.
    window.table.sortByColumn(COLUMN_IDS["problems"], Qt.SortOrder.AscendingOrder)
    shown = [window.proxy.index(row, 0).data() for row in range(window.proxy.rowCount())]
    assert shown == sorted(shown, key=lambda text: {"\u274c": 0, "\u26a0\ufe0f": 1}.get(text, 2))

    # Saving a song checks it again, so its icon stays right.
    select(window, "Alpha")
    window.inspector.apply("genre", "Rock", "Set Genre")
    window.save()
    wait_idle(qtbot, window)
    qtbot.waitUntil(lambda: not window.analysing and alpha.errors is not None, timeout=60000)


def test_analysis_fills_in_notes(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    window.start_analysis()
    qtbot.waitUntil(lambda: not window.analysing, timeout=60000)
    bravo = by_name(window, "Bravo")
    assert bravo.stats is not None and bravo.stats.notes == 4
    assert bravo.stats.instruments == ("Guitar",)
    # Average NPS is shown beside the other counts: 4 notes over 1.5 seconds.
    select(window, "Bravo")
    tracks = window.inspector.tracks
    assert tracks.headerItem().text(TRACK_COLUMNS.index("Avg NPS")) == "Avg NPS"
    assert tracks.topLevelItem(0).text(TRACK_COLUMNS.index("Avg NPS")) == "2.7"
    # Notes and peak NPS are per instrument, on Expert, and hidden until chosen.
    assert "notes" not in COLUMN_IDS and "nps" not in COLUMN_IDS
    for column in ("notes_guitar", "nps_guitar", "notes_drums", "nps_ghl_bass"):
        assert window.table.isColumnHidden(COLUMN_IDS[column])
    row = window.proxy.mapFromSource(window.model.index(window.model.row_of(bravo) or 0, 0)).row()
    assert window.proxy.index(row, COLUMN_IDS["notes_guitar"]).data() == "4"
    assert window.proxy.index(row, COLUMN_IDS["nps_guitar"]).data() == "2"
    assert window.proxy.index(row, COLUMN_IDS["notes_drums"]).data() == ""  # No drums.
    assert (
        window.model.headerData(
            COLUMN_IDS["nps_guitar"], Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole
        )
        == "Guitar NPS"
    )
    window.table.sortByColumn(COLUMN_IDS["notes_guitar"], Qt.SortOrder.DescendingOrder)
    assert names(window)[-1] == "Echo"  # No notes, so blank.


def test_charted_difficulties_are_drawn_for_each_instrument(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    chart = pack / "A song" / "notes.chart"  # Bravo: Expert guitar, and now Hard.
    chart.write_bytes(chart.read_bytes() + b"[HardSingle]\n{\n  0 = N 0 0\n  192 = N 1 0\n}\n")
    open_pack(qtbot, window, pack)
    window.start_analysis()
    qtbot.waitUntil(lambda: not window.analysing, timeout=60000)
    bravo = by_name(window, "Bravo")
    column = COLUMN_IDS["charted_guitar"]
    # One for each instrument, hidden until chosen.
    for name in ("charted_guitar", "charted_bass", "charted_drums", "charted_ghl_bass"):
        assert window.table.isColumnHidden(COLUMN_IDS[name])
    header = Qt.ItemDataRole.DisplayRole
    assert window.model.headerData(column, Qt.Orientation.Horizontal, header) == "Guitar diffs"
    # Vocals have note columns too, but no difficulties or star power to show.
    for name in (
        "notes_vocals",
        "nps_vocals",
        "notes_harmonies",
        "nps_harmonies",
        "diff_drums_real",
    ):
        assert window.table.isColumnHidden(COLUMN_IDS[name])
    assert "charted_vocals" not in COLUMN_IDS and "sp_vocals" not in COLUMN_IDS

    row = window.proxy.mapFromSource(window.model.index(window.model.row_of(bravo) or 0, 0)).row()
    cell = window.proxy.index(row, column)
    assert cell.data(CHARTED_ROLE) == (False, False, True, True)  # Easy, Medium, Hard, Expert.
    assert cell.data() == "H X"  # Expert is X, so it is not taken for Easy.
    assert cell.data(Qt.ItemDataRole.ToolTipRole) == (
        "Guitar: Hard, Expert charted. Not charted: Easy, Medium"
    )
    assert window.proxy.index(row, COLUMN_IDS["charted_drums"]).data(CHARTED_ROLE) is None

    # Drawn as badges: Hard red and Expert purple filled in, Easy and Medium not.
    window.table.setColumnHidden(column, False)
    window.table.setColumnWidth(column, 110)
    window.table.scrollTo(cell)
    rect = window.table.visualRect(cell)
    image = window.table.viewport().grab(rect).toImage()
    colours = {
        image.pixelColor(x, y).name() for x in range(image.width()) for y in range(image.height())
    }
    for difficulty, filled in zip(DIFFICULTY_COLOURS, (False, False, True, True), strict=True):
        assert (difficulty.name() in colours) == filled

    # Sorted with the most difficulties first, and songs not charted on it last.
    window.table.sortByColumn(column, Qt.SortOrder.DescendingOrder)
    assert names(window)[0] == "Bravo" and names(window)[-1] == "Echo"


def work_out_multipliers(qtbot: Any, window: MainWindow) -> None:
    window.start_multipliers()
    qtbot.waitUntil(lambda: not window.working_out_multipliers, timeout=60000)


class FeedSpy:
    """Stands in for ``jobs.run_from_feed``: notes what would be worked out, in order."""

    def __init__(self) -> None:
        self.fed: list[Path] = []

    def __call__(self, function: Any, feed: jobs.Feed[Path], workers: int, **_: Any) -> Any:
        taken = []
        while (chart := feed.take()) is not None:
            taken.append(chart)
        self.fed += taken
        return iter([(chart, {}) for chart in taken])  # Nothing charted, as far as it knows.


def test_multipliers_are_worked_out_in_the_background(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    chart = pack / "A song" / "notes.chart"
    chart.write_bytes(chart.read_bytes() + b"[HardSingle]\n{\n  0 = N 0 0\n  192 = N 1 0\n}\n")
    window.auto_analyse = True  # As after any scan, outside tests.
    open_pack(qtbot, window, pack)
    qtbot.waitUntil(lambda: not window.analysing, timeout=60000)
    qtbot.waitUntil(lambda: not window.working_out_multipliers, timeout=60000)
    bravo = by_name(window, "Bravo")
    # Every difficulty, with no button to press.
    assert set(bravo.multipliers) == {("Guitar", "Expert"), ("Guitar", "Hard")}
    assert bravo.multipliers_done and all(r.multipliers_done for r in window.model.records)
    select(window, "Bravo")
    inspector = window.inspector
    assert not hasattr(inspector, "multiplier_button")
    # The difficulty only applies to drawing a path, so it sits with that button.
    assert inspector.difficulty.parent() is inspector.path_row
    assert all(inspector.tracks.topLevelItem(n).text(MULT_COLUMN).endswith("x") for n in range(2))
    # Expert's multiplier is a column, for each instrument.
    row = window.proxy.mapFromSource(window.model.index(window.model.row_of(bravo) or 0, 0)).row()
    shown = window.proxy.index(row, COLUMN_IDS["sp_guitar"]).data()
    assert shown == f"{bravo.multipliers[('Guitar', 'Expert')]:.3f}x"
    assert window.proxy.index(row, COLUMN_IDS["sp_bass"]).data() == ""
    assert not window.table.isColumnHidden(COLUMN_IDS["sp_drums"])
    assert window.table.isColumnHidden(COLUMN_IDS["sp_keys"])


def test_saved_multipliers_are_used_until_the_chart_changes(
    qtbot: Any, window: MainWindow, pack: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_pack(qtbot, window, pack)
    work_out_multipliers(qtbot, window)
    before = {r.chart: dict(r.multipliers) for r in window.model.records}
    assert window.multiplier_file.exists()

    def forget() -> None:
        for record in window.model.records:
            record.multipliers.clear()
            record.multipliers_done = False

    spy = FeedSpy()
    monkeypatch.setattr(jobs, "run_from_feed", spy)
    forget()
    work_out_multipliers(qtbot, window)
    assert spy.fed == []  # Every song was saved, even one with nothing charted.
    assert {r.chart: r.multipliers for r in window.model.records} == before

    # A new name keeps the saved ones. A changed chart or star power note does not.
    alpha, bravo = by_name(window, "Alpha"), by_name(window, "Bravo")
    alpha.disk["name"] = "Renamed"
    bravo.disk["multiplier_note"] = "116"
    charlie = by_name(window, "Charlie").chart
    charlie.write_bytes(charlie.read_bytes() + b"\n")
    spy.fed.clear()
    forget()
    work_out_multipliers(qtbot, window)
    # Bravo is in A song, Alpha in B song.
    assert sorted(chart.parent.name for chart in spy.fed) == ["A song", "C song"]


def test_saving_works_out_only_songs_whose_score_can_change(
    qtbot: Any, window: MainWindow, pack: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_pack(qtbot, window, pack)
    work_out_multipliers(qtbot, window)
    spy = FeedSpy()
    monkeypatch.setattr(jobs, "run_from_feed", spy)
    select(window, "Alpha", "Bravo")
    window.inspector.apply("genre", "Rock", "Set Genre")
    window.save()
    wait_idle(qtbot, window)
    qtbot.waitUntil(lambda: not window.working_out_multipliers, timeout=60000)
    assert spy.fed == []  # Saved ones still match: the genre cannot change a score.
    assert all(record.multipliers_done for record in window.model.records)

    select(window, "Bravo")
    window.inspector.apply("multiplier_note", "116", "Set star power note")
    window.save()
    wait_idle(qtbot, window)
    qtbot.waitUntil(lambda: not window.working_out_multipliers, timeout=60000)
    assert [chart.parent.name for chart in spy.fed] == ["A song"]


def test_rescanning_selected_songs_reads_and_works_them_out_again(
    qtbot: Any, window: MainWindow, pack: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_pack(qtbot, window, pack)
    window.start_analysis()
    qtbot.waitUntil(lambda: not window.analysing, timeout=60000)
    work_out_multipliers(qtbot, window)
    bravo = by_name(window, "Bravo")
    select(window, "Alpha", "Bravo")
    window.inspector.apply("genre", "Staged", "Set Genre")

    # Changed outside Backbeat: song.ini, and the chart's notes.
    ini = pack / "A song" / "song.ini"
    ini.write_bytes(ini.read_bytes() + b"loading_phrase = Outside\r\n")
    chart = bravo.chart
    chart.write_bytes(chart.read_bytes() + b"[HardSingle]\n{\n  0 = N 0 0\n  192 = N 1 0\n}\n")

    spy = FeedSpy()
    monkeypatch.setattr(jobs, "run_from_feed", spy)
    menu = QMenu()
    window._add_song_actions(menu)
    assert window.rescan_selected_action in menu.actions()
    assert window.rescan_selected_action.isEnabled()
    window.rescan_selected_action.trigger()
    qtbot.waitUntil(lambda: not window.analysing, timeout=60000)
    qtbot.waitUntil(lambda: not window.working_out_multipliers, timeout=60000)

    assert bravo.value("loading_phrase") == "Outside"
    assert bravo.value("genre") == "Staged"  # Staged edits are kept.
    assert bravo.found is not None and bravo.multipliers_done
    # Worked out again, both selected songs, even where the saved results look current.
    assert sorted(path.parent.name for path in spy.fed) == ["A song", "B song"]
    assert by_name(window, "Charlie").multipliers_done  # Others are left alone.


def test_the_errors_window_rescans_songs_at_once(
    qtbot: Any, window: MainWindow, pack: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_pack(qtbot, window, pack)
    work_out_multipliers(qtbot, window)
    window.save_rules(replace(window.rules, required={"album": "Error"}))
    window.check_songs(window.model.records)
    wait_idle(qtbot, window)
    dialog = window._problems
    assert dialog is not None
    assert dialog.rescan_button.text() == "Rescan listed songs"
    charlie = by_name(window, "Charlie")

    def missing(song: object) -> list[str]:
        return [r.source for r in dialog.rows if r.song is song and r.code == MISSING_FIELD]

    assert missing(charlie) == ["song.ini: album"]
    others = {id(r.song) for r in dialog.rows if r.song is not charlie}

    # Fixed outside Backbeat, then rescanned from the window: only that song.
    ini = charlie.folder / "song.ini"
    ini.write_bytes(ini.read_bytes() + b"album = Debut\r\n")
    spy = FeedSpy()
    monkeypatch.setattr(jobs, "run_from_feed", spy)
    top = next(
        dialog.tree.topLevelItem(n)
        for n in range(dialog.tree.topLevelItemCount())
        if dialog.tree.topLevelItem(n).data(0, Qt.ItemDataRole.UserRole) is charlie
    )
    top.setSelected(True)
    assert dialog.rescan_button.text() == "Rescan song"
    qtbot.mouseClick(dialog.rescan_button, Qt.MouseButton.LeftButton)
    wait_idle(qtbot, window)
    qtbot.waitUntil(lambda: not window.working_out_multipliers, timeout=60000)

    assert charlie.value("album") == "Debut"
    assert missing(charlie) == []  # Shown at once, without checking again by hand.
    assert {id(r.song) for r in dialog.rows if r.song is not charlie} == others
    assert [chart.parent.name for chart in spy.fed] == [charlie.folder.name]
    assert "Checked 6 songs" in dialog.summary.text()


def test_converting_audio_asks_first_and_can_be_reverted(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    from test_audio import tone

    tone(pack / "A song" / "song.wav", 0.25, 1.0)  # Bravo.
    tone(pack / "A song" / "crowd.wav", 0.1, 1.0)
    open_pack(qtbot, window, pack)
    bravo = by_name(window, "Bravo")
    select(window, "Bravo")
    menu = QMenu()
    window._add_song_actions(menu)
    assert window.convert_action in menu.actions() and window.convert_action.isEnabled()

    def choose(dialog: Any) -> None:
        if isinstance(dialog, ConvertAudioDialog):
            assert dialog.target() == Target("opus", 80000)  # Opus at 80 kbps first.
            assert not dialog.bitrate.isHidden() and dialog.quality.isHidden()

    # Cancelled at the confirmation: nothing changes.
    answers.before_dialog = choose
    answers.confirm = False
    window.convert_audio()
    wait_idle(qtbot, window)
    assert sorted(p.name for p in (pack / "A song").glob("*.wav")) == ["crowd.wav", "song.wav"]
    assert not list((pack / "A song").glob("*.opus"))
    review = next(d for d in answers.shown if isinstance(d, ReviewDialog))
    assert (review.files, review.created) == (2, 2)  # Two removed, two made.
    assert answers.asked[-1]["confirm"] == "Convert"

    answers.confirm = True
    answers.shown.clear()
    window.convert_audio()
    wait_idle(qtbot, window)
    answers.before_dialog = None
    assert sorted(p.name for p in (pack / "A song").glob("*.opus")) == ["crowd.opus", "song.opus"]
    assert not list((pack / "A song").glob("*.wav"))
    info = soundfile.info(str(pack / "A song" / "song.opus"))
    assert (info.subtype, info.samplerate) == ("OPUS", 48000)
    assert window.settings.value("convert/codec") == "opus"

    # A save like any other: File ▸ Revert changes puts the WAV files back.
    run = backups.runs(window.backup_folder)[0]
    assert run.title.startswith("Convert audio to Opus")
    window.revert_changes()  # The newest save is chosen first.
    wait_idle(qtbot, window)
    assert sorted(p.name for p in (pack / "A song").glob("*.wav")) == ["crowd.wav", "song.wav"]
    assert not list((pack / "A song").glob("*.opus"))
    assert bravo.audio_seconds is None or bravo.audio_seconds == pytest.approx(1.0, abs=0.01)


def test_clearing_audio_metadata_asks_first_and_keeps_the_audio(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    path = pack / "A song" / "song.ogg"  # Bravo.
    sound = 0.1 * np.random.default_rng(0).standard_normal((44100, 2))
    with soundfile.SoundFile(str(path), "w", 44100, 2, format="OGG", subtype="VORBIS") as file:
        file.title = "A title"
        file.write(sound.astype("float32"))
    before = soundfile.read(str(path), dtype="float32")[0]
    original = path.read_bytes()
    open_pack(qtbot, window, pack)
    select(window, "Bravo")
    menu = QMenu()
    window._add_song_actions(menu)
    assert window.clear_tags_action in menu.actions() and window.clear_tags_action.isEnabled()

    answers.confirm = False  # Cancelled at the confirmation: nothing changes.
    window.clear_audio_tags()
    wait_idle(qtbot, window)
    assert path.read_bytes() == original
    assert answers.asked[-1]["confirm"] == "Clear"
    review = next(d for d in answers.shown if isinstance(d, ReviewDialog))
    assert review.files == 1

    answers.confirm = True
    window.clear_audio_tags()
    wait_idle(qtbot, window)
    with soundfile.SoundFile(str(path)) as file:
        assert file.title == ""
    assert np.array_equal(soundfile.read(str(path), dtype="float32")[0], before)
    assert backups.runs(window.backup_folder)[0].title == "Clear audio metadata"

    answers.told.clear()  # Nothing left to clear: it says so, and asks nothing.
    window.clear_audio_tags()
    wait_idle(qtbot, window)
    assert answers.told and "No audio files have metadata" in answers.told[-1][1]


def test_audio_in_other_formats_is_flagged(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    folder = pack / "A song"  # Bravo.
    sound = (0.1 * np.random.default_rng(0).standard_normal((48000, 2))).astype("float32")
    soundfile.write(str(folder / "song.ogg"), sound, 48000, format="OGG", subtype="OPUS")
    soundfile.write(str(folder / "guitar.wav"), sound, 48000)
    soundfile.write(str(folder / "drums.mp3"), sound, 48000, format="MP3")
    open_pack(qtbot, window, pack)
    window.start_analysis()
    qtbot.waitUntil(lambda: not window.analysing, timeout=60000)
    bravo = by_name(window, "Bravo")
    assert dict(bravo.audio_formats or ()) == {
        "drums.mp3": "mp3",
        "guitar.wav": "wav",
        "song.ogg": "opus",  # Read from the file: an .ogg holding Opus is Opus.
    }

    window.check_songs([bravo])
    wait_idle(qtbot, window)
    dialog = window._problems
    assert dialog is not None

    def flagged() -> dict[str, str]:
        return {
            r.source: r.severity for r in dialog.rows if r.code == AUDIO_FORMAT and not r.ignored
        }

    assert flagged() == {"drums.mp3": "Warning", "guitar.wav": "Warning"}
    row = next(r for r in dialog.rows if r.source == "drums.mp3")
    assert "drums.mp3 is MP3" in row.message and "(Opus, Ogg Vorbis)" in row.message
    assert fix_label(AUDIO_FORMAT, window.fix_choices()) == "No"
    warnings = bravo.warnings or 0

    window.set_ignored([row], True)  # One file at a time.
    assert flagged() == {"guitar.wav": "Warning"} and bravo.warnings == warnings - 1

    # Allowed in Settings, WAV is fine; the severity of the rest can change.
    def choose(settings: Any) -> None:
        if isinstance(settings, SettingsDialog):
            settings.audio_boxes["wav"].setChecked(True)
            settings.audio_severity.setCurrentIndex(settings.audio_severity.findData("Error"))

    answers.before_dialog = choose
    window.open_settings()
    answers.before_dialog = None
    assert window.rules.audio_allowed == {"opus", "vorbis", "wav"}
    assert window.read_rules() == window.rules
    assert flagged() == {}
    window.set_ignored([row], False)
    assert flagged() == {"drums.mp3": "Error"}

    window.save_rules(replace(window.rules, audio_severity=OFF))
    assert flagged() == {}


def test_selected_songs_are_worked_out_first(
    qtbot: Any, window: MainWindow, pack: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_pack(qtbot, window, pack)
    select(window, "Echo", "Charlie")
    spy = FeedSpy()
    monkeypatch.setattr(jobs, "run_from_feed", spy)
    work_out_multipliers(qtbot, window)
    assert {chart.parent.name for chart in spy.fed[:2]} == {"C song", "E midi"}
    assert len(spy.fed) == 6


def test_selecting_moves_songs_to_the_front() -> None:
    feed = jobs.Feed(["a", "b", "c", "d"])
    feed.promote(["d", "x", "c"])  # x is not waiting, so it is left out.
    assert feed.take() == "d"
    feed.add(["b"], first=True)
    assert [feed.take() for _ in range(4)] == ["b", "c", "a", None]
    assert len(feed) == 0 and not feed.discard("a")


def test_sorting_by_a_multiplier(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    for name, value in (("Alpha", 3.2), ("Bravo", 2.1), ("Charlie", 3.9)):
        by_name(window, name).multipliers[("Guitar", "Expert")] = value
    window.model.refresh(window.model.records)
    window.table.sortByColumn(COLUMN_IDS["sp_guitar"], Qt.SortOrder.DescendingOrder)
    assert names(window)[:3] == ["Charlie", "Alpha", "Bravo"]  # Blanks last.
    window.table.sortByColumn(COLUMN_IDS["sp_guitar"], Qt.SortOrder.AscendingOrder)
    assert names(window)[:3] == ["Bravo", "Alpha", "Charlie"]


def test_drawing_does_not_scroll_the_panel(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    window.start_analysis()
    qtbot.waitUntil(lambda: not window.analysing, timeout=60000)
    window.resize(1200, 500)  # Short, so the panel can scroll.
    window.activateWindow()
    qtbot.waitUntil(lambda: window.isActiveWindow(), timeout=5000)
    select(window, "Bravo")
    bar = window.inspector.scroll_area.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0, timeout=5000)
    bar.setValue(0)
    qtbot.mouseClick(window.inspector.path_button, Qt.MouseButton.LeftButton)
    QTest.qWait(50)
    assert bar.value() == 0
    qtbot.waitUntil(lambda: not window.calculating, timeout=60000)
    QTest.qWait(50)
    assert bar.value() == 0
    # Removing a field disables its button too.
    qtbot.mouseClick(window.inspector.rows["year"].remove, Qt.MouseButton.LeftButton)
    QTest.qWait(50)
    assert by_name(window, "Bravo").value("year") is None
    assert bar.value() == 0


def test_the_header_draws_art_over_the_background(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    picture(pack / "A song" / "background.png", (1920, 1080))
    picture(pack / "B song" / "background.jpg", (640, 480), "JPEG")
    open_pack(qtbot, window, pack)
    select(window, "Bravo")
    header = window.inspector.findChild(ArtHeader)
    assert header is not None and header.art is not None and header.background is not None
    image = header.grab().toImage()
    middle = image.pixelColor(image.width() // 2, image.height() // 2)
    corner = image.pixelColor(4, 4)
    assert middle.red() > 150  # The art, drawn as it is.
    assert corner.red() < middle.red() - 50  # The same red, darkened behind it.
    select(window, "Alpha")  # No album art, and a background of the wrong size.
    QTest.qWait(20)  # Let the previous song's header be deleted.
    header = window.inspector.findChild(ArtHeader)
    assert header is not None and header.art is None
    text = " ".join(label.text() for label in window.inspector.images.findChildren(QLabel))
    assert "should be 720p" in text


LYRICS = b"""[Events]
{
  0 = E "phrase_start"
  0 = E "lyric We"
  96 = E "lyric see-"
  192 = E "lyric ing"
  288 = E "phrase_end"
  384 = E "phrase_start"
  384 = E "lyric An-"
  480 = E "lyric oth-"
  576 = E "lyric er"
  672 = E "lyric kick="
  768 = E "lyric drum#"
  864 = E "phrase_end"
}
"""


def test_the_lyrics_button_shows_one_line_per_phrase(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    chart = pack / "B song" / "notes.chart"
    chart.write_bytes(
        chart.read_bytes().replace(b'[Events]\n{\n  768 = E "section Verse"\n}\n', LYRICS)
    )
    open_pack(qtbot, window, pack)
    window.start_analysis()
    qtbot.waitUntil(lambda: not window.analysing, timeout=60000)
    select(window, "Bravo")
    assert not window.inspector.lyrics_button.isEnabled()  # No lyrics.
    select(window, "Alpha")
    assert window.inspector.lyrics_button.isEnabled()
    qtbot.mouseClick(window.inspector.lyrics_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: bool(window._lyrics_dialogs), timeout=10000)
    dialog = window._lyrics_dialogs[-1]
    assert dialog.text.toPlainText() == "We seeing\nAnother kick-drum"
    assert "Alpha" in dialog.windowTitle()
    dialog.close()


def test_the_statistics_window(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    window.start_analysis()
    qtbot.waitUntil(lambda: not window.analysing, timeout=60000)
    bravo = by_name(window, "Bravo")
    bravo.multipliers[("Guitar", "Expert")] = 3.25  # As the background work would find.
    select(window, "Bravo")
    assert window.inspector.stats_button.isVisible()
    qtbot.mouseClick(window.inspector.stats_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: bool(window._stats_dialogs), timeout=30000)
    dialog = window._stats_dialogs[-1]
    assert "Bravo" in dialog.windowTitle()

    def shown() -> dict[str, dict[str, str]]:
        tree = dialog.tree
        found = {}
        for n in range(tree.topLevelItemCount()):
            top = tree.topLevelItem(n)
            assert top is not None and top.isExpanded()
            found[top.text(0)] = {
                top.child(c).text(0).strip(): top.child(c).text(1) for c in range(top.childCount())
            }
        return found

    # The whole song first, without a graph.
    assert dialog.choice.currentText() == "Whole song"
    assert not dialog.graph.isVisible()
    song = shown()
    assert {"Chart", "Settings", "Tempo", "Global events"} <= set(song)
    assert song["Tempo"]["Average BPM"] == "120.0"
    # Then a track, with its density, and the multiplier found in the background.
    dialog.choice.setCurrentText("Guitar — Expert")
    assert dialog.graph.isVisible() and dialog.graph.points
    guitar = shown()
    assert guitar["Notes"]["Notes"] == "4" and guitar["Lanes"]["Green"] == "1"
    assert guitar["Scoring"]["Average SP multiplier"] == "3.250x"
    plot, graph = dialog.graph._plot(), dialog.graph
    at = graph.describe(plot.left() + plot.width() * 2.5 / graph.seconds)  # 2.5 seconds in.
    assert at.startswith("0:02.5") and at.endswith("notes/s · Verse")
    copied = dialog.text()
    assert "Guitar — Expert" in copied and "  Average SP multiplier: 3.250x" in copied
    dialog.close()


def test_statistics_of_a_song_that_cannot_be_read(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    open_pack(qtbot, window, pack)
    alpha = by_name(window, "Alpha")
    alpha.chart.write_bytes(b"not a chart")
    window.show_stats(alpha)
    qtbot.waitUntil(lambda: bool(window._stats_dialogs), timeout=30000)
    dialog = window._stats_dialogs[-1]
    assert not dialog.choice.isEnabled() and not dialog.copy_button.isEnabled()
    item = dialog.tree.topLevelItem(0)
    assert item is not None and item.text(0) == "Could not read the song"
    dialog.close()


def test_the_chart_errors_button_checks_one_song(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    chart = pack / "D no ini" / "notes.chart"
    # A note one tick after another is probably a mistake, at 1.503 seconds at 120 BPM.
    chart.write_bytes(
        chart.read_bytes().replace(b"  576 = N 3 0\n", b"  576 = N 3 0\n  577 = N 4 0\n")
    )
    open_pack(qtbot, window, pack)
    select(window, "Delta")
    qtbot.mouseClick(window.inspector.errors_button, Qt.MouseButton.LeftButton)
    wait_idle(qtbot, window)
    dialog = window._problems
    assert dialog is not None and "Delta" in dialog.windowTitle()
    assert {row.song for row in dialog.rows} == {by_name(window, "Delta")}
    assert "no-metadata" in {row.code for row in dialog.rows}
    header = dialog.tree.header()
    for column in range(header.count()):  # Every column can be dragged wider.
        assert header.sectionResizeMode(column) == QHeaderView.ResizeMode.Interactive
    header.resizeSection(0, 900)
    assert header.sectionSize(0) == 900
    message = dialog.tree.topLevelItem(0).child(0)
    assert message.toolTip(0) == message.text(0)
    assert dialog.tree.headerItem().text(1) == "Time"
    broken = next(row for row in dialog.rows if row.code == "broken-note")
    assert broken.time == "0:01.503"
    assert next(row for row in dialog.rows if row.code == "no-metadata").time == ""
    dialog.close()


def test_drawing_the_star_power_path(
    qtbot: Any, window: MainWindow, pack: Path, tmp_path: Path, answers: Answers
) -> None:
    chart = pack / "B song" / "notes.chart"
    # Star power over the first notes, and a solo over the last two (384 and 576).
    star_power = b"  0 = S 2 400\n  384 = E solo\n  576 = N 3 0\n  576 = E soloend\n"
    chart.write_bytes(chart.read_bytes().replace(b"  576 = N 3 0\n", star_power))
    open_pack(qtbot, window, pack)
    window.start_analysis()
    qtbot.waitUntil(lambda: not window.analysing, timeout=60000)
    select(window, "Alpha")
    inspector = window.inspector
    assert inspector.path_row.isVisible()
    assert inspector.instrument.currentText() == "Guitar"
    qtbot.mouseClick(inspector.path_button, Qt.MouseButton.LeftButton)
    assert inspector.path_button.text() == "Drawing…"
    qtbot.waitUntil(lambda: bool(window._path_dialogs), timeout=60000)
    dialog = window._path_dialogs[-1]
    drawing = dialog.drawing
    assert drawing.pages and drawing.pages[0].startswith(b"\x89PNG")
    assert drawing.score > 0 and drawing.average is not None
    assert drawing.solo_bonus == 200  # Two notes, 100 each, part of the score.
    assert "200 from solos" in dialog.findChild(QLabel).text()
    # The path's average multiplier fills in the table too.
    alpha = by_name(window, "Alpha")
    assert alpha.multipliers[("Guitar", "Expert")] == drawing.average
    assert inspector.tracks.topLevelItem(0).text(MULT_COLUMN).endswith("x")
    assert inspector.path_button.text() == "Draw SP path"

    folder = tmp_path / "images"
    folder.mkdir()
    assert dialog.save_to(folder)
    saved = sorted(folder.iterdir())
    assert [path.name for path in saved] == [p.name for p in dialog.page_names(folder)]
    answers.confirm = False  # Saving again would replace them, so it asks first.
    saved[0].write_bytes(b"mine")
    assert not dialog.save_to(folder)
    assert saved[0].read_bytes() == b"mine"
    assert answers.asked[-1]["confirm"] == "Replace"
    dialog.close()


def difficulties(window: MainWindow) -> list[str]:
    box = window.inspector.difficulty
    return [box.itemText(number) for number in range(box.count())]


def test_only_charted_difficulties_are_listed(qtbot: Any, window: MainWindow, pack: Path) -> None:
    hard = b"[HardSingle]\n{\n  0 = N 0 0\n}\n[EasySingle]\n{\n  0 = N 0 0\n}\n"
    chart = pack / "B song" / "notes.chart"
    chart.write_bytes(chart.read_bytes() + hard)
    open_pack(qtbot, window, pack)
    window.start_analysis()
    qtbot.waitUntil(lambda: not window.analysing, timeout=60000)
    select(window, "Alpha")
    assert difficulties(window) == ["Expert", "Hard", "Easy"]
    assert window.inspector.difficulty.currentText() == "Expert"
    window.inspector.difficulty.setCurrentText("Easy")
    window.inspector.refresh()  # The same song keeps the choice.
    assert window.inspector.difficulty.currentText() == "Easy"
    select(window, "Bravo")
    assert difficulties(window) == ["Expert"]
    select(window, "Alpha")  # Another song starts on Expert again.
    assert window.inspector.difficulty.currentText() == "Expert"


def test_resizing_images(
    qtbot: Any, window: MainWindow, pack: Path, tmp_path: Path, answers: Answers
) -> None:
    open_pack(qtbot, window, pack)
    picture(pack / "B song" / "background.jpg", (1920, 1200), "JPEG")
    window.select_all()
    window._selection_changed()
    window.change_images(None)
    wait_idle(qtbot, window)
    assert "2 files will be changed, in 2 songs." in answers.asked[-1]["text"]
    wait_idle(qtbot, window)
    with Image.open(pack / "A song" / "album.png") as image:
        assert image.size == (512, 512)
    with Image.open(pack / "B song" / "background.jpg") as image:
        assert image.size == (1920, 1080)
    copies = sorted(
        p.name
        for p in (tmp_path / "backups").rglob("*")
        if p.is_file() and p.name != "changes.json"
    )
    assert copies == ["album.png", "background.jpg"]


def test_replacing_album_art(
    qtbot: Any, window: MainWindow, pack: Path, tmp_path: Path, answers: Answers
) -> None:
    open_pack(qtbot, window, pack)
    source = tmp_path / "art.jpg"
    picture(source, (1000, 700), "JPEG")
    select(window, "Bravo", "Alpha")
    answers.before_dialog = lambda dialog: (
        getattr(dialog, "kind", None) and dialog.set_source(source)
    )
    window.change_images("album")
    wait_idle(qtbot, window)
    assert "1 file will be changed and 1 file created, in 2 songs." in answers.asked[-1]["text"]
    with Image.open(pack / "A song" / "album.png") as image:
        assert (image.size, image.format) == ((512, 512), "PNG")
    with Image.open(pack / "B song" / "album.jpg") as image:
        assert image.size == (512, 512)
    assert by_name(window, "Alpha").album_art == pack / "B song" / "album.jpg"


def test_checking_for_mistakes(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    select(window, "Alpha", "Delta")
    window.check_songs()
    wait_idle(qtbot, window)
    dialog = window._problems
    assert dialog is not None
    codes = {(row.title.split(" - ")[-1], row.code) for row in dialog.rows}
    assert ("Delta", "no-metadata") in codes and ("Alpha", "no-audio") in codes
    window.select_records([by_name(window, "Bravo")])
    dialog.song_chosen.emit(by_name(window, "Delta"))
    assert selected(window) == ["Delta"]
    dialog.close()


def test_marking_explicit_lyrics_without_lyrics_stages_nothing(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers, monkeypatch: Any
) -> None:
    open_pack(qtbot, window, pack)
    select(window, "Alpha", "Delta")
    window.mark_explicit()
    wait_idle(qtbot, window)
    assert not window.dirty_records()
    assert "Checked 2 songs" in answers.told[-1][1]


def test_explicit_job_reads_the_staged_value(pack: Path) -> None:
    assert jobs.ExplicitJob()(pack / "B song") == jobs.ExplicitResult(None, "")


def test_explicit_lyrics_are_found_without_the_internet(
    pack: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    def no_internet(*_: object, **__: object) -> None:
        raise AssertionError("the internet was used")

    monkeypatch.setattr(socket, "create_connection", no_internet)
    monkeypatch.setattr(socket.socket, "connect", no_internet)
    chart = pack / "B song" / "notes.chart"
    lyrics = b'[Events]\n{\n  0 = E "phrase_start"\n  10 = E "lyric Fuck!"\n'
    chart.write_bytes(chart.read_bytes().replace(b"[Events]\n{\n", lyrics))
    result = jobs.ExplicitJob()(pack / "B song")
    assert result.value == "True"


def test_select_records_shows_hidden_songs(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    window.search.setText("zed")
    window._apply_search()
    window.select_records([by_name(window, "Alpha")])
    assert window.search.text() == "" and selected(window) == ["Alpha"]
    flags = QItemSelectionModel.SelectionFlag.Clear
    window.table.selectionModel().select(window.proxy.index(0, 0), flags)


def test_the_icon_and_its_credit(window: MainWindow) -> None:
    assert not window.windowIcon().isNull()
    box = window.about_box()
    assert "Magnific" in box.informativeText()
    assert 'Created by Bryan "python" Burrowes.' in box.informativeText()
    assert not box.iconPixmap().isNull()
    help_menu = [a.menu() for a in window.menuBar().actions() if a.text() == "&Help"]
    assert help_menu and window.about_action in help_menu[0].actions()  # type: ignore[union-attr]


def test_multipliers_out_of_range_are_warnings(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    column = COLUMN_IDS["problems"]

    def icon(name: str) -> str:
        record = by_name(window, name)
        row = window.proxy.mapFromSource(window.model.index(window.model.row_of(record) or 0, 0))
        return str(window.proxy.index(row.row(), column).data() or "")

    for record in window.model.records:
        record.found = ()  # Clean, as far as the check goes.
    # By default, below 4.1x or above 5.6x is a warning.
    values = {"Alpha": 4.05, "Bravo": 5.7, "Charlie": 4.1, "Delta": 5.6, "Echo": 5.0}
    for name, value in values.items():
        by_name(window, name).multipliers[("Guitar", "Expert")] = value
    by_name(window, "Foxtrot").multipliers[("Guitar", "Hard")] = 2.0  # Not Expert: ignored.
    by_name(window, "Echo").found = (
        ("Error", "no-audio", "", None),
    )  # An error from the check wins.
    window._recount(window.model.records)
    window.model.refresh(window.model.records)
    assert [icon(n) for n in ("Alpha", "Bravo")] == [WARNING_ICON, WARNING_ICON]
    assert icon("Charlie") == icon("Delta") == icon("Foxtrot") == ""
    assert icon("Echo") == ERROR_ICON
    window.table.sortByColumn(column, Qt.SortOrder.AscendingOrder)
    assert names(window)[0] == "Echo"
    assert set(names(window)[1:3]) == {"Alpha", "Bravo"}

    # Known before the check has run, they still show.
    alpha = by_name(window, "Alpha")
    alpha.found = None
    window._recount([alpha])
    assert (alpha.errors, alpha.warnings) == (0, 1)
    window.model.refresh([alpha])
    assert icon("Alpha") == WARNING_ICON


def test_checks_that_are_not_bridges_can_be_tuned_in_settings(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    open_pack(qtbot, window, pack)
    alpha, bravo, charlie = (by_name(window, n) for n in ("Alpha", "Bravo", "Charlie"))
    alpha.found = (("Warning", "unknown-note", "", 9), ("Error", "no-audio", "", None))
    bravo.found = (("Info", "background-size", "background.jpg", None),)
    charlie.found = ()
    charlie.multipliers[("Guitar", "Expert")] = 4.5
    window._recount([alpha, bravo, charlie])
    assert (alpha.errors, alpha.warnings, bravo.warnings, charlie.warnings) == (1, 1, 0, 0)

    def choose(dialog: Any) -> None:
        if isinstance(dialog, SettingsDialog):
            assert dialog.tabs.tabText(1) == "Checks"
            # Bridge's checks cannot be changed; chartography's own can.
            assert "no-audio" not in dialog.check_boxes and "unknown-note" in dialog.check_boxes
            assert dialog.multiplier_low.value() == 4.1 and dialog.multiplier_high.value() == 5.6
            dialog.check_boxes["unknown-note"].setCurrentIndex(
                dialog.check_boxes["unknown-note"].findData(OFF)
            )
            dialog.check_boxes["background-size"].setCurrentIndex(
                dialog.check_boxes["background-size"].findData("Error")
            )
            dialog.multiplier_low.setValue(4.6)
            severity = dialog.multiplier_severity
            severity.setCurrentIndex(severity.findData("Error"))

    answers.before_dialog = choose
    window.open_settings()
    answers.before_dialog = None
    # Counted again at once, without checking again.
    assert (alpha.errors, alpha.warnings) == (1, 0)  # The no-audio error is Bridge's: kept.
    assert bravo.errors == 1
    assert (charlie.errors, charlie.warnings) == (1, 0)  # 4.5x is now below 4.6x.
    assert window.read_rules() == window.rules  # Kept in Settings.
    assert window.rules.multiplier_low == 4.6

    # Off hides a check in the errors window too; Error changes its severity there.
    window.check_songs([alpha])
    wait_idle(qtbot, window)
    dialog = window._problems
    assert dialog is not None
    assert "unknown-note" not in {row.code for row in dialog.rows}


def test_the_errors_window_lists_multipliers_out_of_range(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    open_pack(qtbot, window, pack)
    bravo = by_name(window, "Bravo")
    bravo.multipliers[("Guitar", "Expert")] = 3.5
    window.check_songs([bravo])
    wait_idle(qtbot, window)
    dialog = window._problems
    assert dialog is not None
    found = [row for row in dialog.rows if row.code == LOW_MULTIPLIER]
    assert [(row.severity, row.source) for row in found] == [("Warning", "Guitar")]
    assert "3.500x, below 4.1x" in found[0].message
    assert fix_label(LOW_MULTIPLIER, window.fix_choices()) == "No"

    # New multipliers arriving while the window is open update it.
    bravo.multipliers[("Guitar", "Expert")] = 5.75
    window._refresh_problem_rows([bravo])
    codes = [(row.severity, row.code) for row in dialog.rows if row.song is bravo]
    assert ("Warning", HIGH_MULTIPLIER) in codes and LOW_MULTIPLIER not in dict(codes).values()
    assert len([c for c in codes if c[1] in (LOW_MULTIPLIER, HIGH_MULTIPLIER)]) == 1


def test_a_field_can_copy_another_field(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    alpha, bravo, charlie = (by_name(window, n) for n in ("Alpha", "Bravo", "Charlie"))
    alpha.disk["album_track"] = "3"
    bravo.disk["album_track"] = "7"
    window.select_all()
    window._selection_changed()
    # Each song copies its own value; songs without one are left alone, and told of.
    window.inspector.apply("playlist_track", "=album_track", "Set Playlist track")
    assert (alpha.value("playlist_track"), bravo.value("playlist_track")) == ("3", "7")
    assert charlie.value("playlist_track") is None
    message = window.statusBar().currentMessage()
    assert "without album_track were left alone" in message
    assert window.undo_stack.undoText().startswith("Copy")
    # One step to undo.
    window.undo_stack.undo()
    assert alpha.value("playlist_track") is None and bravo.value("playlist_track") is None

    # Unsaved values can be copied too, so copies can be chained.
    window.inspector.apply("album_track", "=year", "Set Album track")
    assert alpha.value("album_track") == "1999" and bravo.value("album_track") == "2001"
    # == starts a value that really begins with =.
    window.inspector.apply("loading_phrase", "==50%", "Set Loading phrase")
    assert alpha.value("loading_phrase") == "=50%"
    # A field no song has copies nothing.
    window.inspector.apply("genre", "=genrre", "Set Genre")
    assert "all are without genrre" in window.statusBar().currentMessage()
    assert alpha.value("genre") is None

    # The same works in a cell of the list.
    window.edit_cell(alpha, "album", "=name")
    assert alpha.value("album") == "Alpha"
    window.edit_cell(charlie, "album", "=album_track")
    assert charlie.value("album") is None
    assert "has no album_track" in window.statusBar().currentMessage()


def test_typing_equals_suggests_fields(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    alpha = by_name(window, "Alpha")
    alpha.disk["album_track"] = "3"
    select(window, "Alpha")
    edit = window.inspector.rows["playlist_track"].edit
    completer = window.inspector.rows["playlist_track"].completer
    popup = completer.suggestions()
    edit.setFocus()
    qtbot.waitUntil(edit.hasFocus, timeout=5000)

    def shown() -> list[str]:
        model = completer.completionModel()
        return [str(model.index(row, 0).data(KEY_ROLE)) for row in range(model.rowCount())]

    def keys(*pressed: Any) -> None:
        for key in pressed:  # Qt sends keys to the list while it is open.
            target = popup if popup.isVisible() else edit
            if isinstance(key, str):
                QTest.keyClicks(target, key)
            else:
                QTest.keyClick(target, key)
            qtbot.wait(5)

    # = opens the list of every other field, with the first chosen.
    keys("=")
    qtbot.waitUntil(popup.isVisible, timeout=5000)
    assert "playlist_track" not in shown() and shown()[:2] == ["name", "artist"]
    qtbot.waitUntil(lambda: popup.currentIndex().row() == 0, timeout=5000)
    # Letters narrow it, matching anywhere in the name.
    keys("track")
    qtbot.waitUntil(lambda: shown() == ["album_track"], timeout=5000)
    keys(*[Qt.Key.Key_Backspace] * 4)  # Back to =t, which more fields have.
    qtbot.waitUntil(lambda: len(shown()) > 1, timeout=5000)
    assert edit.text() == "=t" and all("t" in key for key in shown())
    # Arrows move, and Tab puts the chosen name in without moving on.
    first = popup.currentIndex().row()
    keys(Qt.Key.Key_Down)
    assert popup.currentIndex().row() == first + 1
    chosen = shown()[first + 1]
    keys(Qt.Key.Key_Tab)
    assert edit.text() == "=" + chosen and not popup.isVisible() and edit.hasFocus()

    # Enter puts the chosen name in and applies it.
    edit.clear()
    keys("=album_t")
    qtbot.waitUntil(lambda: popup.isVisible() and popup.currentIndex().isValid(), timeout=5000)
    keys(Qt.Key.Key_Return)
    assert alpha.value("playlist_track") == "3"

    # == is a plain value, so nothing is suggested.
    edit.clear()
    keys("==")
    qtbot.wait(20)
    assert not popup.isVisible()


def test_cells_suggest_fields_too(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    alpha = by_name(window, "Alpha")
    row = window.proxy.mapFromSource(window.model.index(window.model.row_of(alpha) or 0, 0)).row()
    index = window.proxy.index(row, COLUMN_IDS["album"])
    window.table.setCurrentIndex(index)
    window.table.edit(index)
    qtbot.waitUntil(lambda: isinstance(QApplication.focusWidget(), QLineEdit), timeout=5000)
    editor = QApplication.focusWidget()
    assert isinstance(editor, QLineEdit)
    completer = editor.findChild(FieldCompleter)
    assert completer is not None
    editor.selectAll()
    QTest.keyClicks(editor, "=yea")
    popup = completer.popup()
    assert popup is not None
    qtbot.waitUntil(lambda: popup.isVisible() and popup.currentIndex().isValid(), timeout=5000)
    QTest.keyClick(popup, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: alpha.value("album") == "1999", timeout=5000)


def test_the_preview_start_can_be_taken_from_the_player(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    from test_audio import Card, tone

    tone(pack / "A song" / "song.ogg", 0.25, 3.0)
    open_pack(qtbot, window, pack)
    card = Card()
    audio = window.inspector.audio
    audio._stream = lambda: card  # Nothing is heard in tests.
    select(window, "Bravo")
    row = window.inspector.rows["preview_start_time"]
    assert row.tool is not None and row.tool.isEnabled()
    bravo = by_name(window, "Bravo")

    # Before playing: a click on the bar says where playing will start.
    audio._seek(1234)
    qtbot.mouseClick(row.tool, Qt.MouseButton.LeftButton)
    assert bravo.value("preview_start_time") == "1234"
    assert audio.seek_bar.marker == 1234
    assert window.undo_stack.undoText() == "Set Preview start from the player"

    # Playing, then paused somewhere else: where it is now.
    audio.toggle()
    audio.toggle()
    audio._seek(2500)
    qtbot.mouseClick(row.tool, Qt.MouseButton.LeftButton)
    assert bravo.value("preview_start_time") == "2500"

    # Several songs, or one without audio: there is no one player to take it from.
    select(window, "Bravo", "Charlie")
    assert not row.tool.isEnabled()
    select(window, "Charlie")
    assert not row.tool.isEnabled()


def test_song_length_must_match_the_audio(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    from test_audio import tone

    tone(pack / "A song" / "song.ogg", 0.25, 3.0)  # Bravo's audio lasts 3 seconds.
    ini = pack / "A song" / "song.ini"
    ini.write_bytes(ini.read_bytes() + b"song_length = 10000\r\n")
    open_pack(qtbot, window, pack)
    window.start_analysis()
    qtbot.waitUntil(lambda: not window.analysing, timeout=60000)
    bravo = by_name(window, "Bravo")
    assert bravo.audio_seconds == pytest.approx(3.0, abs=0.01)
    errors = bravo.errors
    assert errors is not None and errors >= 1

    # Listed in the errors window, and not fixable by Backbeat.
    window.check_songs([bravo])
    wait_idle(qtbot, window)
    dialog = window._problems
    assert dialog is not None
    found = [row for row in dialog.rows if row.code == SONG_LENGTH]
    assert [row.severity for row in found] == ["Error"]
    assert "0:10.000 (10,000 ms), but the audio lasts 0:03.000" in found[0].message
    assert fix_label(SONG_LENGTH, window.fix_choices()) == "Yes"

    # Correcting song_length, even unsaved, clears it at once.
    select(window, "Bravo")
    window.inspector.apply("song_length", "3000", "Set Song length")
    assert bravo.errors == errors - 1
    assert SONG_LENGTH not in {row.code for row in dialog.rows}
    window.inspector.apply("song_length", "3600", "Set Song length")  # 600 ms out: allowed.
    assert bravo.errors == errors - 1

    # The allowed difference and severity are in Settings.
    def choose(settings: Any) -> None:
        if isinstance(settings, SettingsDialog):
            settings.length_tolerance.setValue(500)
            settings.length_severity.setCurrentIndex(settings.length_severity.findData("Warning"))

    warnings = bravo.warnings
    answers.before_dialog = choose
    window.open_settings()
    answers.before_dialog = None
    assert window.rules.length_tolerance_ms == 500 and window.read_rules() == window.rules
    assert bravo.errors == errors - 1 and bravo.warnings == warnings + 1


def test_preview_must_not_start_too_near_the_end(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    open_pack(qtbot, window, pack)
    charlie = by_name(window, "Charlie")  # No audio: the end is song_length.
    select(window, "Charlie")
    window.inspector.apply("song_length", "185000", "Set Song length")
    window.inspector.apply("preview_start_time", "150000", "Set Preview")  # 35 s left.
    before = charlie.warnings or 0
    window.inspector.apply("preview_start_time", "170000", "Set Preview")  # 15 s left.
    assert charlie.warnings == before + 1

    # Listed in the errors window as a warning, which Backbeat cannot fix.
    window.check_songs([charlie])
    wait_idle(qtbot, window)
    dialog = window._problems
    assert dialog is not None
    found = [row for row in dialog.rows if row.code == LATE_PREVIEW]
    assert [row.severity for row in found] == ["Warning"]
    assert "15.0 s before the song ends at 3:05.000" in found[0].message
    assert fix_label(LATE_PREVIEW, window.fix_choices()) == "No"

    # A song of 30 seconds or less cannot have a whole preview, so is not flagged.
    window.inspector.apply("song_length", "30000", "Set Song length")
    assert LATE_PREVIEW not in {row.code for row in dialog.rows}
    window.inspector.apply("song_length", "185000", "Set Song length")
    assert LATE_PREVIEW in {row.code for row in dialog.rows}

    # How near and how serious are in Settings.
    def choose(settings: Any) -> None:
        if isinstance(settings, SettingsDialog):
            settings.preview_seconds.setValue(10)
            settings.preview_severity.setCurrentIndex(settings.preview_severity.findData("Error"))

    answers.before_dialog = choose
    window.open_settings()
    answers.before_dialog = None
    assert window.rules.preview_seconds == 10 and window.read_rules() == window.rules
    assert LATE_PREVIEW not in {row.code for row in dialog.rows}  # 15 s left is enough now.
    assert charlie.warnings == before


def test_required_fields_are_flagged_when_missing(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    open_pack(qtbot, window, pack)
    charlie = by_name(window, "Charlie")  # Has a blank year and no album.
    errors, warnings = charlie.errors or 0, charlie.warnings or 0

    def choose(settings: Any) -> None:
        if isinstance(settings, SettingsDialog):
            boxes = settings.required_boxes
            boxes["album"].setCurrentIndex(boxes["album"].findData("Error"))
            boxes["year"].setCurrentIndex(boxes["year"].findData("Warning"))
            settings.other_field.setText("Loading_Phrase2")  # Not a known field.
            settings.add_required_field()
            assert boxes["loading_phrase2"].currentData() == "Warning"

    answers.before_dialog = choose
    window.open_settings()
    answers.before_dialog = None
    assert window.rules.required == {
        "album": "Error",
        "year": "Warning",
        "loading_phrase2": "Warning",
    }
    assert window.read_rules() == window.rules  # Kept in Settings.
    assert (charlie.errors, charlie.warnings) == (errors + 1, warnings + 2)

    # Listed in the errors window, one issue per field, which Backbeat cannot fix.
    window.check_songs([charlie])
    wait_idle(qtbot, window)
    dialog = window._problems
    assert dialog is not None
    found = {row.source: row for row in dialog.rows if row.code == MISSING_FIELD}
    assert set(found) == {"song.ini: album", "song.ini: year", "song.ini: loading_phrase2"}
    assert found["song.ini: album"].severity == "Error"
    assert fix_label(MISSING_FIELD, window.fix_choices()) == "No"
    errors, warnings = charlie.errors or 0, charlie.warnings or 0

    # A staged value counts at once; a blank one does not.
    select(window, "Charlie")
    window.inspector.apply("album", "Debut", "Set Album")
    assert charlie.errors == errors - 1
    window.inspector.apply("album", "  ", "Set Album")
    assert charlie.errors == errors

    # Ignoring one field leaves the others.
    window.set_ignored([found["song.ini: year"]], True)
    assert (charlie.errors, charlie.warnings) == (errors, warnings - 1)


def test_band_difficulty_is_each_songs_own_average(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    open_pack(qtbot, window, pack)
    alpha, bravo, charlie, delta = (
        by_name(window, n) for n in ("Alpha", "Bravo", "Charlie", "Delta")
    )
    alpha.disk.update(diff_guitar="10", diff_bass="5", diff_drums="-1")  # -1: no rating.
    bravo.disk.update(diff_guitar="4", diff_drums="5", diff_band="0")
    for key in [k for k in delta.disk if k.startswith("diff_")]:
        del delta.disk[key]  # Delta has no ratings at all.
    select(window, "Alpha", "Bravo", "Charlie", "Delta")
    row = window.inspector.rows["diff_band"]
    assert row.tool is not None and row.tool.isEnabled()
    qtbot.mouseClick(row.tool, Qt.MouseButton.LeftButton)
    # Each song's own average, rounded half up: not one value for all.
    assert alpha.value("diff_band") == "8"  # (10 + 5) / 2 = 7.5.
    assert bravo.value("diff_band") == "5"  # (4 + 5) / 2 = 4.5.
    assert charlie.value("diff_band") == "2"  # Only diff_guitar = 2.
    assert delta.value("diff_band") is None
    assert "without other difficulty ratings were left alone" in (
        window.statusBar().currentMessage()
    )
    assert window.undo_stack.undoText() == "Set Band to the average difficulty (3 songs)"
    window.undo_stack.undo()
    assert alpha.value("diff_band") is None and bravo.value("diff_band") == "0"


def test_song_length_can_be_set_from_the_audio(qtbot: Any, window: MainWindow, pack: Path) -> None:
    from test_audio import tone

    tone(pack / "A song" / "song.ogg", 0.25, 2.5)
    tone(pack / "B song" / "song.ogg", 0.25, 1.0)
    tone(pack / "B song" / "drums.ogg", 0.25, 1.25)  # The longest file counts.
    open_pack(qtbot, window, pack)
    select(window, "Bravo", "Alpha", "Charlie")
    row = window.inspector.rows["song_length"]
    assert row.tool is not None and row.tool.isEnabled()
    qtbot.mouseClick(row.tool, Qt.MouseButton.LeftButton)
    assert by_name(window, "Bravo").value("song_length") == "2500"
    assert by_name(window, "Alpha").value("song_length") == "1250"
    assert by_name(window, "Charlie").value("song_length") is None  # No audio.
    assert "without audio that can be read were left alone" in (window.statusBar().currentMessage())


def test_every_edit_can_be_discarded_at_once(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    assert not window.discard_all_action.isEnabled()
    select(window, "Alpha", "Bravo")
    window.inspector.apply("genre", "Rock", "Set Genre")
    select(window, "Charlie")
    window.inspector.apply("year", "2020", "Set Year")
    window.search.setText("Charlie")  # Songs hidden by a search are discarded too.
    window._apply_search()
    assert window.discard_all_action.isEnabled() and len(window.dirty_records()) == 3
    edit_menu = next(a.menu() for a in window.menuBar().actions() if a.text() == "&Edit")
    assert window.discard_all_action in edit_menu.actions()  # type: ignore[union-attr]
    window.discard_all_action.trigger()
    assert window.dirty_records() == [] and not window.discard_all_action.isEnabled()
    assert by_name(window, "Alpha").value("genre") is None
    # It can be undone, so it does not ask first.
    window.undo_stack.undo()
    assert len(window.dirty_records()) == 3 and by_name(window, "Charlie").value("year") == "2020"
