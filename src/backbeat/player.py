"""A small audio player for the side panel: play and pause, a seek bar, and the time."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Final

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen, QPolygon
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSlider,
    QStyle,
    QStyleOptionSlider,
    QToolButton,
    QWidget,
)

from backbeat.audio import AudioPlayer, StreamFactory, length, song_audio

DEFAULT_VOLUME = 50  # Percent of the slider, until the person moves it.


def _clock(seconds: float) -> str:
    whole = int(max(seconds, 0))
    return f"{whole // 60}:{whole % 60:02}"


MARKER_COLOUR: Final = QColor(255, 176, 32)  # The same amber as unsaved edits.


class SeekBar(QSlider):
    """A slider that jumps to where it is clicked, as seek bars do.

    It can show a marker at one value, such as where the song's preview starts.
    """

    def __init__(self, orientation: Qt.Orientation) -> None:
        super().__init__(orientation)
        self.marker: int | None = None

    def set_marker(self, value: int | None) -> None:
        """Mark a value on the bar, or nothing."""
        if value != self.marker:
            self.marker = value
            self.update()

    def _geometry(self) -> tuple[QRect, QRect]:
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        complex_control, style = QStyle.ComplexControl.CC_Slider, self.style()
        groove = style.subControlRect(
            complex_control, option, QStyle.SubControl.SC_SliderGroove, self
        )
        handle = style.subControlRect(
            complex_control, option, QStyle.SubControl.SC_SliderHandle, self
        )
        return groove, handle

    def x_of(self, value: int) -> int:
        """Where on the bar a value is, in pixels from its left."""
        groove, handle = self._geometry()
        span = groove.width() - handle.width()
        offset = QStyle.sliderPositionFromValue(self.minimum(), self.maximum(), value, span)
        return groove.x() + handle.width() // 2 + offset

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            groove, handle = self._geometry()
            x = int(event.position().x()) - groove.x() - handle.width() // 2
            span = groove.width() - handle.width()
            value = QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), x, span)
            self.setValue(value)
            self.sliderMoved.emit(value)
        super().mousePressEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if self.marker is None or self.maximum() <= self.minimum():
            return
        if not self.minimum() <= self.marker <= self.maximum():
            return
        x = self.x_of(self.marker)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(MARKER_COLOUR, 2))
        painter.drawLine(x, 2, x, self.height() - 2)
        # A small triangle on top, so it reads as a marker and not part of the groove.
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(MARKER_COLOUR)
        painter.drawPolygon(QPolygon([QPoint(x - 4, 0), QPoint(x + 4, 0), QPoint(x, 5)]))
        painter.end()


class AudioPanel(QWidget):
    """Plays a song's audio, with every stem mixed together.

    Nothing is opened until play is pressed, and playing stops when another song
    is shown.
    """

    volume_changed = Signal(int)  # The slider's new position, from 0 to 100.

    def __init__(self, stream: Callable[[], StreamFactory | None] | None = None) -> None:
        super().__init__()
        self._stream = stream or (lambda: None)
        self._paths: list[Path] = []
        self._length = 0.0  # Seconds, from the files' headers.
        self._start = 0.0  # Where playing starts when the files are opened.
        self._preview: float | None = None  # The preview start last shown.
        self.player: AudioPlayer | None = None
        self._dragging = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.button = QToolButton()
        self.button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # Keeps the panel from scrolling.
        self.button.clicked.connect(self.toggle)
        self.seek_bar = SeekBar(Qt.Orientation.Horizontal)
        self.seek_bar.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.seek_bar.setRange(0, 0)
        self.seek_bar.sliderPressed.connect(self._start_drag)
        self.seek_bar.sliderReleased.connect(self._end_drag)
        self.seek_bar.sliderMoved.connect(self._moved)
        self.time = QLabel("0:00 / 0:00")
        self.time.setMinimumWidth(80)
        self.time.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        # Volume: an icon, and a short slider from 0 to 100.
        self.speaker = QLabel()
        self.speaker.setPixmap(
            self.style().standardIcon(QStyle.StandardPixmap.SP_MediaVolume).pixmap(16, 16)
        )
        self.volume_bar = SeekBar(Qt.Orientation.Horizontal)
        self.volume_bar.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.volume_bar.setRange(0, 100)
        self.volume_bar.setValue(DEFAULT_VOLUME)
        self.volume_bar.setFixedWidth(80)
        self.volume_bar.setToolTip("Volume")
        self.volume_bar.valueChanged.connect(self._volume_changed)
        layout.addWidget(self.button)
        layout.addWidget(self.seek_bar, 1)
        layout.addWidget(self.time)
        layout.addSpacing(6)
        layout.addWidget(self.speaker)
        layout.addWidget(self.volume_bar)

        self._timer = QTimer(self, interval=100)
        self._timer.timeout.connect(self._tick)
        self._show_button()

    # --- Volume

    @property
    def gain(self) -> float:
        """What samples are multiplied by. The slider's position is squared, so it
        changes loudness evenly to the ear."""
        return (self.volume_bar.value() / 100) ** 2

    def set_volume(self, percent: int) -> None:
        """Move the volume slider, from 0 to 100."""
        self.volume_bar.setValue(max(0, min(100, percent)))

    def _volume_changed(self, percent: int) -> None:
        if self.player is not None:
            self.player.volume = self.gain
        icon = (
            QStyle.StandardPixmap.SP_MediaVolumeMuted
            if percent == 0
            else (QStyle.StandardPixmap.SP_MediaVolume)
        )
        self.speaker.setPixmap(self.style().standardIcon(icon).pixmap(16, 16))
        self.volume_bar.setToolTip(f"Volume {percent}%")
        self.volume_changed.emit(percent)

    # --- What to play

    @property
    def has_audio(self) -> bool:
        """Whether the song shown has audio to play."""
        return bool(self._paths)

    @property
    def playhead(self) -> float:
        """Seconds into the audio where the bar is: where it is playing, or paused,
        or where it will start, if nothing has been played yet."""
        if self.player is not None:
            return self.player.position
        return self._start

    def set_folder(self, folder: Path | None, start: float = 0.0) -> None:
        """Get ready to play a song folder's audio, stopping any other.

        Args:
            folder: Song folder, or ``None`` for no song.
            start: Seconds to start playing from, such as the song's preview
                start. Ignored if it is past the end.
        """
        self.stop()
        self._paths = song_audio(folder) if folder is not None else []
        self.setVisible(bool(self._paths))
        names = ", ".join(path.name for path in self._paths)
        self.setToolTip(f"Plays {names} together" if len(self._paths) > 1 else names)
        self._length = length(self._paths)
        # The bar shows the whole song, and where playing will start, before anything opens.
        self.seek_bar.setRange(0, int(self._length * 1000))
        self.time.setToolTip("")
        self._preview = None
        self.set_preview(start)
        self._show_button()

    def set_preview(self, seconds: float) -> None:
        """Mark where the song's preview starts, and start playing there.

        The marker always moves. Where playing starts only moves when the song
        is not playing, so a change does not jump in the middle of listening.
        Showing the same preview again changes nothing, so a place chosen on
        the bar is kept.

        Args:
            seconds: The preview start. Nothing is marked, and playing starts at
                the beginning, if it is 0 or not inside the song.
        """
        if seconds == self._preview:
            return
        self._preview = seconds
        inside = 0 < seconds < self._length
        self.seek_bar.set_marker(int(seconds * 1000) if inside else None)
        self.seek_bar.setToolTip(f"Preview starts at {_clock(seconds)}" if inside else "")
        if self.player is not None and self.player.playing:
            return
        self._start = seconds if inside else 0.0
        if self.player is not None:  # Paused: move to the new start.
            self.player.seek(self._start)
            self._tick()
        else:
            self.seek_bar.setValue(int(self._start * 1000))
            self.time.setText(f"{_clock(self._start)} / {_clock(self._length)}")

    def stop(self) -> None:
        """Stop playing and let go of the files and the sound card."""
        self._timer.stop()
        if self.player is not None:
            self.player.close()
            self.player = None
        self._show_button()

    # --- Controls

    def toggle(self) -> None:
        """Play or pause."""
        if self.player is None and not self._open():
            return
        assert self.player is not None
        if self.player.playing:
            self.player.pause()
            self._timer.stop()
        else:
            try:
                self.player.play()
            except Exception as error:  # No sound card, or one that refuses the format.
                self._fail(f"The audio could not be played: {error}")
                return
            self._timer.start()
        self._show_button()
        self._tick()

    def _open(self) -> bool:
        if not self._paths:
            return False
        player = AudioPlayer(self._paths, self._stream())
        if not player.playable:
            reasons = "; ".join(f"{path.name}: {why}" for path, why in player.skipped)
            player.close()
            self._fail(f"The audio could not be read. {reasons}")
            return False
        self.player = player
        player.volume = self.gain
        player.seek(self._start)
        self.seek_bar.setRange(0, int(player.duration * 1000))
        if player.skipped:
            left_out = ", ".join(path.name for path, _ in player.skipped)
            self.setToolTip(f"{self.toolTip()}\nLeft out, as they could not be played: {left_out}")
        return True

    def _fail(self, message: str) -> None:
        self.stop()
        self.time.setText("Cannot play")
        self.time.setToolTip(message)

    def _start_drag(self) -> None:
        self._dragging = True

    def _end_drag(self) -> None:
        self._dragging = False
        self._seek(self.seek_bar.value())

    def _moved(self, value: int) -> None:
        duration = self.player.duration if self.player is not None else self._length
        self.time.setText(f"{_clock(value / 1000)} / {_clock(duration)}")
        if not self._dragging:  # A click on the bar, not a drag.
            self._seek(value)

    def _seek(self, value: int) -> None:
        if self.player is None:
            self._start = value / 1000  # Not playing yet: start from here.
            return
        self.player.seek(value / 1000)
        self._tick()

    def _tick(self) -> None:
        player = self.player
        if player is None:
            return
        if not player.playing and self._timer.isActive():  # It reached the end.
            player.pause()
            self._timer.stop()
            self._show_button()
        if not self._dragging:
            self.seek_bar.setValue(int(player.position * 1000))
        self.time.setText(f"{_clock(player.position)} / {_clock(player.duration)}")

    def _show_button(self) -> None:
        playing = self.player is not None and self.player.playing
        icon = (
            QStyle.StandardPixmap.SP_MediaPause if playing else QStyle.StandardPixmap.SP_MediaPlay
        )
        self.button.setIcon(self.style().standardIcon(icon))
        self.button.setToolTip("Pause" if playing else "Play the song's audio")
