"""Work done in other processes. No Qt here, so worker processes start quickly.

Every function is defined at the top level and returns small, plain values,
because arguments and results are sent between processes.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from bisect import bisect_left
from collections import Counter, OrderedDict, deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from dataclasses import dataclass
from functools import cache
from importlib import metadata
from io import BytesIO
from pathlib import Path
from typing import Final, cast

from chartography import ChartError, Difficulty, Instrument, Severity, Song, load
from chartography.analysis.files import validate_folder
from chartography.analysis.lyrics import lines, words
from chartography.analysis.scoring import base_score, solo_bonuses, star_cutoffs
from chartography.analysis.starpower import average_multiplier, drum_fills, optimize
from chartography.analysis.stats import nps_curve, summarize, tempo_stats, vocal_stats
from chartography.edit import FIX, IGNORE, FileEdit, mark_explicit, plan_fixes
from chartography.errors import Diagnostic
from chartography.io import read_ini
from chartography.model import (
    AnyTrack,
    DrumNote,
    PhraseKind,
    Section,
    TempoMap,
    Track,
    TrackKey,
)
from chartography.model.enums import InstrumentFamily
from chartography.viz import render_path

from backbeat.audio import audio_formats, length, song_audio
from backbeat.backups import Action, Entry, digest
from backbeat.rules import SONG_LENGTH, Found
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


class Feed[A]:
    """Items waiting for ``run_from_feed``, in order. Some can be moved to the front.

    Safe to use from several threads: the window changes the order while the
    work's thread takes items.
    """

    def __init__(self, items: Iterable[A] = ()) -> None:
        self._lock = threading.Lock()
        self._items: OrderedDict[A, None] = OrderedDict.fromkeys(items)

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def add(self, items: Iterable[A], *, first: bool = False) -> None:
        """Add items, at the end or at the front. One already waiting moves."""
        with self._lock:
            for item in reversed(list(items)) if first else items:
                self._items[item] = None
                self._items.move_to_end(item, last=not first)

    def promote(self, items: Iterable[A]) -> None:
        """Move the items that are still waiting to the front, in the order given."""
        with self._lock:
            for item in reversed(list(items)):
                if item in self._items:
                    self._items.move_to_end(item, last=False)

    def discard(self, item: A) -> bool:
        """Take an item out, if it is waiting. Gives whether it was."""
        with self._lock:
            return self._items.pop(item, 0) is None

    def take(self) -> A | None:
        """The first item, taken out, or ``None`` if there is none."""
        with self._lock:
            return self._items.popitem(last=False)[0] if self._items else None


def run_from_feed[A, T](
    function: Callable[[A], T],
    feed: Feed[A],
    workers: int,
    *,
    stop: Callable[[], bool] = lambda: False,
    started: Callable[[A], None] = lambda item: None,
) -> Iterator[tuple[A, T | BaseException]]:
    """Run a function in processes on items taken from a feed, as each finishes.

    Only one item more than there are processes is sent at a time, so items
    moved to the front of the feed start soon. Ends when the feed is empty and
    everything sent has finished.

    Args:
        function: Defined at the top level, so it can be sent to processes.
        feed: Where items come from. It can change while this runs.
        workers: Number of processes.
        stop: Checked often; when it gives ``True``, this ends without waiting.
        started: Called with each item as it is sent, in this thread.
    """
    pool = ProcessPoolExecutor(workers)
    running: dict[Future[T], A] = {}
    try:
        while not stop():
            while len(running) <= workers and (item := feed.take()) is not None:
                started(item)
                running[pool.submit(function, item)] = item
            if not running:
                return
            done, _ = wait(running, timeout=0.2, return_when=FIRST_COMPLETED)
            for future in done:
                item = running.pop(future)
                try:
                    yield item, future.result()
                except Exception as error:  # One bad song must not stop the others.
                    yield item, error
    finally:
        # Work already running finishes on its own; nothing waits for it.
        pool.shutdown(wait=False, cancel_futures=True)


def describe(error: BaseException) -> str:
    """A one-line message for an error."""
    if isinstance(error, (ChartError, OSError)) and str(error):
        return str(error).splitlines()[0]
    return f"{type(error).__name__}: {error}".splitlines()[0]


# --- Analysis


@dataclass(frozen=True, slots=True)
class Analysis:
    """What is learnt about a song in the background."""

    stats: SongStats | None  # None if the notes could not be read.
    error: str | None  # Why not.
    found: tuple[Found, ...]  # Each mistake's severity, code, source and tick, as reported.
    audio_seconds: float | None = None  # How long the longest audio file lasts.
    audio_formats: tuple[tuple[str, str], ...] = ()  # Each audio file's name and codec.

    @property
    def errors(self) -> int:
        """Mistakes that chartography's checks call errors."""
        return sum(found[0] == "Error" for found in self.found)

    @property
    def warnings(self) -> int:
        """Mistakes they call warnings."""
        return sum(found[0] == "Warning" for found in self.found)


def analyse(chart: Path) -> Analysis:
    """Check a song folder for mistakes, then load the chart and summarise its tracks.

    The check comes first, so that a chart too damaged to load still has its
    mistakes counted. Every mistake is kept, so Settings can decide how much
    each one counts without checking again.
    """
    problems = validate_folder(chart.parent)
    found = tuple(
        (problem.severity.name.title(), problem.code, problem.source or "", problem.tick)
        for problem in problems
    )
    # From the files' headers, for comparing with song_length.
    seconds = length(song_audio(chart.parent)) or None
    formats = audio_formats(chart.parent)
    try:
        return Analysis(summarise(load(chart)), None, found, seconds, formats)
    except Exception as error:  # The mistakes are still worth having.
        return Analysis(None, describe(error), found, seconds, formats)


def instrument_name(instrument: Instrument) -> str:
    """A name for an instrument, for people."""
    return INSTRUMENT_NAMES.get(instrument, instrument.value)


def star_power_multiplier(track: AnyTrack, tempo_map: TempoMap) -> float | None:
    """Average multiplier of the best star power path, in Clone Hero, or ``None``."""
    try:
        return average_multiplier(track, tempo_map).average
    except Exception:  # A track it cannot score is left blank, and the others still show.
        return None


@dataclass(frozen=True, slots=True)
class ActivationRow:
    """One use of star power, for people."""

    start: float  # Seconds.
    end: float
    phrases: int
    overlapped: int
    gain: int
    skipped_fills: int | None


@dataclass(frozen=True, slots=True)
class PathDrawing:
    """The best star power path for one track, and its pictures as PNG files."""

    instrument: str
    difficulty: str
    notation: str
    score: int  # The highest possible, solo bonuses included.
    average: float | None  # Leaves solo bonuses out, as games do.
    activations: tuple[ActivationRow, ...]
    unused_phrases: int
    pages: tuple[bytes, ...]
    solo_bonus: int = 0  # Part of ``score``.


def draw_path(chart: Path, instrument: str, difficulty: str) -> PathDrawing:
    """Find the best star power path for one track, with Clone Hero's rules, and draw it.

    Args:
        chart: Chart file.
        instrument: The instrument's name for people, as ``instrument_name`` gives it.
        difficulty: ``Easy``, ``Medium``, ``Hard`` or ``Expert``.

    Raises:
        ValueError: If the song has no such track.
    """
    level = Difficulty[difficulty.upper()]
    keys = [TrackKey(i, level) for i in Instrument if instrument_name(i) == instrument]
    song = load(chart, tracks=keys)
    charted = [song.tracks[key] for key in keys if key in song.tracks]
    track = next((track for track in charted if track.notes), None)
    if track is None:
        raise ValueError(f"there is no {difficulty} {instrument} part")
    path = optimize(track, song.tempo_map)
    base = base_score(track, song.tempo_map)
    pages = []
    for image in render_path(track, song.tempo_map, path, song=song):
        data = BytesIO()
        image.save(data, "PNG")
        pages.append(data.getvalue())
    seconds = song.tempo_map.tick_to_seconds
    return PathDrawing(
        instrument,
        difficulty,
        path.notation,
        path.total_score,
        (path.score - path.note_bonus) / base if base else None,
        tuple(
            ActivationRow(
                seconds(item.start_tick),
                seconds(item.end_tick),
                item.phrases,
                item.overlapped,
                item.gain,
                item.skipped_fills,
            )
            for item in path.activations
        ),
        path.unused_phrases,
        tuple(pages),
        path.solo_bonus,
    )


Row = tuple[str, str]
"""A statistic's name and its value, both for people."""


@dataclass(frozen=True, slots=True)
class DetailGroup:
    """A heading and the statistics under it."""

    title: str
    rows: tuple[Row, ...]


@dataclass(frozen=True, slots=True)
class TrackDetails:
    """Every statistic of one instrument at one difficulty."""

    instrument: str
    difficulty: str
    groups: tuple[DetailGroup, ...]
    density: tuple[tuple[float, float], ...]  # Seconds and notes per second.
    peak: tuple[float, float] | None = None  # The densest second's time and notes per second.


@dataclass(frozen=True, slots=True)
class SongDetails:
    """Everything chartography knows about a song, for the statistics window."""

    groups: tuple[DetailGroup, ...]
    sections: tuple[tuple[float, str], ...]  # Seconds and name.
    tracks: tuple[TrackDetails, ...]
    seconds: float  # Up to the last note.


PHRASE_NAMES: Final = {
    PhraseKind.STAR_POWER.value: "Star power",
    PhraseKind.SOLO.value: "Solos",
    PhraseKind.DRUM_ACTIVATION.value: "Drum fills (activation lanes)",
    PhraseKind.ROLL_SINGLE.value: "Single-pad rolls",
    PhraseKind.ROLL_DOUBLE.value: "Two-pad rolls",
    PhraseKind.TREMOLO.value: "Tremolo lanes",
    PhraseKind.TRILL.value: "Trill lanes",
    PhraseKind.BIG_ROCK_ENDING.value: "Big rock endings",
    PhraseKind.VERSUS_PLAYER_1.value: "Versus: player 1",
    PhraseKind.VERSUS_PLAYER_2.value: "Versus: player 2",
    PhraseKind.LYRICS.value: "Lyric phrases",
}
"""Names for people of each kind of phrase."""

# Lyric entries are syllables when they have letters or digits once tags are removed.
# The rest only join syllables (``-``, ``_``) or change how text looks.
_TAG: Final = re.compile(r"</?[a-zA-Z][^<>]*>")
_SUNG: Final = re.compile(r"[^\W_]")  # A letter or digit, in any language.

_NOTE_NAMES: Final = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def pitch_name(pitch: int) -> str:
    """A MIDI pitch as a note name, with middle C as C4.

    >>> pitch_name(60), pitch_name(37)
    ('C4', 'C#2')
    """
    return f"{_NOTE_NAMES[pitch % 12]}{pitch // 12 - 1}"


def clock(seconds: float) -> str:
    """Minutes, seconds and thousandths, such as ``3:05.250``.

    >>> clock(185.25)
    '3:05.250'
    """
    minutes, rest = divmod(max(seconds, 0.0), 60)
    return f"{int(minutes)}:{rest:06.3f}"


def _yes(value: bool | None) -> str:
    return "Not set" if value is None else ("Yes" if value else "No")


def _count(rows: Iterable[tuple[str, int]]) -> tuple[Row, ...]:
    return tuple((name, f"{count:,}") for name, count in rows)


def song_details(chart: Path) -> SongDetails:
    """Gather every statistic chartography has for a song.

    This loads the whole chart, so it is done in another process.

    Args:
        chart: Chart file.

    Returns:
        Statistics for the song, then for each charted track.
    """
    song = load(chart)
    meta, tempo = song.metadata, song.tempo_map
    seconds = tempo.tick_to_seconds
    ends = [track.notes[-1].tick for track in song.tracks.values() if track.notes]
    ends += [part.notes[-1].tick for part in song.vocals.values() if part.notes]
    end = max(ends, default=0)
    groups = [
        DetailGroup(
            "Chart",
            (
                ("File", chart.name),
                ("Format", chart.suffix.lstrip(".").lower()),
                ("Resolution", f"{tempo.resolution} ticks per beat"),
                ("Last note", clock(seconds(end))),
                (
                    "Song length (song.ini)",
                    clock(meta.length_ms / 1000) if meta.length_ms else "Not set",
                ),
                ("Audio delay", f"{meta.delay_ms} ms"),
                (
                    "Preview start",
                    clock(meta.preview_start_ms / 1000) if meta.preview_start_ms else "Not set",
                ),
                ("Problems while reading", f"{len(song.diagnostics):,}"),
            ),
        ),
        DetailGroup(
            "Settings",
            (
                (
                    "HOPO frequency",
                    f"{meta.hopo_frequency} ticks" if meta.hopo_frequency else "Default",
                ),
                ("Eighth-note HOPOs", _yes(meta.eighth_note_hopo)),
                (
                    "Sustain cutoff",
                    f"{meta.sustain_cutoff} ticks" if meta.sustain_cutoff else "Default",
                ),
                (
                    "Star power note",
                    str(meta.multiplier_note) if meta.multiplier_note else "Default",
                ),
                ("Pro drums", _yes(meta.pro_drums)),
                ("5-lane drums", _yes(meta.five_lane_drums)),
                *(
                    (f"Rating: {instrument_name(instrument)}", str(rating))
                    for instrument, rating in meta.difficulties.items()
                ),
            ),
        ),
    ]
    stats = tempo_stats(tempo, end)
    groups.append(
        DetailGroup(
            "Tempo",
            (
                ("Lowest BPM", f"{stats.lowest_bpm:g}"),
                ("Highest BPM", f"{stats.highest_bpm:g}"),
                ("Average BPM", f"{stats.average_bpm:.1f}"),
                ("Tempo changes", f"{stats.tempo_changes:,}"),
                ("Time signatures", ", ".join(stats.time_signatures)),
                ("Time signature changes", f"{stats.time_signature_changes:,}"),
                ("Anchors", f"{stats.anchors:,}"),
                ("Measures", f"{stats.measures:.1f}"),
            ),
        )
    )
    texts = Counter(event.text.split(" ")[0] for event in song.events)
    extras = Counter(f"{extra.source}: {extra.kind}" for extra in song.extras)
    for track in song.tracks.values():
        extras.update(f"{extra.source}: {extra.kind}" for extra in track.extras)
    groups.append(
        DetailGroup(
            "Global events",
            (
                ("Sections", f"{len(song.sections):,}"),
                ("Lyric events", f"{len(song.lyric_events):,}"),
                ("Other global events", f"{len(song.events):,}"),
                *_count((f"  {text}", n) for text, n in texts.most_common()),
                ("Unrecognised events", f"{sum(extras.values()):,}"),
                *_count((f"  {kind}", n) for kind, n in extras.most_common()),
            ),
        )
    )
    lyrics = song.lyrics  # Lead vocals, as the game shows them.
    if lyrics or song.vocals:
        # Words of the lead vocals alone, like the other counts: words() reads every part.
        lead = Song(song.metadata, song.tempo_map, lyric_events=lyrics)
        sung = sum(bool(_SUNG.search(_TAG.sub("", lyric.text))) for lyric in lyrics)
        groups.append(
            DetailGroup(
                "Lyrics (lead vocals)",
                (
                    ("Lyric entries", f"{len(lyrics):,}"),
                    ("Sung syllables", f"{sung:,}"),
                    ("Words", f"{len(words(lead)):,}"),
                    ("Lines", f"{len(lines(song)):,}"),
                ),
            )
        )
    for instrument, part in song.vocals.items():
        if not part.notes:
            continue
        vocal = vocal_stats(part)
        low, high = vocal.lowest_pitch, vocal.highest_pitch
        part_name = (
            "Vocals"
            if instrument is Instrument.VOCALS
            else instrument.value.replace("_", " ").title()
        )
        groups.append(
            DetailGroup(
                part_name,
                (
                    ("Notes", f"{vocal.notes:,}"),
                    ("With a pitch", f"{vocal.pitched:,}"),
                    ("Without a pitch", f"{vocal.unpitched:,}"),
                    (
                        "Range",
                        f"{pitch_name(low)} to {pitch_name(high)}"
                        if low is not None and high is not None
                        else "None",
                    ),
                    ("Percussion hits", f"{vocal.percussion:,}"),
                    ("Lyric phrases", f"{vocal.phrases:,}"),
                    ("Star power phrases", f"{vocal.star_power_phrases:,}"),
                ),
            )
        )
    if song.diagnostics:
        codes = Counter(problem.code for problem in song.diagnostics)
        groups.append(DetailGroup("Problems while reading", _count(codes.most_common())))
    sections = tuple((seconds(section.tick), section.name) for section in song.sections)
    order = list(Instrument)
    tracks = tuple(
        _track_details(track, tempo, song.sections)
        for _, track in sorted(
            song.tracks.items(),
            key=lambda item: (order.index(item[0].instrument), -item[0].difficulty),
        )
        if track.notes
    )
    return SongDetails(tuple(groups), sections, tracks, seconds(end))


_DENSITY_POINTS: Final = 600  # Enough for a graph across a wide window.


def _track_details(track: AnyTrack, tempo: TempoMap, sections: Sequence[Section]) -> TrackDetails:
    stats = summarize(track, tempo)
    drums = track.key.instrument is Instrument.DRUMS
    single = len(track.notes) - stats.chords
    notes = DetailGroup(
        "Notes",
        (
            ("Notes", f"{stats.notes:,}" + (" (every pad)" if drums else "")),
            ("Single notes", f"{single:,}"),
            ("Chords", f"{stats.chords:,}"),
            *(() if drums else (("Open notes", f"{stats.open_notes:,}"),)),
            # Only 5-lane drums can have sustains, so most drum tracks leave them out.
            *(
                ()
                if drums and not stats.sustains
                else (
                    ("Sustains", f"{stats.sustains:,}"),
                    ("Time holding sustains", f"{stats.sustain_seconds:.1f} s"),
                    ("Longest sustain", f"{stats.longest_sustain_seconds:.2f} s"),
                )
            ),
            ("First note", clock(stats.first_note_seconds)),
            ("Last note", clock(stats.last_note_seconds)),
        ),
    )
    curve = nps_curve(track, tempo)
    # The densest second, found as summarize finds the peak: a second from a note on.
    times = [tempo.tick_to_seconds(note.tick) for note in track.notes]
    counts = [bisect_left(times, time + 1.0) - index for index, time in enumerate(times)]
    densest = times[counts.index(max(counts))]
    peak = (densest + 0.5, stats.peak_nps)
    density = DetailGroup(
        "Density",
        (
            ("Average notes per second", f"{stats.average_nps:.2f}"),
            ("Peak notes per second", f"{stats.peak_nps:g}"),
            ("Densest second", f"{clock(densest)} to {clock(densest + 1)}"),
        ),
    )
    groups = [notes, density]
    if not drums:
        groups.append(
            DetailGroup(
                "Note types",
                (
                    ("Strums", f"{stats.strums:,}"),
                    ("HOPOs", f"{stats.hopos:,}"),
                    ("Taps", f"{stats.taps:,}"),
                ),
            )
        )
    groups.append(
        DetailGroup("Lanes" if not drums else "Pads", _count(sorted(stats.lanes.items())))
    )
    groups.append(
        DetailGroup(
            "Modifiers",
            _count(sorted(stats.modifiers.items())) or (("None", ""),),
        )
    )
    groups.append(
        DetailGroup(
            "Phrases",
            _count((PHRASE_NAMES.get(kind, kind), n) for kind, n in stats.phrases.items())
            or (("None", ""),),
        )
    )
    base = base_score(track, tempo)
    solos = solo_bonuses(track)
    scoring: list[Row] = [
        ("Base score (1x, no solos)", f"{base:,}"),
        ("Solo bonuses", f"{len(solos):,} worth {sum(s.points for s in solos):,}"),
    ]
    scoring += [
        (f"{n} stars", f"{score:,}") for n, score in sorted(star_cutoffs(track, tempo).items())
    ]
    if drums:
        fills = drum_fills(cast(Track[DrumNote], track), tempo)
        generated = sum(fill.generated for fill in fills)
        scoring.append(
            ("Activation fills", f"{len(fills):,}" + (" (made up)" if generated else ""))
        )
    groups.append(DetailGroup("Scoring", tuple(scoring)))
    settings: list[Row] = []
    if track.hopo_threshold is not None:
        settings.append(("HOPO threshold", f"{track.hopo_threshold} ticks"))
    if track.base_score_sustain:
        settings.append(("Shortest scored sustain", f"{track.base_score_sustain} ticks"))
    if track.drum_kit is not None:
        settings.append(("Drum kit", track.drum_kit.value.replace("_", " ").capitalize()))
    settings += [
        ("Track events", f"{len(track.events):,}"),
        ("Unrecognised events", f"{len(track.extras):,}"),
    ]
    groups.append(DetailGroup("Track", tuple(settings)))
    if sections:
        title = "Notes per section (a chord counts once)"
        groups.append(DetailGroup(title, _per_section(track, tempo, sections)))
    return TrackDetails(
        instrument_name(track.key.instrument),
        track.key.difficulty.name.title(),
        tuple(groups),
        _thin(curve),
        peak,
    )


def _per_section(track: AnyTrack, tempo: TempoMap, sections: Sequence[Section]) -> tuple[Row, ...]:
    """Notes and notes per second in each section, counting a chord once."""
    rows = []
    ends = [section.tick for section in sections[1:]] + [track.notes[-1].tick + 1]
    for section, end in zip(sections, ends, strict=True):
        count = len(track.between(section.tick, end))
        span = tempo.tick_to_seconds(end) - tempo.tick_to_seconds(section.tick)
        nps = count / span if span > 0 else 0.0
        rows.append((section.name, f"{count:,}  ({nps:.1f}/s)"))
    return tuple(rows)


def _thin(curve: Sequence[tuple[float, float]]) -> tuple[tuple[float, float], ...]:
    """Fewer points for a graph, keeping each stretch's highest value."""
    if len(curve) <= _DENSITY_POINTS:
        return tuple(curve)
    step = len(curve) / _DENSITY_POINTS
    return tuple(
        max(curve[int(i * step) : int((i + 1) * step)], key=lambda point: point[1])
        for i in range(_DENSITY_POINTS)
    )


def lyric_lines(chart: Path) -> list[str]:
    """A song's lyrics, one line for each phrase, as Clone Hero shows them."""
    song = load(chart, tracks=())
    return [line.text for line in lines(song)]


ALL: Final = "All"
"""Stands for every difficulty at once."""


Multipliers = dict[tuple[str, str], float | None]
"""Average star power multiplier by instrument and difficulty, as ``multipliers`` gives."""


def multipliers(chart: Path, difficulty: str) -> Multipliers:
    """Average star power multiplier of every instrument at one difficulty, or all.

    This is slow: about a second a song for every difficulty.

    Args:
        chart: Chart file.
        difficulty: ``Easy``, ``Medium``, ``Hard``, ``Expert`` or ``All``. The
            chart is loaded once, however many difficulties there are.

    Returns:
        The multiplier for each charted track, by the names for people of its
        instrument and difficulty, such as ``("Guitar", "Expert")``.
    """
    levels = list(Difficulty) if difficulty == ALL else [Difficulty[difficulty.upper()]]
    keys = [
        TrackKey(instrument, level)
        for instrument in Instrument
        if instrument.family is not InstrumentFamily.VOCALS
        for level in levels
    ]
    song = load(chart, tracks=keys)
    return {
        (instrument_name(key.instrument), key.difficulty.name.title()): star_power_multiplier(
            track, song.tempo_map
        )
        for key, track in song.tracks.items()
        if track.notes
    }


def all_multipliers(chart: Path) -> Multipliers:
    """``multipliers`` for every difficulty, as one function a pool can run."""
    return multipliers(chart, ALL)


MULTIPLIER_VERSION: Final = 1
"""Raise this when Backbeat's multipliers change, so saved ones are worked out again."""

# song.ini keys that only describe the song, and cannot change its score.
_DISPLAY_KEYS: Final = frozenset(
    {
        "name", "artist", "album", "genre", "year", "charter", "frets", "icon",
        "playlist", "sub_playlist", "playlist_track", "album_track", "track",
        "loading_phrase", "explicit_lyrics", "preview_start_time", "preview_end_time",
        "song_length", "video_start_time", "video_end_time", "video_loop", "cover",
        "background", "video", "tags", "rating", "count", "lyrics", "modchart",
    }
)  # fmt: skip


@cache
def _engine_version() -> str:
    try:
        return metadata.version("chartography")
    except metadata.PackageNotFoundError:
        return "unknown"


def multiplier_stamp(size: int, modified_ns: int, settings: Mapping[str, str]) -> str:
    """What a song's saved multipliers depend on, to know when they are out of date.

    Args:
        size: The chart file's size in bytes.
        modified_ns: When the chart file last changed, from ``os.stat``.
        settings: The values in ``song.ini``. Ones that only describe the song,
            such as its name and difficulty ratings, are left out, so editing
            them keeps the saved multipliers.

    Returns:
        Text that changes whenever anything the multipliers depend on changes,
        including Backbeat's and chartography's versions.

    >>> a = multiplier_stamp(10, 5, {"name": "A", "multiplier_note": "116"})
    >>> a == multiplier_stamp(10, 5, {"name": "B", "diff_guitar": "3", "multiplier_note": "116"})
    True
    >>> a == multiplier_stamp(10, 5, {"name": "A"})
    False
    """
    kept = sorted(
        (key.lower(), value.strip())
        for key, value in settings.items()
        if key.lower() not in _DISPLAY_KEYS and not key.lower().startswith("diff_")
    )
    digest = hashlib.sha256(json.dumps(kept).encode()).hexdigest()[:16]
    return f"{MULTIPLIER_VERSION}/{_engine_version()}/{size}/{modified_ns}/{digest}"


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
            )
        )
    vocals = _vocal_summaries(song)
    charted = [key.instrument for key, track in song.tracks.items() if track.notes]
    charted += [instrument for instrument, vocals in song.vocals.items() if vocals.notes]
    names = [instrument_name(i) for i in sorted(set(charted), key=order.index)]
    last = max(
        (track.notes[-1].tick for track in song.tracks.values() if track.notes), default=None
    )
    return SongStats(
        instruments=tuple(dict.fromkeys(names)),
        tracks=tuple(tracks),
        vocals=vocals,
        notes=max(expert_notes, default=None),
        peak_nps=max(expert_nps, default=None),
        sections=len(song.sections),
        has_lyrics=bool(song.lyrics),
        chart_seconds=None if last is None else song.tempo_map.tick_to_seconds(last),
        problems=tuple(f"{p.severity.name.title()}: {p.message}" for p in song.diagnostics[:50]),
    )


def _vocal_summaries(song: Song) -> tuple[TrackSummary, ...]:
    """Lead vocals and harmonies, with no difficulty, as charts have none for vocals.

    The harmony parts are sung together, so Harmonies are the busiest part: the
    most notes, and the highest peak, of any one of them.
    """
    found: dict[str, list[TrackSummary]] = {}
    for instrument, part in song.vocals.items():
        if not part.notes:
            continue
        curve = nps_curve(part, song.tempo_map)  # Vocals too, from chartography 0.1.2.
        counts = vocal_stats(part)
        seconds = song.tempo_map.tick_to_seconds
        span = seconds(part.notes[-1].tick) - seconds(part.notes[0].tick)
        name = instrument_name(instrument)
        found.setdefault(name, []).append(
            TrackSummary(
                name,
                "",
                counts.notes,
                max((nps for _, nps in curve), default=0.0),
                round(counts.notes / span, 1) if span > 0 else 0.0,
                counts.star_power_phrases,
                0,
            )
        )
    return tuple(
        max(parts, key=lambda part: (part.notes, part.peak_nps)) for parts in found.values()
    )


# --- Checking


@dataclass(frozen=True, slots=True)
class Problem:
    """A mistake found in a song folder."""

    severity: str
    code: str
    message: str
    source: str
    seconds: float | None = None  # Where in the song, for problems in the chart.
    section: str = ""  # The practice section it is in.
    tick: int | None = None  # Where in the chart, to fix it.

    def diagnostic(self) -> Diagnostic:
        """The problem as chartography gives it, to fix it."""
        return Diagnostic(
            Severity[self.severity.upper()], self.code, self.message, self.tick, self.source or None
        )


def check(folder: Path) -> list[Problem]:
    """Check a song folder for mistakes, with the time of each problem in the chart."""
    found = validate_folder(folder)
    song = None
    if any(item.tick is not None for item in found):
        try:
            song = load(folder, tracks=())  # Only the timing and sections are needed.
        except Exception:  # A chart too damaged to load says so among the problems.
            song = None
    problems = []
    for item in found:
        seconds, section = None, ""
        if song is not None and item.tick is not None:
            seconds = song.tempo_map.tick_to_seconds(item.tick)
            before = [s.name for s in song.sections if s.tick <= item.tick]
            section = before[-1] if before else ""
        problems.append(
            Problem(
                item.severity.name.title(),
                item.code,
                item.message,
                item.source or "",
                seconds,
                section,
                item.tick,
            )
        )
    return problems


def timestamp(seconds: float | None) -> str:
    """A time in a song, such as ``1:05.250``, or nothing.

    >>> timestamp(65.25)
    '1:05.250'
    """
    if seconds is None:
        return ""
    minutes, rest = divmod(max(seconds, 0.0), 60)
    return f"{int(minutes)}:{rest:06.3f}"


# --- Planning and saving file changes


@dataclass(frozen=True, slots=True)
class FileChange:
    """A planned or saved change to one file, without its contents."""

    path: Path
    creates: bool
    changes: tuple[str, ...]
    removes: bool = False
    after: str | None = None  # Fingerprint of what was written, to revert it.

    @staticmethod
    def of(edit: FileEdit) -> FileChange:
        """The change, without its contents."""
        return FileChange(edit.path, edit.creates, edit.changes, edit.removes, digest(edit.after))

    def entry(self) -> Entry:
        """What to record for reverting it."""
        action: Action = "created" if self.creates else "removed" if self.removes else "changed"
        return Entry(self.path, action, self.after)


@dataclass(frozen=True, slots=True)
class EditJob:
    """Plans file changes for a song folder, and saves them if ``backup`` is set.

    Planning and saving happen in the worker process, so image contents never
    reach the window, and nothing is kept in memory for long.
    """

    function: Callable[[Path], FileEdit | Iterable[FileEdit] | None]
    backup: str | None = None

    def __call__(self, folder: Path) -> EditResult:
        planned = self.function(folder)
        edits = [planned] if isinstance(planned, FileEdit) else list(planned or ())
        edits = [edit for edit in edits if edit.changed]
        if len({edit.path for edit in edits}) < len(edits):
            raise ValueError("the same file would be changed twice")
        return EditResult(*_save_all(edits, self.backup))


@dataclass(frozen=True, slots=True)
class EditResult:
    """The files a song's change would change, or did, and any that failed to save."""

    changes: tuple[FileChange, ...]
    errors: tuple[str, ...] = ()


def _save_all(
    edits: Iterable[FileEdit], backup: str | None
) -> tuple[tuple[FileChange, ...], tuple[str, ...]]:
    """Save edits one at a time, if there is a backup folder, so one failure keeps the
    others, and what was saved can still be recorded and reverted."""
    changes, errors = [], []
    for edit in edits:
        if backup is not None:
            try:
                edit.save(backup=backup)
            except Exception as error:  # The others are still saved.
                errors.append(f"{edit.path.name}: {describe(error)}")
                continue
        changes.append(FileChange.of(edit))
    return tuple(changes), tuple(errors)


@dataclass(frozen=True, slots=True)
class FixResult:
    """What fixing a song's mistakes would do, or did.

    Attributes:
        changes: The files, without their contents.
        fixed: Each mistake fixed, and how.
        skipped: Each mistake left alone, and why.
    """

    changes: tuple[FileChange, ...]
    fixed: tuple[tuple[Problem, str], ...]
    skipped: tuple[tuple[Problem, str], ...]
    errors: tuple[str, ...] = ()  # Files that failed to save.


@dataclass(frozen=True, slots=True)
class FixJob:
    """Plans fixes for some mistakes in a song folder, and saves them if ``backup`` is set.

    Like ``EditJob``, the fixes are planned again when saving, in the worker
    process, so the files as they are then are what gets fixed.

    Attributes:
        choices: How to fix each kind of mistake that has a choice.
        backup: Folder to copy originals to when saving, or ``None`` to only plan.
    """

    choices: tuple[tuple[str, str], ...]
    backup: str | None = None

    def __call__(self, item: tuple[Path, tuple[Problem, ...]]) -> FixResult:
        folder, problems = item
        choices = dict(self.choices)
        # Backbeat's own: song_length, from the audio, set with chartography's fixes so
        # that song.ini is changed once.
        ini: dict[str, str] = {}
        fixed: list[tuple[Problem, str]] = []
        skipped: list[tuple[Problem, str]] = []
        lengths = [problem for problem in problems if problem.code == SONG_LENGTH]
        if lengths:
            seconds = length(song_audio(folder))
            if choices.get(SONG_LENGTH, FIX) == IGNORE:
                skipped += [(p, "Ignored, as chosen in the settings") for p in lengths]
            elif not seconds:
                skipped += [(p, "The audio cannot be read") for p in lengths]
            else:
                milliseconds = round(seconds * 1000)
                ini["song_length"] = str(milliseconds)
                what = f"Set song_length to {milliseconds:,} ms, how long the audio lasts"
                fixed += [(p, what) for p in lengths]
        by_diagnostic = {p.diagnostic(): p for p in problems if p.code != SONG_LENGTH}
        plan = plan_fixes(folder, list(by_diagnostic), choices, ini=ini)
        changes, errors = _save_all(plan.edits, self.backup)
        return FixResult(
            changes,
            (*fixed, *((by_diagnostic[d], what) for d, what in plan.fixed)),
            (*skipped, *((by_diagnostic[d], why) for d, why in plan.skipped)),
            errors,
        )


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
        if edit is None or edit.after is None:  # An ini edit never removes the file.
            return ExplicitResult(None, "")
        value = read_ini(edit.after).raw.get("explicit_lyrics")
        found = next((note[7:] for note in edit.changes if note.startswith("found: ")), "")
        return ExplicitResult(value, found)
