"""Converting a song's audio files to another format, losing as little as possible. No Qt here.

Each file is decoded once, resampled once if the format needs another sample
rate, and encoded once, a block at a time, so even an album-long file is never
held in memory whole. Files already in the chosen codec are left alone, and so
are other lossy files unless asked, because each lossy encoding loses more.

libsndfile, which ``soundfile`` wraps, does the decoding and encoding:

- Opus: complexity 10, its best, always. The bitrate is libsndfile's
  compression level, ``((1 - level) * 250000 + 6000) * channels`` bits per
  second, so the level is worked out from the bitrate asked for. Opus only
  takes certain sample rates, so audio is resampled to 48,000 Hz.
- Vorbis: quality 0 to 10 is compression level ``1 - quality / 10``. The sample
  rate is kept, so nothing is resampled.

The resampler is a windowed sinc, centred, so the audio is not moved in time
by even a sample: charts stay in sync.
"""

from __future__ import annotations

import contextlib
import hashlib
import math
import os
import shutil
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

import numpy as np
import soundfile
from chartography.edit.files import backup_path

from backbeat.audio import AUDIO_TYPES
from backbeat.backups import Entry, long_path

Codec = Literal["opus", "vorbis"]

NAMES: Final = {
    "opus": "Opus",
    "vorbis": "Ogg Vorbis",
    "mp3": "MP3",
    "wav": "WAV",
    "flac": "FLAC",
}
LOSSLESS: Final = frozenset({"wav", "flac"})
EXTENSIONS: Final[dict[str, str]] = {"opus": ".opus", "vorbis": ".ogg"}
OPUS_RATE: Final = 48000
BLOCK: Final = 65536  # Frames decoded, resampled and encoded at a time.

# The resampler: passes everything up to 97% of the lower Nyquist frequency
# (21.4 kHz from 44.1 kHz), and keeps what it removes 120 dB down.
_CUTOFF: Final = 0.97
_ZEROS: Final = 128  # Zero crossings of the sinc on each side.
_BETA: Final = 12.0  # Kaiser window.


@dataclass(frozen=True, slots=True)
class Target:
    """The format to convert to.

    Attributes:
        codec: ``opus`` or ``vorbis``.
        bitrate: For Opus, bits per second for the whole file, all channels.
        quality: For Vorbis, 0 to 10.
        convert_lossy: Convert files that are already lossy, such as MP3, too.
            Each lossy encoding loses more, so they are left alone unless asked.

    Example:
        >>> Target("opus").describe(), Target("vorbis", quality=8).describe()
        ('Opus, 80 kbps, 48,000 Hz', 'Ogg Vorbis, quality 8')
    """

    codec: Codec = "opus"
    bitrate: int = 80000
    quality: int = 10
    convert_lossy: bool = False

    @property
    def extension(self) -> str:
        """The file extension: ``.opus`` or ``.ogg``."""
        return EXTENSIONS[self.codec]

    def describe(self) -> str:
        """The format, for people."""
        if self.codec == "opus":
            return f"Opus, {self.bitrate // 1000} kbps, {OPUS_RATE:,} Hz"
        return f"Ogg Vorbis, quality {self.quality}"

    def rate(self, source: int) -> int:
        """The sample rate to write, for a file at this rate."""
        return OPUS_RATE if self.codec == "opus" else source

    def level(self, channels: int) -> float:
        """libsndfile's compression level for this format.

        >>> round(Target("opus").level(2), 3), Target("vorbis", quality=10).level(2)
        (0.864, 0.0)
        """
        if self.codec == "opus":
            per_channel = self.bitrate / max(channels, 1)
            return min(max(1.0 - (per_channel - 6000) / 250000, 0.0), 1.0)
        return min(max(1.0 - self.quality / 10, 0.0), 1.0)


def codec_of(info: soundfile._SoundFileInfo) -> str:
    """The codec of an audio file, from its contents rather than its name."""
    if info.format == "OGG":
        return str(info.subtype).lower()  # opus or vorbis
    return str(info.format).lower()  # wav, flac, mp3...


@dataclass(frozen=True, slots=True)
class Step:
    """What converting does to one audio file.

    Attributes:
        source: The file.
        output: What it becomes: the same path if only its contents change.
        codec: Its codec now.
        skip: Why it is left alone, if it is.
        lossy: Whether it is lossy already, so converting it loses more.
        resample: The sample rates, from and to, if it is resampled.
        size: Its size and change time when planned, to know it is unchanged.
    """

    source: Path
    output: Path | None
    codec: str
    skip: str | None = None
    lossy: bool = False
    resample: tuple[int, int] | None = None
    size: tuple[int, int] = (0, 0)

    def describe(self) -> str:
        """One line, for the review."""
        name = NAMES.get(self.codec, self.codec.upper())
        if self.skip is not None or self.output is None:
            return f"{self.source.name} ({name}): {self.skip}"
        notes = []
        if self.resample is not None:
            notes.append(f"resampled from {self.resample[0]:,} Hz")
        if self.lossy:
            notes.append(f"already lossy ({name}), so some more quality is lost")
        tail = f" ({'; '.join(notes)})" if notes else ""
        return f"{self.source.name} ({name}) → {self.output.name}{tail}"


def plan(folder: Path, target: Target) -> list[Step]:
    """What converting a song folder's audio would do, without changing anything.

    Every audio file in the folder is included, ``preview`` and ``crowd`` too.
    """
    try:
        files = sorted(
            (p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_TYPES),
            key=lambda p: p.name.lower(),
        )
    except OSError:
        return []
    taken = {p.name.lower() for p in folder.iterdir()}
    made: set[str] = set()
    steps = []
    for source in files:
        try:
            info = soundfile.info(str(long_path(source)))
            status = source.stat()
        except (RuntimeError, OSError) as error:
            steps.append(
                Step(source, None, source.suffix.lstrip(".").lower(), f"unreadable: {error}")
            )
            continue
        codec = codec_of(info)
        size = (status.st_size, status.st_mtime_ns)
        name = NAMES.get(codec, codec.upper())
        output = source.with_suffix(target.extension)
        if output.name.lower() == source.name.lower():
            output = source  # Only the contents change: the name is kept as it is.
        if codec == target.codec:
            why = f"already {name}, so left as it is"
            steps.append(Step(source, None, codec, why, size=size))
            continue
        lossy = codec not in LOSSLESS
        if lossy and not target.convert_lossy:
            why = f"already lossy ({name}), so left alone: converting it again would lose quality"
            steps.append(Step(source, None, codec, why, lossy=True, size=size))
            continue
        key = output.name.lower()
        if output != source and (key in taken or key in made):
            why = f"{output.name} already exists, or would be made from another file"
            steps.append(Step(source, None, codec, why, lossy, size=size))
            continue
        made.add(key)
        rate = target.rate(info.samplerate)
        resample = (info.samplerate, rate) if rate != info.samplerate else None
        steps.append(Step(source, output, codec, None, lossy, resample, size))
    return steps


# --- Resampling


class _Reader:
    """Frames of a file by number, read in order, with zeros past either end."""

    def __init__(self, file: soundfile.SoundFile) -> None:
        self.file = file
        self.start = 0  # Number of the first frame in ``held``.
        self.held = np.zeros((0, file.channels), np.float32)
        self.ended = False

    @property
    def read(self) -> int:
        """How many frames have been read so far."""
        return self.start + len(self.held)

    def frames(self, low: int, high: int) -> np.ndarray:
        """Frames ``low`` to ``high``, zeros where there are none. Drops those before ``low``."""
        while not self.ended and self.read < high:
            block = self.file.read(BLOCK, dtype="float32", always_2d=True)
            if not len(block):
                self.ended = True
                break
            self.held = np.concatenate([self.held, block])
        out = np.zeros((high - low, self.file.channels), np.float32)
        a, b = max(low, self.start), min(high, self.read)
        if a < b:
            out[a - low : b - low] = self.held[a - self.start : b - self.start]
        keep = max(low - self.start, 0)
        if keep:
            self.held = self.held[keep:]
            self.start += keep
        return out


def _phases(up: int, down: int) -> tuple[np.ndarray, int]:
    """Each phase's filter, and the filter's half-width in input frames."""
    cutoff = min(1.0, up / down) * _CUTOFF  # As a share of the input's Nyquist frequency.
    half = math.ceil(_ZEROS / cutoff)
    k = np.arange(2 * half)
    filters = np.empty((up, 2 * half), np.float64)
    for phase in range(up):
        # Distance from each input frame to the output frame, in input frames.
        u = (half - 1 - k) + phase / up
        window = np.i0(_BETA * np.sqrt(np.clip(1 - (u / half) ** 2, 0.0, None))) / np.i0(_BETA)
        h = cutoff * np.sinc(cutoff * u) * window
        filters[phase] = h / h.sum()  # No change in level.
    return filters.astype(np.float32), half


def resampled(file: soundfile.SoundFile, rate: int) -> Iterator[np.ndarray]:
    """A file's audio at another sample rate, a block at a time.

    Output frame ``n`` is the input at ``n / rate`` seconds exactly, so nothing
    moves in time. The output lasts as long as the input, rounded up to a frame.
    """
    g = math.gcd(file.samplerate, rate)
    up, down = rate // g, file.samplerate // g
    filters, half = _phases(up, down)
    taps = 2 * half
    reader = _Reader(file)
    # A whole number of phase cycles per block, so each block starts at phase 0.
    cycles = max(1, BLOCK // up)
    size = cycles * up
    # For output j of a block: its phase, and its first input frame from the block's.
    j = np.arange(size)
    phase_of, base_of = (j * down) % up, (j * down) // up
    # The outputs of each phase, which are evenly spaced.
    by_phase = [(int(p), np.flatnonzero(phase_of == p)) for p in range(up)]
    start = 0  # Output frame the block starts at.
    while True:
        first = start * down // up  # Input frame of the block's first output.
        span = int(base_of[-1]) + taps
        chunk = reader.frames(first - half + 1, first - half + 1 + span)
        total = None if not reader.ended else -(-reader.read * up // down)
        count = size if total is None else min(size, total - start)
        if count <= 0:
            return
        out = np.empty((count, file.channels), np.float32)
        for channel in range(file.channels):
            windows = np.lib.stride_tricks.sliding_window_view(chunk[:, channel], taps)
            for phase, outputs in by_phase:
                outputs = outputs[outputs < count]
                if len(outputs):
                    out[outputs, channel] = windows[base_of[outputs]] @ filters[phase]
        yield out
        start += count
        if count < size:
            return


# --- Converting


@dataclass(frozen=True, slots=True)
class Converted:
    """What converting a song's audio did.

    Attributes:
        steps: Each audio file, converted or left alone, as planned.
        entries: Each file written, created or removed, to record for reverting.
        errors: Files that failed, with why. The others are still converted.
    """

    steps: tuple[Step, ...]
    entries: tuple[Entry, ...] = ()
    errors: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ConvertJob:
    """Plans converting a song folder's audio, and converts it if ``backup`` is set.

    Run in worker processes. Each original is copied to the backup folder,
    where ``FileEdit.save`` would put it, before it is replaced or removed.
    """

    target: Target
    backup: str | None = None

    def __call__(self, folder: Path) -> Converted:
        steps = tuple(plan(folder, self.target))
        if self.backup is None:
            return Converted(steps)
        entries: list[Entry] = []
        errors = []
        for step in steps:
            if step.output is None:
                continue
            try:
                convert(step, self.target, Path(self.backup), entries)
            except Exception as error:  # The other files are still converted.
                errors.append(f"{step.source.name}: {error}")
        return Converted(steps, tuple(entries), tuple(errors))


def _blocks(file: soundfile.SoundFile) -> Iterator[np.ndarray]:
    while len(block := file.read(BLOCK, dtype="float32", always_2d=True)):
        yield block


def encode(source: Path, output: Path, target: Target) -> None:
    """Write ``source`` to ``output`` in the target format, a block at a time."""
    with soundfile.SoundFile(str(long_path(source))) as file:
        rate = target.rate(file.samplerate)
        blocks = _blocks(file) if rate == file.samplerate else resampled(file, rate)
        with soundfile.SoundFile(
            str(long_path(output)),
            "w",
            rate,
            file.channels,
            format="OGG",
            subtype=target.codec.upper(),
            compression_level=target.level(file.channels),
        ) as out:
            for block in blocks:
                # libsndfile's Vorbis encoder overflows its stack on long writes.
                for at in range(0, len(block), 8192):
                    out.write(block[at : at + 8192])


def convert(step: Step, target: Target, backup: Path, entries: list[Entry]) -> None:
    """Convert one file, keeping its original in ``backup``.

    The new file is written under a temporary name first, so nothing is changed
    until it is complete. Then the original is copied to the backup and the new
    file takes its place, or the original is removed if the name changes. Each
    change is added to ``entries`` as it is made, to record for reverting, even
    if a later one fails.

    Raises:
        RuntimeError: If the file changed since it was planned, or the name it
            would get was taken since.
    """
    source, output = step.source, step.output
    assert output is not None
    status = long_path(source).stat()
    if (status.st_size, status.st_mtime_ns) != step.size:
        raise RuntimeError("it changed since the conversion was planned")
    handle, temporary = tempfile.mkstemp(
        prefix=".backbeat-", suffix=target.extension, dir=long_path(source.parent)
    )
    os.close(handle)
    written = Path(temporary)
    try:
        encode(source, written, target)
        after = _digest(written)
        copy = long_path(backup_path(backup, source))
        if not copy.exists():
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(long_path(source), copy)
        if output == source:
            os.replace(written, long_path(source))
            entries.append(Entry(source, "changed", after))
            return
        if long_path(output).exists():
            raise RuntimeError(f"{output.name} was made since the conversion was planned")
        os.replace(written, long_path(output))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(written)
        raise
    entries.append(Entry(output, "created", after))
    os.remove(long_path(source))  # Its copy is in the backup.
    entries.append(Entry(source, "removed", None))


def _digest(path: Path) -> str:
    """The fingerprint ``backups`` keeps, read a block at a time."""
    md5 = hashlib.md5()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            md5.update(block)
    return md5.hexdigest()
