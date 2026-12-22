"""Fixing problems from the errors window, the Settings dialog, and reverting saves."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from chartography.edit import CHOICES, FIX, IGNORE, SAFE
from conftest import Answers, open_pack, snapshot, wait_idle
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QTreeWidgetItem
from test_window import by_name, select

from backbeat import backups
from backbeat.dialogs import FIX_NAMES, ProblemsDialog, SettingsDialog, fix_label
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
    text = " ".join(
        review.tree.topLevelItem(0).child(n).text(0)  # type: ignore[attr-defined, union-attr]
        for n in range(review.tree.topLevelItem(0).childCount())  # type: ignore[attr-defined, union-attr]
    )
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
        **{code: FIX for code in SAFE},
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
    assert set(FIX_NAMES) == set(SAFE) | set(CHOICES)
    dialog = SettingsDialog(None, {})
    qtbot.addWidget(dialog)
    assert set(dialog.boxes) == set(SAFE) | set(CHOICES)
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
