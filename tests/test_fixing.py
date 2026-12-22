"""Fixing problems from the errors window, the Settings dialog, and reverting saves."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from chartography.edit import CHOICES, FIX, IGNORE, SAFE
from conftest import Answers, open_pack, snapshot, wait_idle
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QTreeWidgetItem
from test_window import by_name, select

from backbeat import backups
from backbeat.dialogs import FIX_NAMES, ProblemsDialog, ReviewDialog, SettingsDialog, fix_label
from backbeat.ignores import IgnoreList
from backbeat.rules import OWN_FIXES, SONG_LENGTH
from backbeat.table import ERROR_ICON
from backbeat.window import MainWindow

EMPTY_STAR_POWER = b"  1000 = S 2 50\n"


def with_mistakes(pack: Path) -> Path:
    """Give Alpha's chart an empty star power phrase and an unknown note."""
    chart = pack / "B song" / "notes.chart"
    data = chart.read_bytes().replace(b"  576 = N 3 0\n", b"  576 = N 3 0\n" + EMPTY_STAR_POWER)
    chart.write_bytes(data.replace(b"  0 = N 0 0\n", b"  0 = N 0 0\n  300 = N 9 0\n"))
    return chart


def problems_window(qtbot: Any, window: MainWindow, name: str) -> ProblemsDialog:
    window.check_songs([by_name(window, name)])
    wait_idle(qtbot, window)
    dialog = window._problems
    assert dialog is not None
    return dialog


def items(dialog: ProblemsDialog) -> list[QTreeWidgetItem]:
    found = []
    for number in range(dialog.tree.topLevelItemCount()):
        top = dialog.tree.topLevelItem(number)
        assert top is not None
        found += [top.child(n) for n in range(top.childCount())]
    return found


def tree_lines(tree: Any) -> list[tuple[str, Any]]:
    """Every line in a tree, at every depth, with its item."""
    found = []

    def walk(item: Any) -> None:
        found.append((item.text(0), item))
        for n in range(item.childCount()):
            walk(item.child(n))

    for n in range(tree.topLevelItemCount()):
        walk(tree.topLevelItem(n))
    return found


def choose(dialog: ProblemsDialog, *codes: str) -> None:
    dialog.tree.clearSelection()
    for item in items(dialog):
        if item.text(3) in codes:
            item.setSelected(True)


def test_selected_problems_are_fixed_and_can_be_reverted(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers, tmp_path: Path
) -> None:
    chart = with_mistakes(pack)
    original = chart.read_bytes()
    open_pack(qtbot, window, pack)
    dialog = problems_window(qtbot, window, "Alpha")
    labels = {item.text(3): item.text(5) for item in items(dialog)}
    assert labels["empty-star-power"] == "Yes"
    assert labels["unknown-note"] == "Ignored in Settings"
    assert labels["no-audio"] == "No"  # Needs a person.

    # Choosing the song selects all its problems, but only fixable ones are fixed.
    top = dialog.tree.topLevelItem(0)
    assert top is not None
    top.setSelected(True)
    assert {row.code for row in dialog.fixable_rows()} == {"empty-star-power"}
    assert dialog.fix_button.isEnabled() and dialog.fix_button.text() == "Fix 1 problem…"

    choose(dialog, "empty-star-power")
    dialog.fix_button.click()
    wait_idle(qtbot, window)
    review = answers.shown[-1]
    text = " ".join(line for line, _ in tree_lines(review.tree))
    assert "Fix: Star power phrase contains no notes" in text and "notes.chart" in text
    assert answers.asked[-1]["confirm"] == "Fix" and answers.asked[-1]["default"] == "Cancel"
    notes = " ".join(label.text() for label in review.findChildren(QLabel))
    assert "Revert changes" in notes and "backups" in notes
    wait_idle(qtbot, window)
    fixed = chart.read_bytes()
    assert EMPTY_STAR_POWER not in fixed and b"300 = N 9 0" in fixed
    # The errors window was checked again, and the fixed problem is gone.
    assert "empty-star-power" not in {item.text(3) for item in items(dialog)}
    assert "unknown-note" in {item.text(3) for item in items(dialog)}

    # The fix can be reverted from File > Revert changes.
    runs = backups.runs(tmp_path / "backups")
    assert [run.title for run in runs] == ["Fix problems"]
    window.revert_changes()
    assert answers.asked[-1]["confirm"] == "Revert"
    assert chart.read_bytes() == original
    assert [run.title for run in backups.runs(tmp_path / "backups")][0].startswith("Revert Fix")


def test_cancelling_a_fix_changes_nothing(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    with_mistakes(pack)
    open_pack(qtbot, window, pack)
    before = snapshot(pack)
    dialog = problems_window(qtbot, window, "Alpha")
    choose(dialog, "empty-star-power")
    answers.confirm = False
    dialog.fix_requested.emit(dialog.fixable_rows())
    wait_idle(qtbot, window)
    assert snapshot(pack) == before
    assert answers.asked[-1]["confirm"] == "Fix"


def test_choices_come_from_settings(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    chart = with_mistakes(pack)
    open_pack(qtbot, window, pack)
    assert window.fix_choices() == {
        **{code: FIX for code in (*SAFE, *OWN_FIXES)},
        **{code: IGNORE for code in CHOICES},
    }

    def pick(dialog: Any) -> None:
        if isinstance(dialog, SettingsDialog):
            box: QComboBox = dialog.boxes["unknown-note"]
            box.setCurrentIndex(box.findData("remove"))

    answers.before_dialog = pick
    window.open_settings()
    answers.before_dialog = None
    assert window.fix_choices()["unknown-note"] == "remove"
    assert fix_label("unknown-note", window.fix_choices()) == "Yes, as set in Settings"
    dialog = problems_window(qtbot, window, "Alpha")
    choose(dialog, "unknown-note")
    dialog.fix_button.click()
    wait_idle(qtbot, window)
    wait_idle(qtbot, window)
    assert b"300 = N 9 0" not in chart.read_bytes()


def test_every_fixable_kind_has_a_name_and_a_setting(qtbot: Any) -> None:
    assert set(FIX_NAMES) == set(SAFE) | set(CHOICES) | set(OWN_FIXES)
    dialog = SettingsDialog(None, {})
    qtbot.addWidget(dialog)
    assert set(dialog.boxes) == set(SAFE) | set(CHOICES) | set(OWN_FIXES)
    assert dialog.choices()["empty-star-power"] == FIX
    assert dialog.choices()["broken-note"] == IGNORE
    every = dialog.boxes["empty-star-power"]
    assert [every.itemData(n) for n in range(every.count())] == [FIX, IGNORE]


def test_a_safe_fix_can_be_ignored_in_settings(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    chart = with_mistakes(pack)
    open_pack(qtbot, window, pack)

    def pick(dialog: Any) -> None:
        if isinstance(dialog, SettingsDialog):
            box: QComboBox = dialog.boxes["empty-star-power"]
            box.setCurrentIndex(box.findData(IGNORE))

    answers.before_dialog = pick
    window.open_settings()
    answers.before_dialog = None
    assert window.fix_choices()["empty-star-power"] == IGNORE
    dialog = problems_window(qtbot, window, "Alpha")
    labels = {item.text(3): item.text(5) for item in items(dialog)}
    assert labels["empty-star-power"] == "Ignored in Settings"
    choose(dialog, "empty-star-power")
    assert not dialog.fixable_rows()
    before = chart.read_bytes()
    dialog.fix_requested.emit(dialog.selected_rows())
    wait_idle(qtbot, window)
    assert chart.read_bytes() == before


def test_song_ini_saves_can_be_reverted_but_not_over_later_changes(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers, tmp_path: Path
) -> None:
    open_pack(qtbot, window, pack)
    ini = pack / "A song" / "song.ini"
    original = ini.read_bytes()
    select(window, "Bravo")
    window.inspector.apply("genre", "Rock", "Set Genre")
    window.save()
    wait_idle(qtbot, window)
    run = backups.runs(tmp_path / "backups")[0]
    assert run.title == "Save song.ini changes" and [e.path for e in run.entries] == [ini]
    manifest = json.loads((run.folder / backups.MANIFEST).read_text("utf-8"))
    assert manifest["files"][0]["action"] == "changed"

    ini.write_bytes(ini.read_bytes() + b"icon = later\r\n")  # Changed again since.
    steps = backups.plan_revert(run)
    assert steps[0].edit is None and "changed since" in steps[0].note
    window.revert_changes()
    assert any("Nothing can be reverted" in text for _, text in answers.told)
    assert b"icon = later" in ini.read_bytes()

    ini.write_bytes(ini.read_bytes().replace(b"icon = later\r\n", b""))
    window.revert_changes()
    assert ini.read_bytes() == original


def test_the_scroll_wheel_does_not_change_a_setting(qtbot: Any) -> None:
    dialog = SettingsDialog(None, {})
    qtbot.addWidget(dialog)
    dialog.show()
    box = dialog.boxes["broken-note"]
    before = box.currentIndex()
    centre = QPointF(box.rect().center())
    for step in (-120, 120):
        event = QWheelEvent(
            centre,
            QPointF(box.mapToGlobal(box.rect().center())),
            QPoint(),
            QPoint(0, step),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(box, event)
        assert not event.isAccepted()  # Passed on, so the page scrolls instead.
    assert box.currentIndex() == before


def test_song_length_and_audio_names_are_fixed(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers, tmp_path: Path
) -> None:
    from test_audio import tone

    folder = pack / "A song"  # Bravo.
    audio = tone(folder / "Song.ogg", 0.25, 2.5).read_bytes()  # The wrong case: invalid-audio.
    ini = folder / "song.ini"
    ini.write_bytes(ini.read_bytes() + b"song_length = 9000\r\n")
    original = ini.read_bytes()
    open_pack(qtbot, window, pack)
    bravo = by_name(window, "Bravo")
    dialog = problems_window(qtbot, window, "Bravo")
    labels = {item.text(3): item.text(5) for item in items(dialog)}
    assert labels[SONG_LENGTH] == "Yes" and labels["invalid-audio"] == "Yes"

    choose(dialog, SONG_LENGTH, "invalid-audio")
    assert {row.code for row in dialog.fixable_rows()} == {SONG_LENGTH, "invalid-audio"}
    dialog.fix_requested.emit(dialog.fixable_rows())
    wait_idle(qtbot, window)
    wait_idle(qtbot, window)
    names = {path.name for path in folder.iterdir()}
    assert "song.ogg" in names and "Song.ogg" not in names  # Renamed in place.
    assert b"song_length = 2500" in ini.read_bytes()
    assert bravo.value("song_length") == "2500"
    assert {SONG_LENGTH, "invalid-audio"}.isdisjoint(item.text(3) for item in items(dialog))

    # Both can be reverted, as any fix can.
    window.revert_changes()
    assert ini.read_bytes() == original
    names = {path.name for path in folder.iterdir()}
    assert "Song.ogg" in names and "song.ogg" not in names
    assert (folder / "Song.ogg").read_bytes() == audio  # Nothing lost either way.


def test_a_song_length_fix_can_be_ignored(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    window.settings.setValue(f"fixes/{SONG_LENGTH}", IGNORE)
    assert fix_label(SONG_LENGTH, window.fix_choices()) == "Ignored in Settings"


def test_fixes_can_be_left_out_in_the_review(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    chart = with_mistakes(pack)
    window.settings.setValue("fixes/unknown-note", "remove")
    open_pack(qtbot, window, pack)
    dialog = problems_window(qtbot, window, "Alpha")
    choose(dialog, "empty-star-power", "unknown-note")
    assert len(dialog.fixable_rows()) == 2
    seen: dict[str, Any] = {}

    def untick(review: Any) -> None:
        if not isinstance(review, ReviewDialog):
            return
        top = review.tree.topLevelItem(0)
        ticks = [top.child(n) for n in range(top.childCount()) if top.child(n).data(0, review._KEY)]
        seen["before"] = (len(ticks), review.accept_button.isEnabled())
        # Unticking the whole song leaves nothing to do.
        top.setCheckState(0, Qt.CheckState.Unchecked)
        seen["none"] = (review.kept(), review.accept_button.isEnabled())
        top.setCheckState(0, Qt.CheckState.Checked)
        # Leave the unknown note out.
        for tick in ticks:
            if "Unknown note" in tick.text(0):
                tick.setCheckState(0, Qt.CheckState.Unchecked)
        seen["partly"] = top.checkState(0)
        seen["heading"] = review.heading.text()

    answers.before_dialog = untick
    dialog.fix_requested.emit(dialog.fixable_rows())
    for _ in range(3):  # Planning, planning again for what is left, and fixing.
        wait_idle(qtbot, window)
    answers.before_dialog = None
    assert seen["before"] == (2, True)
    assert seen["none"] == ([], False)
    assert seen["partly"] == Qt.CheckState.PartiallyChecked
    assert seen["heading"].startswith("1 of 2 ticked")
    assert answers.asked[-1]["confirm"] == "Fix"  # Still asked before anything changes.
    fixed = chart.read_bytes()
    assert EMPTY_STAR_POWER not in fixed  # Ticked: fixed.
    assert b"300 = N 9 0" in fixed  # Unticked: left as it was.


def test_every_song_and_fix_in_the_review_has_a_tick_box(
    qtbot: Any, window: MainWindow, pack: Path, answers: Answers
) -> None:
    with_mistakes(pack)
    window.settings.setValue("fixes/unknown-note", "remove")
    open_pack(qtbot, window, pack)
    dialog = problems_window(qtbot, window, "Alpha")
    choose(dialog, "empty-star-power", "unknown-note", "no-audio")  # no-audio: not fixable.
    seen: dict[str, Any] = {}

    def look(review: Any) -> None:
        if not isinstance(review, ReviewDialog):
            return
        role = Qt.ItemDataRole.CheckStateRole
        song = review.tree.topLevelItem(0)
        lines = tree_lines(review.tree)
        fixes = [item for text, item in lines if text.startswith("Fix:")]
        headings = [item for text, item in lines if text in ("Files that will change",)]
        seen["song"] = (song.data(0, role) is not None, song.checkState(0))
        seen["fixes"] = [(item.data(0, role) is not None, item.checkState(0)) for item in fixes]
        seen["files under a heading"] = bool(headings) and headings[0].childCount() > 0
        # Ticking the whole song off and on gives nothing else a box.
        song.setCheckState(0, Qt.CheckState.Unchecked)
        song.setCheckState(0, Qt.CheckState.Checked)
        seen["boxes"] = sorted(text for text, item in lines if item.data(0, role) is not None)

    answers.before_dialog = look
    answers.dialogs = False  # Look, then cancel.
    dialog.fix_requested.emit(dialog.fixable_rows())
    wait_idle(qtbot, window)
    checked = Qt.CheckState.Checked
    assert seen["song"] == (True, checked)
    assert seen["fixes"] == [(True, checked), (True, checked)]
    assert seen["files under a heading"]
    assert len(seen["boxes"]) == 3  # The song and its two fixes; nothing else.


def test_issues_can_be_ignored_song_by_song(qtbot: Any, window: MainWindow, pack: Path) -> None:
    with_mistakes(pack)
    open_pack(qtbot, window, pack)
    alpha, bravo = by_name(window, "Alpha"), by_name(window, "Bravo")
    dialog = problems_window(qtbot, window, "Alpha")
    counted = [row for row in dialog.rows if row.severity in ("Error", "Warning")]
    assert counted and alpha.errors

    # Right-click: one issue, or several.
    def menu() -> list[str]:
        return [action.text() for action in dialog.selection_menu().actions()]

    single = next(r for r in counted if [x.code for x in dialog.rows].count(r.code) == 1)
    choose(dialog, single.code)
    assert "Ignore this issue" in menu()
    choose(dialog, *{row.code for row in counted})
    assert any(text.startswith("Ignore ") and text.endswith(" issues") for text in menu())

    # Ignoring every error and warning in Alpha: no ❌ or ⚠️, though they are still listed.
    dialog.ignore_requested.emit(counted, True)
    assert (alpha.errors, alpha.warnings) == (0, 0)
    assert window.model.index(window.model.row_of(alpha) or 0, 0).data() == ""
    shown = {item.text(3): item.text(2) for item in items(dialog)}
    assert all(shown[row.code] == "Ignored" for row in counted)
    choose(dialog, *{row.code for row in counted})
    assert dialog.fixable_rows() == []  # Ignored issues are not fixed.
    assert any(text.startswith("Stop ignoring") for text in menu())
    dialog.show_ignored.setChecked(False)
    assert not any(item.text(2) == "Ignored" for item in items(dialog))
    dialog.show_ignored.setChecked(True)

    # Only Alpha: Bravo's issues of the same kinds still count.
    window._recount([bravo])
    assert window.ignores.of(bravo.folder) == frozenset()
    # Kept between runs.
    again = IgnoreList(window.ignores.path)
    assert again.of(alpha.folder) == {row.key for row in counted}

    # Stopping brings it back.
    error = next(row for row in dialog.rows if row.ignored and row.severity == "Error")
    dialog.ignore_requested.emit([error], False)
    assert alpha.errors == 1
    assert window.model.index(window.model.row_of(alpha) or 0, 0).data() == ERROR_ICON


def test_ctrl_a_selects_every_problem_to_fix(qtbot: Any, window: MainWindow, pack: Path) -> None:
    with_mistakes(pack)
    open_pack(qtbot, window, pack)
    window.check_songs(list(window.model.records))
    wait_idle(qtbot, window)
    dialog = window._problems
    assert dialog is not None
    dialog.activateWindow()
    qtbot.waitUntil(dialog.isActiveWindow, timeout=5000)
    dialog.level.setFocus()  # Not the list: Ctrl+A still selects every problem.
    qtbot.waitUntil(dialog.level.hasFocus, timeout=5000)
    assert dialog.selected_rows() == []
    QTest.keyClick(dialog.level, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    assert len(dialog.selected_rows()) == len(dialog.rows)
    assert dialog.tree.hasFocus()
    assert dialog.fix_button.isEnabled()
    assert dialog.fix_button.text() == f"Fix {len(dialog.fixable_rows())} problems…"
