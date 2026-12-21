from pathlib import Path

from conftest import CHART

from backbeat import jobs

DRUMS = b"""[ExpertDrums]
{
  0 = N 0 0
  0 = N 1 0
  192 = N 32 0
  192 = N 2 0
  384 = N 3 0
  576 = N 0 0
  576 = N 1 0
  576 = N 4 0
  768 = S 2 400
}
"""


def test_drum_notes_count_every_pad_and_fret_chords_count_once(tmp_path: Path) -> None:
    chart = tmp_path / "notes.chart"
    chart.write_bytes(CHART % {b"name": b"x", b"artist": b"y"} + DRUMS)
    stats = jobs.analyse(chart)
    by_instrument = {track.instrument: track for track in stats.tracks}
    # A kick with a snare is two notes, and a double kick is a note of its own.
    assert by_instrument["Drums"].notes == 8
    assert by_instrument["Guitar"].notes == 4
    assert stats.notes == 8  # The most on any Expert track.
    assert by_instrument["Drums"].star_power == 1
    for track in stats.tracks:
        assert track.star_power_multiplier is not None and track.star_power_multiplier >= 1
