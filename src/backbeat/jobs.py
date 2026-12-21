"""Work done in other processes. No Qt here, so worker processes start quickly.

Every function is defined at the top level and returns small, plain values,
because arguments and results are sent between processes.
"""

from __future__ import annotations

import os
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from chartography import ChartError, Difficulty, Instrument, Song, load
from chartography.analysis.files import validate_folder
from chartography.analysis.starpower import average_multiplier
from chartography.analysis.stats import summarize
from chartography.edit import FileEdit, mark_explicit
from chartography.io import read_ini
from chartography.model import AnyTrack, TempoMap

from backbeat.songs import SongStats, TrackSummary

INSTRUMENT_NAMES: Final = {
    Instrument.GUITAR: "Guitar",
    Instrument.COOP_GUITAR: "Co-op guitar",
    Instrument.BASS: "Bass",
    Instrument.RHYTHM: "Rhythm",
    Instrument.KEYS: "Keys",
    Instrument.GHL_GUITAR: "GHL guitar",
    Instrument.GHL_COOP_GUITAR: "GHL co-op",
    Instrument.GHL_BASS: "GHL bass",
    Instrument.GHL_RHYTHM: "GHL rhythm",
    Instrument.GHL_KEYS: "GHL keys",
    Instrument.DRUMS: "Drums",
    Instrument.VOCALS: "Vocals",
    Instrument.HARMONY_1: "Harmonies",
    Instrument.HARMONY_2: "Harmonies",
    Instrument.HARMONY_3: "Harmonies",
}


# --- Running in a pool


def default_workers(count: int) -> int:
    """Up to four processes, and no more than there are songs."""
    return max(1, min(os.cpu_count() or 1, 4, count))


def run_in_pool[A, T](
    function: Callable[[A], T], items: Iterable[A], workers: int
) -> Iterator[tuple[A, T | BaseException]]:
    """Run a function in processes, giving each item with its result, in order.

    Only a few results wait at a time, so memory stays low. A function that
    raises gives its exception as the result. Closing the iterator stops the
    work that has not started.
    """
    pool = ProcessPoolExecutor(workers)
    waiting: deque[tuple[A, Future[T]]] = deque()

    def finish() -> tuple[A, T | BaseException]:
        item, future = waiting.popleft()
        try:
            return item, future.result()
        except Exception as error:  # One bad song must not stop the others.
            return item, error

    try:
        for item in items:
            waiting.append((item, pool.submit(function, item)))
            if len(waiting) >= workers * 4:
                yield finish()
        while waiting:
            yield finish()
    finally:
        pool.shutdown(cancel_futures=True)


def describe(error: BaseException) -> str:
    """A one-line message for an error."""
    if isinstance(error, (ChartError, OSError)) and str(error):
        return str(error).splitlines()[0]
    return f"{type(error).__name__}: {error}".splitlines()[0]


# --- Analysis


def analyse(chart: Path) -> SongStats:
    """Load a chart and summarise its tracks."""
    song = load(chart)
    return summarise(song)


def instrument_name(instrument: Instrument) -> str:
    """A name for an instrument, for people."""
    return INSTRUMENT_NAMES.get(instrument, instrument.value)


def star_power_multiplier(track: AnyTrack, tempo_map: TempoMap) -> float | None:
    """Average multiplier of the best star power path, in Clone Hero, or ``None``."""
    try:
        return average_multiplier(track, tempo_map).average
    except Exception:  # A track it cannot score still has its other statistics.
        return None


def summarise(song: Song) -> SongStats:
    """Summarise a loaded song."""
    order = list(Instrument)
    tracks = []
    expert_notes, expert_nps = [], []
    for key, track in sorted(
        song.tracks.items(), key=lambda item: (order.index(item[0].instrument), -item[0].difficulty)
    ):
        stats = summarize(track, song.tempo_map)
        if not stats.notes:
            continue
        notes = stats.notes  # On drums, every pad.
        if key.difficulty is Difficulty.EXPERT:
            expert_notes.append(notes)
            expert_nps.append(stats.peak_nps)
        tracks.append(
            TrackSummary(
                instrument_name(key.instrument),
                key.difficulty.name.title(),
                notes,
                stats.peak_nps,
                stats.average_nps,
                stats.star_power_phrases,
                stats.solos,
                star_power_multiplier(track, song.tempo_map),
            )
        )
    charted = [key.instrument for key, track in song.tracks.items() if track.notes]
    charted += [instrument for instrument, vocals in song.vocals.items() if vocals.notes]
    names = [instrument_name(i) for i in sorted(set(charted), key=order.index)]
    last = max(
        (track.notes[-1].tick for track in song.tracks.values() if track.notes), default=None
    )
    return SongStats(
        instruments=tuple(dict.fromkeys(names)),
        tracks=tuple(tracks),
        notes=max(expert_notes, default=None),
        peak_nps=max(expert_nps, default=None),
        sections=len(song.sections),
        has_lyrics=bool(song.lyrics),
        chart_seconds=None if last is None else song.tempo_map.tick_to_seconds(last),
        problems=tuple(f"{p.severity.name.title()}: {p.message}" for p in song.diagnostics[:50]),
    )


# --- Checking


@dataclass(frozen=True, slots=True)
class Problem:
    """A mistake found in a song folder."""

    severity: str
    code: str
    message: str
    source: str


def check(folder: Path) -> list[Problem]:
    """Check a song folder for mistakes."""
    return [
        Problem(item.severity.name.title(), item.code, item.message, item.source or "")
        for item in validate_folder(folder)
    ]


# --- Planning and saving file changes


@dataclass(frozen=True, slots=True)
class FileChange:
    """A planned or saved change to one file, without its contents."""

    path: Path
    creates: bool
    changes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class EditJob:
    """Plans file changes for a song folder, and saves them if ``backup`` is set.

    Planning and saving happen in the worker process, so image contents never
    reach the window, and nothing is kept in memory for long.
    """

    function: Callable[[Path], FileEdit | Iterable[FileEdit] | None]
    backup: str | None = None

    def __call__(self, folder: Path) -> list[FileChange]:
        planned = self.function(folder)
        edits = [planned] if isinstance(planned, FileEdit) else list(planned or ())
        edits = [edit for edit in edits if edit.changed]
        if len({edit.path for edit in edits}) < len(edits):
            raise ValueError("the same file would be changed twice")
        found = []
        for edit in edits:
            if self.backup is not None:
                edit.save(backup=self.backup)
            found.append(FileChange(edit.path, edit.creates, edit.changes))
        return found


@dataclass(frozen=True, slots=True)
class ExplicitResult:
    """What ``mark_explicit`` would set, as a value to stage."""

    value: str | None
    found: str


@dataclass(frozen=True, slots=True)
class ExplicitJob:
    """Works out ``explicit_lyrics`` for a song folder, without saving anything."""

    mark_clean: bool = False
    overwrite: bool = False

    def __call__(self, folder: Path) -> ExplicitResult:
        edit = mark_explicit(
            folder, mark_clean=self.mark_clean, overwrite=self.overwrite, create=True
        )
        if edit is None:
            return ExplicitResult(None, "")
        value = read_ini(edit.after).raw.get("explicit_lyrics")
        found = next((note[7:] for note in edit.changes if note.startswith("found: ")), "")
        return ExplicitResult(value, found)


def fetch_word_list() -> None:
    """Download the list of slurs once, before several processes need it."""
    from chartography.analysis import profanity

    profanity._strong_words()
