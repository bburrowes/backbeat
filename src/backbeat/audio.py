"""Playing a song's audio: every stem mixed together, with pausing and seeking. No Qt here.

Files are decoded a block at a time as they play, so a song is never held in
memory whole. Decoding and mixing happen on the sound card's thread, under a lock
that seeking also takes.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Final, Protocol

import numpy as np
import soundfile

AUDIO_TYPES: Final = (".ogg", ".opus", ".mp3", ".wav", ".flac")
# Played by the game at other times, not as part of the song.
LEFT_OUT: Final = frozenset({"preview", "crowd"})


def song_audio(folder: Path) -> list[Path]:
    """The audio files that make up a song, in name order.

    Every stem the game plays during the song is included, such as ``song``,
    ``guitar`` and ``drums_1``. ``preview`` and ``crowd`` are left out.
    """
    try:
        files = [path for path in folder.iterdir() if path.is_file()]
    except OSError:
        return []
    return sorted(
        (
            path
            for path in files
            if path.suffix.lower() in AUDIO_TYPES and path.stem.lower() not in LEFT_OUT
        ),
        key=lambda path: path.name.lower(),
    )


def codec_of(info: Any) -> str:
    """An audio file's codec, from its contents rather than its name: ``opus``,
    ``vorbis``, ``mp3``, ``wav``, ``flac``..."""
    if info.format == "OGG":
        return str(info.subtype).lower()  # opus or vorbis
    return str(info.format).lower()


def audio_formats(folder: Path) -> tuple[tuple[str, str], ...]:
    """Each audio file in a folder, preview and crowd too, with its codec.

    Files that cannot be read are left out: other checks report them.
    """
    try:
        files = sorted(
            (p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_TYPES),
            key=lambda p: p.name.lower(),
        )
    except OSError:
        return ()
    found = []
    for path in files:
        try:
            found.append((path.name, codec_of(soundfile.info(str(path)))))
        except (RuntimeError, OSError):
            continue
    return tuple(found)


def length(paths: Sequence[Path]) -> float:
    """Seconds the longest file lasts, read from the files' headers only."""
    longest = 0.0
    for path in paths:
        try:
            longest = max(longest, soundfile.info(str(path)).duration)
        except (RuntimeError, OSError):  # Unreadable files are reported when played.
            continue
    return longest


class Stream(Protocol):
    """What the player needs from a sound card stream."""

    def start(self) -> None: ...  # noqa: D102
    def stop(self) -> None: ...  # noqa: D102
    def close(self) -> None: ...  # noqa: D102


Callback = Callable[[np.ndarray, int, Any, Any], None]
StreamFactory = Callable[[int, Callback], Stream]


def sound_card(device: int | str | None = None) -> StreamFactory:
    """Make streams on a sound card, or on the default one."""

    def make(rate: int, callback: Callback) -> Stream:
        import sounddevice  # Loaded only when audio is played.

        stream: Stream = sounddevice.OutputStream(
            samplerate=rate,
            channels=2,
            dtype="float32",
            callback=callback,
            device=default_device() if device is None else device,
            latency="high",  # Decoding happens in the callback, so leave room.
        )
        return stream

    return make


SYSTEM_DEFAULT: Final = "Microsoft Sound Mapper - Output"
"""On Windows, plays through whichever device Windows is set to use. PortAudio's
own default is simply the first device it finds."""


def default_device() -> int | None:
    """The device to play through when none is chosen."""
    import sounddevice

    for number, device in enumerate(sounddevice.query_devices()):
        if device["name"] == SYSTEM_DEFAULT and device["max_output_channels"] > 0:
            return number
    return None


def output_devices() -> list[tuple[int, str]]:
    """Sound cards that can play, with the number to choose each by."""
    import sounddevice

    default = sounddevice.default.device[1]
    preferred = sounddevice.query_devices(default)["hostapi"] if default >= 0 else 0
    # Each card appears once for each Windows audio system. Keep the default's.
    return [
        (number, str(device["name"]))
        for number, device in enumerate(sounddevice.query_devices())
        if device["max_output_channels"] > 0 and device["hostapi"] == preferred
    ]


class AudioPlayer:
    """Plays several files at once, as one song.

    Attributes:
        rate: Samples per second, taken from the first file. Files at other
            rates are left out, and named in ``skipped``.
        frames: Length in samples, of the longest file.
        skipped: Files that could not be played, with why.
    """

    def __init__(self, paths: Sequence[Path], stream: StreamFactory | None = None) -> None:
        self._lock = threading.Lock()
        self._files: list[soundfile.SoundFile] = []
        self.skipped: list[tuple[Path, str]] = []
        self.rate = 0
        for path in paths:
            try:
                opened = soundfile.SoundFile(str(path))
            except (RuntimeError, OSError) as error:  # soundfile reports bad files as these.
                self.skipped.append((path, str(error)))
                continue
            if not self.rate:
                self.rate = opened.samplerate
            if opened.samplerate != self.rate:
                self.skipped.append((path, f"its sample rate is {opened.samplerate} Hz"))
                opened.close()
                continue
            self._files.append(opened)
        self.frames = max((file.frames for file in self._files), default=0)
        self._position = 0
        self._playing = False
        self.volume = 1.0  # What every sample is multiplied by, from 0 to 1.
        self._stream: Stream | None = None
        self._make_stream = stream or sound_card()

    # --- Reading

    @property
    def playable(self) -> bool:
        """Whether there is anything to play."""
        return bool(self._files) and self.frames > 0

    @property
    def duration(self) -> float:
        """Length in seconds."""
        return self.frames / self.rate if self.rate else 0.0

    @property
    def position(self) -> float:
        """Where playing is, in seconds."""
        return self._position / self.rate if self.rate else 0.0

    @property
    def playing(self) -> bool:
        """Whether sound is coming out."""
        return self._playing

    # --- Controlling

    def play(self) -> None:
        """Start, or carry on from where it was paused. Starts over at the end."""
        if not self.playable or self._playing:
            return
        if self._position >= self.frames:
            self.seek(0)
        if self._stream is None:
            self._stream = self._make_stream(self.rate, self._fill)
        self._playing = True
        self._stream.start()

    def pause(self) -> None:
        """Stop where it is."""
        self._playing = False
        if self._stream is not None:
            self._stream.stop()

    def seek(self, seconds: float) -> None:
        """Move to a time in the song, playing or not."""
        frame = int(min(max(seconds, 0.0), self.duration) * self.rate)
        with self._lock:
            self._position = frame
            for file in self._files:
                file.seek(min(frame, file.frames))

    def close(self) -> None:
        """Stop and let go of the files and the sound card."""
        self._playing = False
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        with self._lock:
            for file in self._files:
                file.close()
            self._files = []

    # --- The sound card's thread

    def _fill(self, out: np.ndarray, frames: int, _time: Any, _status: Any) -> None:
        """Mix the next block of every file into the sound card's buffer."""
        out.fill(0)
        with self._lock:
            if not self._playing:
                return
            for file in self._files:
                block = file.read(frames, dtype="float32", always_2d=True)
                if not len(block):
                    continue
                if block.shape[1] == 1:  # Mono goes to both sides.
                    block = np.repeat(block, 2, axis=1)
                out[: len(block)] += block[:, :2]
            out *= self.volume
            np.clip(out, -1.0, 1.0, out=out)
            self._position = min(self._position + frames, self.frames)
            if self._position >= self.frames:
                self._playing = False  # The window notices, and shows it stopped.
