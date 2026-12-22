"""The statistics window: everything chartography knows about one song."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Mapping, Sequence
from typing import Final

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPainterPath, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QToolTip,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from backbeat.jobs import DetailGroup, SongDetails, TrackDetails, clock

SONG: Final = "Whole song"
LINE_COLOUR: Final = QColor(90, 170, 255)
PEAK_COLOUR: Final = QColor(255, 176, 32)


class DensityGraph(QWidget):
    """Notes per second through one track, with its sections and densest second.

    Pointing at it shows the time, the density and the section there.
    """

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumHeight(170)
        self.setMouseTracking(True)
        self.points: Sequence[tuple[float, float]] = ()
        self.sections: Sequence[tuple[float, str]] = ()
        self.peak: tuple[float, float] | None = None
        self.seconds = 0.0

    def show_track(
        self, track: TrackDetails, sections: Sequence[tuple[float, str]], seconds: float
    ) -> None:
        """Draw this track."""
        self.points, self.sections, self.peak = track.density, sections, track.peak
        self.seconds = max(seconds, max((t for t, _ in track.density), default=0.0), 1.0)
        self.update()

    @property
    def highest(self) -> float:
        """The top of the scale: the highest density, rounded up."""
        top = max([value for _, value in self.points] + [self.peak[1] if self.peak else 0.0])
        return max(float(int(top) + 1), 1.0)

    def _plot(self) -> QRectF:
        return QRectF(self.rect()).adjusted(34, 8, -8, -20)

    def _x(self, plot: QRectF, seconds: float) -> float:
        return plot.left() + plot.width() * seconds / self.seconds

    def paintEvent(self, _event: QPaintEvent) -> None:  # noqa: N802 - Qt's name.
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = self.palette()
        text = palette.text().color()
        faint = QColor(text)
        faint.setAlpha(60)
        plot = self._plot()
        painter.fillRect(plot, palette.base())
        top = self.highest

        def y(value: float) -> float:
            return plot.bottom() - plot.height() * value / top

        small = QFont(self.font())
        small.setPointSizeF(small.pointSizeF() * 0.85)
        painter.setFont(small)
        # Scale: a line at every few notes per second.
        step = max(1, int(top // 4))
        painter.setPen(QPen(faint, 1))
        for value in range(0, int(top) + 1, step):
            painter.drawLine(QPointF(plot.left(), y(value)), QPointF(plot.right(), y(value)))
            painter.setPen(text)
            painter.drawText(
                QRectF(0, y(value) - 8, plot.left() - 4, 16),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                str(value),
            )
            painter.setPen(QPen(faint, 1))
        # Sections, as dashed lines.
        painter.setPen(QPen(faint, 1, Qt.PenStyle.DashLine))
        for seconds, _ in self.sections:
            x = self._x(plot, seconds)
            painter.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))
        # Time along the bottom, each minute.
        painter.setPen(text)
        for minute in range(int(self.seconds // 60) + 1):
            x = self._x(plot, minute * 60)
            painter.drawText(
                QRectF(x - 20, plot.bottom() + 2, 40, 16),
                Qt.AlignmentFlag.AlignCenter,
                f"{minute}:00",
            )
        # The density itself, filled underneath.
        if self.points:
            line = QPainterPath(QPointF(self._x(plot, self.points[0][0]), y(self.points[0][1])))
            for at, nps in self.points[1:]:
                line.lineTo(self._x(plot, at), y(nps))
            area = QPainterPath(line)
            area.lineTo(self._x(plot, self.points[-1][0]), plot.bottom())
            area.lineTo(self._x(plot, self.points[0][0]), plot.bottom())
            area.closeSubpath()
            fill = QColor(LINE_COLOUR)
            fill.setAlpha(60)
            painter.fillPath(area, fill)
            painter.setPen(QPen(LINE_COLOUR, 1.5))
            painter.drawPath(line)
        if self.peak is not None:
            centre = QPointF(self._x(plot, self.peak[0]), y(self.peak[1]))
            painter.setPen(QPen(PEAK_COLOUR, 2))
            painter.setBrush(PEAK_COLOUR)
            painter.drawEllipse(centre, 3.5, 3.5)
        painter.end()

    def describe(self, x: float) -> str:
        """What is at a place across the graph: time, density and section."""
        plot = self._plot()
        seconds = (x - plot.left()) / max(plot.width(), 1) * self.seconds
        if not self.points or seconds < 0:
            return ""
        times = [t for t, _ in self.points]
        index = min(max(bisect_right(times, seconds) - 1, 0), len(self.points) - 1)
        names = [name for start, name in self.sections if start <= seconds]
        where = f" · {names[-1]}" if names else ""
        return f"{clock(seconds)} · {self.points[index][1]:g} notes/s{where}"

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt's name.
        QToolTip.showText(
            event.globalPosition().toPoint(), self.describe(event.position().x()), self
        )


class StatsDialog(QDialog):
    """Every statistic of a song, and of each of its tracks.

    Args:
        parent: The main window.
        title: The song's name, for the window title.
        details: From ``jobs.song_details``, or why it could not be read.
        multipliers: Average star power multipliers known so far, by
            instrument and difficulty.
    """

    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        details: SongDetails | str,
        multipliers: Mapping[tuple[str, str], float | None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Statistics: {title}")
        self.resize(760, 820)
        self.details = details
        self.multipliers = dict(multipliers or {})
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("Show:"))
        self.choice = QComboBox()
        row.addWidget(self.choice, 1)
        layout.addLayout(row)
        self.graph = DensityGraph()
        self.graph_label = QLabel(
            "Notes per second (a chord counts once). Dashed lines are sections."
        )
        self.graph_label.setStyleSheet("color: gray")
        layout.addWidget(self.graph_label)
        layout.addWidget(self.graph)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Statistic", "Value"])
        self.tree.setRootIsDecorated(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        layout.addWidget(self.tree, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.copy_button = buttons.addButton("Copy", QDialogButtonBox.ButtonRole.ActionRole)
        self.copy_button.setToolTip("Copy what is shown, as text")
        self.copy_button.clicked.connect(lambda: QApplication.clipboard().setText(self.text()))
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)

        if isinstance(details, str):  # Why the song could not be read.
            self.choice.setEnabled(False)
            self.copy_button.setEnabled(False)
            self.graph.hide()
            self.graph_label.hide()
            self.tree.addTopLevelItem(QTreeWidgetItem(["Could not read the song", details]))
            return
        self.choice.addItem(SONG)
        for track in details.tracks:
            self.choice.addItem(f"{track.instrument} — {track.difficulty}")
        self.choice.currentIndexChanged.connect(self._show)
        self._show(0)

    def groups(self) -> tuple[DetailGroup, ...]:
        """What is shown now."""
        details = self.details
        if isinstance(details, str):
            return ()
        index = self.choice.currentIndex()
        if index <= 0:
            return details.groups
        track = details.tracks[index - 1]
        multiplier = self.multipliers.get((track.instrument, track.difficulty), ...)
        if multiplier is ...:
            return track.groups
        shown = "None" if multiplier is None else f"{multiplier:.3f}x"
        return tuple(
            DetailGroup(g.title, (*g.rows, ("Average SP multiplier", shown)))
            if g.title == "Scoring"
            else g
            for g in track.groups
        )

    def _show(self, index: int) -> None:
        details = self.details
        assert not isinstance(details, str)
        track = details.tracks[index - 1] if index > 0 else None
        self.graph.setVisible(track is not None)
        self.graph_label.setVisible(track is not None)
        if track is not None:
            self.graph.show_track(track, details.sections, details.seconds)
        self.tree.clear()
        bold = QFont(self.tree.font())
        bold.setBold(True)
        for group in self.groups():
            top = QTreeWidgetItem([group.title, ""])
            top.setFont(0, bold)
            for name, value in group.rows:
                child = QTreeWidgetItem([name.strip(), value])
                if name.startswith(" "):  # A breakdown of the row above.
                    child.setForeground(0, self.palette().placeholderText())
                    child.setText(0, "    " + name.strip())
                top.addChild(child)
            self.tree.addTopLevelItem(top)
            top.setExpanded(True)
        self.tree.resizeColumnToContents(0)
        self.tree.setColumnWidth(0, min(self.tree.columnWidth(0) + 24, 420))

    def text(self) -> str:
        """What is shown, as plain text."""
        lines = [self.windowTitle(), self.choice.currentText(), ""]
        for group in self.groups():
            lines.append(group.title)
            lines += [
                f"  {name.strip()}: {value}" if value else f"  {name.strip()}"
                for name, value in group.rows
            ]
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"
