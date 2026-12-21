from __future__ import annotations

from pathlib import Path
from typing import Any

from conftest import Answers, open_pack, picture, snapshot, wait_idle
from PIL import Image
from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtTest import QTest

from backbeat import jobs
from backbeat.table import COLUMN_IDS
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
    backups = [path for path in (tmp_path / "backups").rglob("*") if path.is_file()]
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
    assert "cannot be undone" in answers.asked[-1]["text"]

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


def test_analysis_fills_in_notes(qtbot: Any, window: MainWindow, pack: Path) -> None:
    open_pack(qtbot, window, pack)
    window.start_analysis()
    qtbot.waitUntil(lambda: not window.analysing, timeout=60000)
    bravo = by_name(window, "Bravo")
    assert bravo.stats is not None and bravo.stats.notes == 4
    assert bravo.stats.instruments == ("Guitar",)
    row = window.proxy.mapFromSource(window.model.index(window.model.row_of(bravo) or 0, 0)).row()
    assert window.proxy.index(row, COLUMN_IDS["notes"]).data() == "4"
    window.table.sortByColumn(COLUMN_IDS["notes"], Qt.SortOrder.DescendingOrder)
    assert names(window)[-1] == "Echo"  # No notes, so blank.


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
    copies = sorted(p.name for p in (tmp_path / "backups").rglob("*") if p.is_file())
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
