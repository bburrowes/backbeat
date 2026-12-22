from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import Answers, open_pack, picture, snapshot, wait_idle
from PIL import Image
from PySide6.QtCore import QByteArray, QItemSelectionModel, QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QHeaderView, QLabel

from backbeat import jobs
from backbeat.dialogs import fix_label
from backbeat.inspector import MULT_COLUMN, TRACK_COLUMNS, ArtHeader
from backbeat.songs import HIGH_MULTIPLIER, LOW_MULTIPLIER
from backbeat.table import (
    COLUMN_IDS,
    COLUMNS,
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
    row = window.proxy.mapFromSource(window.model.index(window.model.row_of(bravo) or 0, 0)).row()
    assert window.proxy.index(row, COLUMN_IDS["notes"]).data() == "4"
    window.table.sortByColumn(COLUMN_IDS["notes"], Qt.SortOrder.DescendingOrder)
    assert names(window)[-1] == "Echo"  # No notes, so blank.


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
    monkeypatch.setattr(jobs, "fetch_word_list", lambda: None)
    open_pack(qtbot, window, pack)
    select(window, "Alpha", "Delta")
    window.mark_explicit()
    wait_idle(qtbot, window)
    assert not window.dirty_records()
    assert "Checked 2 songs" in answers.told[-1][1]


def test_explicit_job_reads_the_staged_value(pack: Path) -> None:
    # A chart with lyrics needs the downloaded word list, so only the plumbing is tested here.
    assert jobs.ExplicitJob()(pack / "B song") == jobs.ExplicitResult(None, "")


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
    assert not box.iconPixmap().isNull()
    help_menu = [a.menu() for a in window.menuBar().actions() if a.text() == "&Help"]
    assert help_menu and window.about_action in help_menu[0].actions()  # type: ignore[union-attr]


def test_multipliers_out_of_range_are_errors_or_warnings(
    qtbot: Any, window: MainWindow, pack: Path
) -> None:
    open_pack(qtbot, window, pack)
    column = COLUMN_IDS["problems"]

    def icon(name: str) -> str:
        record = by_name(window, name)
        row = window.proxy.mapFromSource(window.model.index(window.model.row_of(record) or 0, 0))
        return str(window.proxy.index(row.row(), column).data() or "")

    for record in window.model.records:
        record.errors = record.warnings = 0  # Clean, as far as the check goes.
    values = {"Alpha": 3.9, "Bravo": 5.7, "Charlie": 4.6, "Delta": 5.4, "Echo": 5.0}
    for name, value in values.items():
        by_name(window, name).multipliers[("Guitar", "Expert")] = value
    by_name(window, "Foxtrot").multipliers[("Guitar", "Hard")] = 2.0  # Not Expert: ignored.
    window.model.refresh(window.model.records)
    assert [icon(n) for n in ("Alpha", "Bravo")] == [ERROR_ICON, ERROR_ICON]
    assert [icon(n) for n in ("Charlie", "Delta")] == [WARNING_ICON, WARNING_ICON]
    assert icon("Echo") == icon("Foxtrot") == ""
    window.table.sortByColumn(column, Qt.SortOrder.AscendingOrder)
    assert set(names(window)[:2]) == {"Alpha", "Bravo"}
    assert set(names(window)[2:4]) == {"Charlie", "Delta"}

    # Known before the check has run, they still show.
    alpha = by_name(window, "Alpha")
    alpha.errors = alpha.warnings = None
    assert alpha.error_count == 1 and alpha.warning_count is None
    window.model.refresh([alpha])
    assert icon("Alpha") == ERROR_ICON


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
    assert [(row.severity, row.source) for row in found] == [("Error", "Guitar")]
    assert "3.500x, below 4.0x" in found[0].message
    assert fix_label(LOW_MULTIPLIER, window.fix_choices()) == "No"

    # New multipliers arriving while the window is open update it.
    bravo.multipliers[("Guitar", "Expert")] = 5.45
    window._show_new_multipliers([bravo])
    codes = [(row.severity, row.code) for row in dialog.rows if row.song is bravo]
    assert ("Warning", HIGH_MULTIPLIER) in codes and LOW_MULTIPLIER not in dict(codes).values()
    assert len([c for c in codes if c[1] in (LOW_MULTIPLIER, HIGH_MULTIPLIER)]) == 1
