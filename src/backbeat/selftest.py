"""``Backbeat --self-test FOLDER REPORT``: check that a built Backbeat works, then quit.

It opens the folder as a person would, waits for the background work that runs in
other processes, and checks that the bundled pictures and the audio libraries
load. Nothing is played aloud, and no song is changed. The results are written
to REPORT as JSON, and the exit code is 0 only if everything worked.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from backbeat import paths
from backbeat.window import APP_ICON, MainWindow, app_icon

TIMEOUT_SECONDS = 180


def run(app: QApplication, window: MainWindow, folder: Path, report: Path) -> int:
    """Open a folder, wait for every background job, check, and write the report."""
    started = time.monotonic()
    result: dict[str, Any] = {"frozen": bool(getattr(sys, "frozen", False))}
    window.auto_analyse = True
    if not window.open_folder(folder):
        result["error"] = f"could not open {folder}"
        return _finish(report, result, ok=False)

    def done() -> bool:
        working = window.busy or window.analysing or window.working_out_multipliers
        return not working and time.monotonic() - started > 1

    def check() -> None:
        if not done() and time.monotonic() - started < TIMEOUT_SECONDS:
            return
        timer.stop()
        app.exit(_report(window, folder, report, result, time.monotonic() - started))

    timer = QTimer()
    timer.timeout.connect(check)
    timer.start(250)
    return app.exec()


def _report(
    window: MainWindow, folder: Path, report: Path, result: dict[str, Any], seconds: float
) -> int:
    from backbeat.audio import output_devices, song_audio
    from backbeat.table import icon_pixmap

    records = window.model.records
    result.update(
        seconds=round(seconds, 1),
        folder=str(folder),
        data_folder=str(paths.data_folder()),
        portable=paths.portable_folder() is not None,
        songs=len(records),
        checked=sum(record.found is not None for record in records),
        notes_read=sum(record.stats is not None for record in records),
        multipliers=sum(record.multipliers_done for record in records),
        app_icon=APP_ICON.is_file() and not app_icon().isNull(),
        difficulty_icon=icon_pixmap("5-Fret Guitar", "5", 30) is not None,
    )
    # The list of slurs for Check explicit lyrics must be included, so that nothing is
    # downloaded. chartography before 0.1.1 downloaded it: that is reported, not done.
    from chartography.analysis import profanity

    if hasattr(profanity, "unmask"):
        try:
            result["word_list"] = len(profanity._word_list()) > 0
        except Exception as error:  # Reported, so a broken build shows why.
            result["word_list_error"] = f"{type(error).__name__}: {error}"
    else:
        result["word_list_error"] = "chartography is too old: it downloads the list"
    try:  # The libraries' native parts, bundled with the program. Nothing is played.
        import soundfile

        result["soundfile"] = soundfile.__libsndfile_version__
        audio = [path for record in records for path in song_audio(record.folder)]
        if audio:
            result["audio_read"] = soundfile.info(str(audio[0])).duration > 0
        result["output_devices"] = len(output_devices())
    except Exception as error:  # Reported, so a broken build shows why.
        result["audio_error"] = f"{type(error).__name__}: {error}"
    ok = (
        result["songs"] > 0
        and result["checked"] == result["songs"]
        and result["multipliers"] == result["songs"]
        and result["app_icon"]
        and result["difficulty_icon"]
        and "audio_error" not in result
        and "word_list_error" not in result
        and result.get("audio_read", True)
    )
    return _finish(report, result, ok=ok)


def _finish(report: Path, result: dict[str, Any], *, ok: bool) -> int:
    result["ok"] = ok
    report.write_text(json.dumps(result, indent=1), encoding="utf-8")
    return 0 if ok else 1
