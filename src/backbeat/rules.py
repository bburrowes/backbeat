"""How serious each kind of mistake is: Bridge's own checks as Bridge has them, and
the rest as the person chooses in Settings. No Qt here.

Bridge's chart checker is scan-chart's, which chartography ports, so those checks
keep their severities, and results match Bridge. The others are chartography's
and Backbeat's own, so they are the person's to tune or turn off.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Final

from chartography.edit import FIX, IGNORE, can_fix, default_choice, options

from backbeat.ignores import IssueKey

DEFAULT: Final = "default"  # As chartography reports it.
OFF: Final = "off"  # Not shown or counted at all.
SEVERITIES: Final = ("Error", "Warning", "Info")

BRIDGE_CODES: Final = frozenset(
    {
        # In the chart.
        "no-notes", "misaligned-time-signature", "bad-end-event", "empty-star-power",
        "empty-solo-section", "empty-flex-lane", "broken-note", "invalid-chord", "invalid-lyric",
        "no-expert", "difficulty-not-reduced", "is-default-b-p-m", "no-sections",
        "small-leading-silence", "no-star-power", "no-drum-activation-lanes",
        "difficulty-forbidden-note", "bad-sustain-gap", "baby-sustain",
        # In the folder.
        "no-chart", "invalid-chart", "bad-chart", "multiple-chart", "no-metadata",
        "invalid-metadata", "invalid-ini", "multiple-ini-files", "bad-ini-line", "missing-value",
        "invalid-value", "extra-value", "no-audio", "invalid-audio", "multiple-audio",
        "no-album-art", "bad-album-art", "album-art-size", "multiple-album-art", "bad-video",
        "multiple-video",
    }
)  # fmt: skip
"""Checks Bridge makes, which always keep their severity."""

LOW_MULTIPLIER: Final = "sp-multiplier-low"
HIGH_MULTIPLIER: Final = "sp-multiplier-high"
SONG_LENGTH: Final = "song-length-mismatch"
LENGTH_SOURCE: Final = "song.ini"  # Where a song_length mismatch is said to be.
LATE_PREVIEW: Final = "late-preview"
MISSING_FIELD: Final = "missing-field"
AUDIO_FORMAT: Final = "audio-format"
AUDIO_FORMATS: Final = {
    "opus": "Opus",
    "vorbis": "Ogg Vorbis",
    "mp3": "MP3",
    "wav": "WAV",
    "flac": "FLAC",
}
"""Audio codecs, by the name ``audio.codec_of`` gives, with names for people."""
REQUIRED_SEVERITIES: Final = ("Error", "Warning")
"""How a missing required field can be flagged."""

Found = tuple[str, str, str, int | None]
"""A problem from the check: its severity, code, source and tick."""
BACKBEAT_CODES: Final = frozenset(
    {LOW_MULTIPLIER, HIGH_MULTIPLIER, SONG_LENGTH, LATE_PREVIEW, MISSING_FIELD, AUDIO_FORMAT}
)
"""Checks Backbeat makes itself. Only ``OWN_FIXES`` can be fixed."""


OWN_FIXES: Final = {SONG_LENGTH: "Set song_length to exactly how long the audio lasts"}
"""Mistakes of Backbeat's own with one obvious fix, which Backbeat makes itself."""


def fix_options(code: str) -> Mapping[str, str]:
    """The ways a kind of mistake can be fixed, Backbeat's own included.

    >>> list(fix_options(SONG_LENGTH)), list(fix_options("broken-note"))[:1]
    (['fix', 'ignore'], ['ignore'])
    """
    if code in OWN_FIXES:
        return {FIX: OWN_FIXES[code], IGNORE: "Make no changes"}
    return options(code)


def default_fix(code: str) -> str:
    """How a kind of mistake is fixed when Settings say nothing."""
    return FIX if code in OWN_FIXES else default_choice(code)


def fixable(code: str, choices: Mapping[str, str]) -> bool:
    """Whether a kind of mistake would be fixed, with the choices in Settings.

    >>> fixable(SONG_LENGTH, {}), fixable(SONG_LENGTH, {SONG_LENGTH: IGNORE})
    (True, False)
    >>> fixable("invalid-audio", {}), fixable(LOW_MULTIPLIER, {})
    (True, False)
    """
    if code in OWN_FIXES:
        return choices.get(code, FIX) != IGNORE
    return can_fix(code, choices)


def _clock(seconds: float) -> str:
    """``3:05.250``."""
    minutes, rest = divmod(max(seconds, 0.0), 60)
    return f"{int(minutes)}:{rest:06.3f}"


@dataclass(frozen=True, slots=True)
class LengthProblem:
    """``song_length`` that does not match how long the audio lasts."""

    song_length_ms: int
    audio_seconds: float
    severity: str = "Error"
    code: str = SONG_LENGTH
    source: str = LENGTH_SOURCE

    @property
    def message(self) -> str:
        """What is wrong, for people."""
        audio_ms = round(self.audio_seconds * 1000)
        return (
            f"song_length is {_clock(self.song_length_ms / 1000)} ({self.song_length_ms:,} ms), "
            f"but the audio lasts {_clock(self.audio_seconds)} ({audio_ms:,} ms)"
        )


@dataclass(frozen=True, slots=True)
class PreviewProblem:
    """``preview_start_time`` so near the end that the preview in game is cut short."""

    preview_ms: int
    end_seconds: float  # When the song ends.
    needed_seconds: float  # How long the preview should be able to play.
    severity: str = "Warning"
    code: str = LATE_PREVIEW
    source: str = LENGTH_SOURCE

    @property
    def message(self) -> str:
        """What is wrong, for people."""
        left = self.end_seconds - self.preview_ms / 1000
        return (
            f"preview_start_time is {_clock(self.preview_ms / 1000)} ({self.preview_ms:,} ms), "
            f"{max(left, 0.0):.1f} s before the song ends at {_clock(self.end_seconds)}, "
            f"so the preview ends early: it needs {self.needed_seconds:g} s"
        )


@dataclass(frozen=True, slots=True)
class MissingField:
    """A field the person requires that ``song.ini`` lacks, or leaves blank."""

    key: str
    severity: str = "Warning"
    code: str = MISSING_FIELD

    @property
    def source(self) -> str:
        """Where it is missing from. Each field is its own issue, to ignore apart."""
        return f"{LENGTH_SOURCE}: {self.key}"

    @property
    def message(self) -> str:
        """What is wrong, for people."""
        return f"song.ini has no value for {self.key}, which is required"


@dataclass(frozen=True, slots=True)
class FormatProblem:
    """An audio file in a format the person does not allow."""

    file: str
    codec: str
    allowed: tuple[str, ...]
    severity: str = "Warning"
    code: str = AUDIO_FORMAT

    @property
    def source(self) -> str:
        """The file. Each is its own issue, to ignore apart."""
        return self.file

    @property
    def message(self) -> str:
        """What is wrong, for people."""
        name = AUDIO_FORMATS.get(self.codec, self.codec.upper())
        allowed = ", ".join(AUDIO_FORMATS.get(c, c) for c in self.allowed) or "none"
        return (
            f"{self.file} is {name}, which is not an allowed format ({allowed}). "
            "Songs ▸ Convert audio can convert it"
        )


SongProblem = LengthProblem | PreviewProblem | MissingField | FormatProblem
"""A mistake Backbeat finds in a song's values or files."""


OWN_CHECKS: Final = {
    "uneven-star-power": "Star power differs from the hardest difficulty",
    "background-size": "Background of the wrong size",
    "bad-background": "Background image that cannot be read",
    "bad-line": "Line in the chart that cannot be read",
    "damaged-midi": "Damaged MIDI file",
    "duplicate-note": "The same note twice",
    "duplicate-section": "The same section twice",
    "five-lane-note": "5-lane drum note on a 4-lane kit",
    "orphan-modifier": "Modifier without a note",
    "overlapping-phrases": "Phrases that overlap",
    "overlapping-sustain": "Lane played while it is held",
    "unfinished-note": "MIDI note that never ends",
    "unknown-event": "Unusable event",
    "unknown-note": "Unknown note type",
    "unknown-phrase": "Unknown phrase type",
    "unknown-section": "Section or track that is not supported",
    "unmatched-solo": "Solo start or end without its partner",
    "bad-star-power": "Star power ignored because of multiplier_note",
}
"""Checks that are not Bridge's, by code, with names for people. They can be tuned."""


@dataclass(frozen=True, slots=True)
class MultiplierProblem:
    """An Expert track whose average star power multiplier is out of range."""

    code: str  # LOW_MULTIPLIER or HIGH_MULTIPLIER.
    instrument: str
    multiplier: float
    limit: float  # The end of the range it is past.
    severity: str = "Warning"

    @property
    def message(self) -> str:
        """What is wrong, for people."""
        side = "below" if self.code == LOW_MULTIPLIER else "above"
        return (
            f"Average star power multiplier on Expert is {self.multiplier:.3f}x, "
            f"{side} {self.limit:.1f}x"
        )


@dataclass(frozen=True, slots=True)
class Rules:
    """The person's choices for checks that are not Bridge's.

    Attributes:
        severities: For codes in ``OWN_CHECKS``: ``DEFAULT``, ``OFF`` or one of
            ``SEVERITIES``. Codes left out are ``DEFAULT``.
        multiplier_low: An Expert average multiplier below this is flagged.
        multiplier_high: One above this is flagged.
        multiplier_severity: ``OFF`` or one of ``SEVERITIES``.
        length_tolerance_ms: How far ``song_length`` may be from the audio's
            length, in milliseconds, before it is flagged.
        length_severity: ``OFF`` or one of ``SEVERITIES``.
        preview_seconds: How long before the end of the song
            ``preview_start_time`` may be, at the latest, in seconds.
        preview_severity: ``OFF`` or one of ``SEVERITIES``.
        required: Fields that must have a value in ``song.ini``, each with how
            to flag it when it is missing or blank: ``Error`` or ``Warning``.
        audio_allowed: Audio codecs that are not flagged, from ``AUDIO_FORMATS``.
        audio_severity: How others are flagged: ``OFF`` or one of ``SEVERITIES``.

    Example:
        >>> Rules(severities={"unknown-note": OFF}).severity("unknown-note", "Warning") is None
        True
    """

    severities: Mapping[str, str] = field(default_factory=dict)
    multiplier_low: float = 4.1
    multiplier_high: float = 5.6
    multiplier_severity: str = "Warning"
    length_tolerance_ms: int = 1000
    length_severity: str = "Error"
    preview_seconds: float = 30.0
    preview_severity: str = "Warning"
    required: Mapping[str, str] = field(default_factory=dict)
    audio_allowed: frozenset[str] = frozenset({"opus", "vorbis"})
    audio_severity: str = "Warning"

    def format_problems(self, formats: Iterable[tuple[str, str]]) -> list[FormatProblem]:
        """Audio files in a format that is not allowed.

        Args:
            formats: Each audio file's name and codec, as ``audio.audio_formats`` gives.

        >>> found = Rules().format_problems([("song.opus", "opus"), ("drums.mp3", "mp3")])
        >>> [(p.file, p.severity) for p in found]
        [('drums.mp3', 'Warning')]
        >>> found[0].message
        'drums.mp3 is MP3, which is not an allowed format (Opus, Ogg Vorbis). Songs ▸ Convert audio can convert it'
        """  # noqa: E501
        if self.audio_severity == OFF:
            return []
        allowed = tuple(c for c in AUDIO_FORMATS if c in self.audio_allowed)
        return [
            FormatProblem(name, codec, allowed, self.audio_severity)
            for name, codec in formats
            if codec not in self.audio_allowed
        ]

    def missing_fields(self, value: Callable[[str], str | None]) -> list[MissingField]:
        """Required fields without a value.

        Args:
            value: A song's value for a key, as it will be saved, or ``None``.

        >>> rules = Rules(required={"album": "Error", "year": "Warning", "name": "Warning"})
        >>> values = {"name": "Song", "year": " "}
        >>> [(p.key, p.severity) for p in rules.missing_fields(values.get)]
        [('album', 'Error'), ('year', 'Warning')]
        """
        return [
            MissingField(key, severity)
            for key, severity in self.required.items()
            if not (value(key) or "").strip()
        ]

    def song_problems(
        self,
        value: Callable[[str], str | None],
        audio_seconds: float | None,
        formats: Iterable[tuple[str, str]] = (),
    ) -> list[SongProblem]:
        """Every mistake Backbeat finds in a song's ``song.ini`` values and audio itself.

        Args:
            value: A song's value for a key, as it will be saved, or ``None``.
            audio_seconds: How long its longest audio file lasts, if known.
            formats: Each audio file's name and codec, once known.

        >>> values = {"song_length": "185000", "preview_start_time": "170000"}
        >>> [p.code for p in Rules(required={"name": "Error"}).song_problems(values.get, None)]
        ['late-preview', 'missing-field']
        """
        song_length = value("song_length")
        found: list[SongProblem] = []
        length = self.length_problem(song_length, audio_seconds)
        if length is not None:
            found.append(length)
        preview = self.preview_problem(value("preview_start_time"), song_length, audio_seconds)
        if preview is not None:
            found.append(preview)
        found += self.missing_fields(value)
        found += self.format_problems(formats)
        return found

    def preview_problem(
        self,
        preview_start: str | None,
        song_length: str | None,
        audio_seconds: float | None,
    ) -> PreviewProblem | None:
        """Whether ``preview_start_time`` is too near the end of the song.

        Args:
            preview_start: The value in ``song.ini``, in milliseconds. Nothing is
                flagged if it is missing, negative or not a number.
            song_length: ``song_length`` in milliseconds: the end of the song if
                how long the audio lasts is not known.
            audio_seconds: How long the longest audio file lasts, if known.

        A song too short for a whole preview is not flagged: no start would do.

        >>> Rules().preview_problem("160000", None, 185.0) is None  # 25 s left.
        False
        >>> Rules().preview_problem("150000", None, 185.0) is None  # 35 s left.
        True
        >>> Rules().preview_problem("170000", "185000", None).message
        'preview_start_time is 2:50.000 (170,000 ms), 15.0 s before the song ends at 3:05.000, so the preview ends early: it needs 30 s'
        >>> Rules(preview_severity=OFF).preview_problem("170000", None, 185.0) is None
        True
        >>> Rules().preview_problem("10000", None, 30.0) is None  # Only 30 s in all.
        True
        """  # noqa: E501
        if self.preview_severity == OFF or not preview_start:
            return None
        try:
            start = round(float(preview_start.strip()))
        except ValueError:
            return None
        end = audio_seconds
        if not end and song_length:
            try:
                end = float(song_length.strip()) / 1000
            except ValueError:
                end = None
        if start < 0 or not end or end <= self.preview_seconds:
            return None
        if end - start / 1000 >= self.preview_seconds:
            return None
        return PreviewProblem(start, end, self.preview_seconds, self.preview_severity)

    def length_problem(
        self, song_length: str | None, audio_seconds: float | None
    ) -> LengthProblem | None:
        """Whether ``song_length`` is too far from the audio's length.

        Args:
            song_length: The value in ``song.ini``, in milliseconds. Nothing is
                flagged if it is missing or not a number: Bridge's checks say so.
            audio_seconds: How long the longest audio file lasts, or ``None``
                if not known, or there is none.

        >>> Rules().length_problem("185250", 185.9) is None  # Within a second.
        True
        >>> Rules().length_problem("180000", 185.25).message
        'song_length is 3:00.000 (180,000 ms), but the audio lasts 3:05.250 (185,250 ms)'
        >>> Rules(length_severity=OFF).length_problem("1", 185.0) is None
        True
        """
        if self.length_severity == OFF or not audio_seconds or not song_length:
            return None
        try:
            stated = round(float(song_length.strip()))
        except ValueError:
            return None
        if abs(stated - audio_seconds * 1000) <= self.length_tolerance_ms:
            return None
        return LengthProblem(stated, audio_seconds, self.length_severity)

    def severity(self, code: str, found: str) -> str | None:
        """How serious a problem is, or ``None`` if it is turned off.

        Args:
            code: The problem's code.
            found: Its severity as chartography reports it: ``Error``,
                ``Warning`` or ``Info``.

        >>> rules = Rules(severities={"background-size": "Error", "no-audio": OFF})
        >>> rules.severity("background-size", "Info"), rules.severity("no-audio", "Error")
        ('Error', 'Error')
        """
        if code in BRIDGE_CODES or code not in OWN_CHECKS:
            return found  # Bridge's, or new to this version: as reported.
        chosen = self.severities.get(code, DEFAULT)
        if chosen == OFF:
            return None
        return found if chosen == DEFAULT else chosen

    def multiplier_problems(
        self, multipliers: Mapping[tuple[str, str], float | None]
    ) -> list[MultiplierProblem]:
        """Expert tracks whose average multiplier is out of range, unless that check is off.

        >>> found = Rules().multiplier_problems({("Guitar", "Expert"): 3.9, ("Bass", "Hard"): 2.0})
        >>> [p.message for p in found]
        ['Average star power multiplier on Expert is 3.900x, below 4.1x']
        >>> Rules(multiplier_severity=OFF).multiplier_problems({("Guitar", "Expert"): 3.9})
        []
        """
        if self.multiplier_severity == OFF:
            return []
        low, high = self.multiplier_low, self.multiplier_high
        found = []
        for (instrument, difficulty), value in multipliers.items():
            if difficulty != "Expert" or value is None or low <= value <= high:
                continue
            code, limit = (LOW_MULTIPLIER, low) if value < low else (HIGH_MULTIPLIER, high)
            found.append(
                MultiplierProblem(code, instrument, value, limit, self.multiplier_severity)
            )
        return found

    def count(
        self,
        found: Iterable[Found] | None,
        multipliers: Mapping[tuple[str, str], float | None],
        value: Callable[[str], str | None] = lambda _key: None,
        audio_seconds: float | None = None,
        ignored: Collection[IssueKey] = frozenset(),
        formats: Iterable[tuple[str, str]] = (),
    ) -> tuple[int, int] | None:
        """Errors and warnings in a song, with the person's choices applied.

        Args:
            found: Each problem from the check, as its severity, code, source
                and tick, or ``None`` if the song has not been checked yet.
            multipliers: The song's average star power multipliers known so far.
            value: The song's value for a ``song.ini`` key, as it will be saved.
            audio_seconds: How long its audio lasts, if known.
            ignored: Issues the person chose to ignore in this song, which do
                not count: see ``ignores``.
            formats: Each audio file's name and codec, once known.

        Returns:
            The counts, or ``None`` if the song is not checked and none of
            ``multiplier_problems`` or ``song_problems`` are flagged.

        >>> found = [("Warning", "unknown-note", "", 9), ("Info", "no-sections", "", None)]
        >>> Rules().count(found, {})
        (0, 1)
        >>> Rules().count(found, {}, ignored={("unknown-note", "", 9)})
        (0, 0)
        >>> Rules().count(None, {("Drums", "Expert"): 6.0})
        (0, 1)
        >>> Rules().count(None, {}) is None
        True
        >>> rules = Rules(required={"album": "Error"})
        >>> rules.count(None, {}, {}.get), rules.count(None, {}, {"album": "X"}.get)
        ((1, 0), None)
        """
        severities = [
            self.severity(code, severity)
            for severity, code, source, tick in found or ()
            if (code, source, tick) not in ignored
        ]
        severities += [
            p.severity
            for p in self.multiplier_problems(multipliers)
            if (p.code, p.instrument, None) not in ignored
        ]
        severities += [
            p.severity
            for p in self.song_problems(value, audio_seconds, formats)
            if (p.code, p.source, None) not in ignored
        ]
        if found is None and not severities:
            return None
        return severities.count("Error"), severities.count("Warning")
