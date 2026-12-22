"""Playing audio, with a fake sound card so nothing is heard."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile
from PySide6.QtCore import QPoint, Qt

from backbeat.audio import AudioPlayer, song_audio
from backbeat.player import DEFAULT_VOLUME, MARKER_COLOUR, AudioPanel

RATE = 8000


class FakeStream:
    """Stands in for a sound card. ``pull`` asks the player for sound, as a card would."""

    def __init__(self, rate: int, callback: Any) -> None:
        self.rate, self.callback = rate, callback
        self.started = self.closed = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.started = False

    def close(self) -> None:
        self.closed = True

    def pull(self, frames: int) -> np.ndarray:
        out = np.full((frames, 2), 9.0, dtype="float32")  # Rubbish, to be overwritten.
        self.callback(out, frames, None, None)
        return out


class Card:
    """A fake sound card that remembers its streams."""

    def __init__(self) -> None:
        self.streams: list[FakeStream] = []

    def __call__(self, rate: int, callback: Any) -> FakeStream:
        stream = FakeStream(rate, callback)
        self.streams.append(stream)
        return stream


def tone(path: Path, value: float, seconds: float, channels: int = 2, rate: int = RATE) -> Path:
    frames = int(seconds * rate)
    soundfile.write(str(path), np.full((frames, channels), value, dtype="float32"), rate)
    return path


@pytest.fixture
def song(tmp_path: Path) -> Path:
    tone(tmp_path / "song.ogg", 0.25, 2.0)
    tone(tmp_path / "guitar.wav", 0.5, 1.0, channels=1)  # Mono, and shorter.
    tone(tmp_path / "preview.ogg", 0.1, 1.0)  # Not part of the song.
    tone(tmp_path / "crowd.ogg", 0.1, 1.0)
    (tmp_path / "notes.chart").write_text("")
    return tmp_path


def test_every_stem_but_preview_and_crowd_is_played(song: Path) -> None:
    assert [path.name for path in song_audio(song)] == ["guitar.wav", "song.ogg"]
    assert song_audio(song / "missing") == []


def test_stems_are_mixed_mono_goes_to_both_sides_and_the_end_is_silent(song: Path) -> None:
    card = Card()
    player = AudioPlayer(song_audio(song), card)
    assert player.playable and player.duration == pytest.approx(2.0)
    player.play()
    stream = card.streams[0]
    assert stream.started and stream.rate == RATE
    first = stream.pull(100)
    # Ogg is lossy, so allow a little difference from 0.25 + 0.5.
    assert np.allclose(first, 0.75, atol=0.02)
    assert player.position == pytest.approx(100 / RATE)
    player.seek(1.5)  # Past the end of the guitar.
    assert np.allclose(stream.pull(100), 0.25, atol=0.02)
    player.seek(10)  # Past the end of the song: kept to its length.
    assert player.position == pytest.approx(2.0)
    assert not stream.pull(100).any()


def test_playing_to_the_end_stops_and_play_starts_over(song: Path) -> None:
    card = Card()
    player = AudioPlayer(song_audio(song), card)
    player.play()
    player.seek(1.99)
    card.streams[0].pull(RATE)
    assert not player.playing and player.position == pytest.approx(2.0)
    player.play()
    assert player.playing and player.position == 0


def test_pausing_makes_silence_and_closing_lets_go(song: Path) -> None:
    card = Card()
    player = AudioPlayer(song_audio(song), card)
    player.play()
    player.pause()
    stream = card.streams[0]
    assert not stream.started and not stream.pull(50).any()
    player.close()
    assert stream.closed and not player.playable


def test_bad_files_and_other_rates_are_left_out(tmp_path: Path) -> None:
    (tmp_path / "drums.ogg").write_bytes(b"not audio")
    tone(tmp_path / "bass.wav", 0.5, 1.0, rate=RATE * 2)
    tone(tmp_path / "song.wav", 0.5, 1.0)
    player = AudioPlayer(song_audio(tmp_path), Card())
    assert player.rate == RATE * 2  # The first file that could be read.
    assert {path.name for path, _ in player.skipped} == {"drums.ogg", "song.wav"}
    player.close()
    assert not AudioPlayer([tmp_path / "drums.ogg"], Card()).playable


# --- The player in the side panel


def test_the_panel_plays_pauses_and_seeks(qtbot: Any, song: Path) -> None:
    card = Card()
    panel = AudioPanel(lambda: card)
    qtbot.addWidget(panel)
    panel.resize(400, 40)
    panel.show()
    panel.set_folder(song)
    assert panel.isVisible() and panel.player is None  # Nothing is opened yet.
    assert panel.time.text() == "0:00 / 0:02"  # The length, from the files' headers.
    qtbot.mouseClick(panel.button, Qt.MouseButton.LeftButton)
    assert panel.player is not None and panel.player.playing
    assert panel.seek_bar.maximum() == 2000 and panel.time.text() == "0:00 / 0:02"
    # Clicking the bar jumps to that place.
    bar = panel.seek_bar
    qtbot.mouseClick(bar, Qt.MouseButton.LeftButton, pos=QPoint(bar.width() - 5, bar.height() // 2))
    assert panel.player.position > 1.5
    qtbot.mouseClick(panel.button, Qt.MouseButton.LeftButton)
    assert not panel.player.playing
    # Another song stops this one, and a folder without audio hides the player.
    player = panel.player
    panel.set_folder(song / "missing")
    assert panel.player is None and not panel.isVisible()
    assert card.streams[0].closed and not player.playable


def test_volume_starts_at_half_and_scales_the_sound(qtbot: Any, song: Path) -> None:
    card = Card()
    panel = AudioPanel(lambda: card)
    qtbot.addWidget(panel)
    panel.set_folder(song)
    assert panel.volume_bar.value() == DEFAULT_VOLUME == 50
    changes: list[int] = []
    panel.volume_changed.connect(changes.append)
    panel.toggle()
    stream = card.streams[0]
    # Half way along the slider is a quarter of the level: loudness is heard that way.
    assert np.allclose(stream.pull(100), 0.75 * 0.25, atol=0.01)
    panel.set_volume(100)
    assert np.allclose(stream.pull(100), 0.75, atol=0.02)  # Changes while playing.
    panel.set_volume(0)
    assert not stream.pull(100).any() and changes == [100, 0]
    panel.set_volume(250)
    assert panel.volume_bar.value() == 100  # Kept within 0 to 100.


def test_playing_starts_at_the_preview(qtbot: Any, song: Path) -> None:
    card = Card()
    panel = AudioPanel(lambda: card)
    qtbot.addWidget(panel)
    panel.set_folder(song, start=1.5)
    # Shown before anything is opened.
    assert panel.seek_bar.value() == 1500 and panel.time.text() == "0:01 / 0:02"
    panel.toggle()
    assert panel.player is not None and panel.player.position == pytest.approx(1.5)
    panel.set_folder(song, start=99)  # Past the end: from the beginning.
    assert panel.seek_bar.value() == 0
    # Moving the bar before playing starts there instead.
    panel.seek_bar.setValue(500)
    panel.seek_bar.sliderMoved.emit(500)
    panel.toggle()
    assert panel.player is not None and panel.player.position == pytest.approx(0.5)


def test_the_preview_is_marked_and_moves_the_start_unless_playing(qtbot: Any, song: Path) -> None:
    card = Card()
    panel = AudioPanel(lambda: card)
    qtbot.addWidget(panel)
    panel.resize(400, 40)
    panel.show()
    panel.set_folder(song, start=0.5)
    bar = panel.seek_bar
    assert bar.marker == 500 and bar.value() == 500
    # The marker is drawn, in amber, where 0.5 seconds is.
    picture = bar.grab().toImage()
    x = bar.x_of(500)
    assert picture.pixelColor(x, bar.height() // 2).name() == MARKER_COLOUR.name()

    panel.set_preview(1.0)  # Not opened yet: playing will start at the new place.
    assert bar.marker == 1000 and bar.value() == 1000 and panel.time.text() == "0:01 / 0:02"
    panel.toggle()
    assert panel.player is not None and panel.player.position == pytest.approx(1.0)
    panel.set_preview(0.25)  # Playing: only the marker moves.
    assert bar.marker == 250 and panel.player.position == pytest.approx(1.0)
    panel.toggle()  # Paused: the place moves to the new start.
    panel.set_preview(1.5)
    assert panel.player.position == pytest.approx(1.5) and bar.value() == 1500
    panel.set_preview(0)  # No preview: no marker, and the beginning.
    assert bar.marker is None and panel.player.position == 0
    # The same preview again keeps a place chosen on the bar.
    panel.player.seek(0.75)
    panel.set_preview(0)
    assert panel.player.position == pytest.approx(0.75)


def test_the_panel_says_when_audio_cannot_be_played(qtbot: Any, tmp_path: Path) -> None:
    (tmp_path / "song.ogg").write_bytes(b"not audio")
    panel = AudioPanel(lambda: Card())
    qtbot.addWidget(panel)
    panel.set_folder(tmp_path)
    panel.toggle()
    assert panel.player is None and panel.time.text() == "Cannot play"
    assert "song.ogg" in panel.time.toolTip()
