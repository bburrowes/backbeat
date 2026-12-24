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
[HardDrums]
{
  0 = N 1 0
}
"""


def write_chart(tmp_path: Path) -> Path:
    chart = tmp_path / "notes.chart"
    chart.write_bytes(CHART % {b"name": b"x", b"artist": b"y"} + DRUMS)
    return chart


def test_drum_notes_count_every_pad_and_fret_chords_count_once(tmp_path: Path) -> None:
    result = jobs.analyse(write_chart(tmp_path))
    stats = result.stats
    assert stats is not None
    by_track = {(track.instrument, track.difficulty): track for track in stats.tracks}
    # A kick with a snare is two notes, and a double kick is a note of its own.
    assert by_track["Drums", "Expert"].notes == 8
    assert by_track["Guitar", "Expert"].notes == 4
    assert stats.notes == 8  # The most on any Expert track.
    assert by_track["Drums", "Expert"].star_power == 1


def test_song_details_cover_the_song_and_every_track(tmp_path: Path) -> None:
    details = jobs.song_details(write_chart(tmp_path))
    song = {group.title: dict(group.rows) for group in details.groups}
    assert song["Chart"]["Resolution"] == "192 ticks per beat"
    assert song["Tempo"]["Average BPM"] == "120.0"
    assert song["Tempo"]["Time signatures"] == "4/4"
    assert song["Global events"]["Sections"] == "1"
    assert details.sections == ((2.0, "Verse"),)
    names = [(track.instrument, track.difficulty) for track in details.tracks]
    assert names == [("Guitar", "Expert"), ("Drums", "Expert"), ("Drums", "Hard")]

    drums = {group.title: dict(group.rows) for group in details.tracks[1].groups}
    assert drums["Notes"]["Notes"] == "8 (every pad)"
    assert "Sustains" not in drums["Notes"]  # None on a 4-lane kit.
    assert drums["Pads"] == {"Kick": "3", "Red": "2", "Yellow": "1", "Blue": "1", "Green": "1"}
    assert drums["Modifiers"] == {"Double kick": "1"}
    assert drums["Phrases"] == {"Star power": "1"}
    assert drums["Scoring"]["Base score (1x, no solos)"].replace(",", "").isdigit()
    assert "Activation fills" in drums["Scoring"]
    assert "Note types" not in drums  # Strums and HOPOs are for fretted parts.

    guitar = {group.title: dict(group.rows) for group in details.tracks[0].groups}
    assert guitar["Lanes"] == {"Blue": "1", "Green": "1", "Red": "1", "Yellow": "1"}
    assert guitar["Notes"]["Sustains"] == "1"
    assert guitar["Density"]["Peak notes per second"] == "2"  # Notes are half a second apart.
    assert guitar["Density"]["Densest second"] == "0:00.000 to 0:01.000"
    sections = guitar["Notes per section (a chord counts once)"]
    assert sections == {"Verse": "0  (0.0/s)"}  # The notes all come before it.
    assert details.tracks[0].density and details.tracks[0].peak == (0.5, 2.0)


def test_lyric_counts_tell_entries_syllables_and_words_apart(tmp_path: Path) -> None:
    # As in some real charts: a phrase in one entry, joiners, and an entry of tags alone.
    lyrics = ("It is true-", "_", "<i><color=#F4A11F>", "Lo-", "yal", "-", "you")
    events = "".join(f'  {n * 48} = E "lyric {text}"\n' for n, text in enumerate(lyrics))
    events = '  0 = E "phrase_start"\n' + events + '  400 = E "phrase_end"\n'
    chart = write_chart(tmp_path)
    data = chart.read_bytes().replace(b'  768 = E "section Verse"\n', events.encode())
    chart.write_bytes(data)
    found = {g.title: dict(g.rows) for g in jobs.song_details(chart).groups}
    assert found["Lyrics (lead vocals)"] == {
        "Lyric entries": "7",
        "Sung syllables": "4",  # It is true-, Lo-, yal, you.
        "Words": "5",  # It, is, true, Loyal, you: more words than syllables, rightly.
        "Lines": "1",
    }


def test_vocals_are_summarised_with_no_difficulty() -> None:
    from chartography import Instrument, Song
    from chartography.model import Metadata, TempoMap, VocalNote, VocalTrack

    def part(instrument: Instrument, count: int) -> VocalTrack:
        # Eighth notes at 120 BPM: four a second.
        return VocalTrack(instrument, [VocalNote(n * 96, 48, 60, "la") for n in range(count)])

    song = Song(
        Metadata(),
        TempoMap(192),
        vocals={
            Instrument.VOCALS: part(Instrument.VOCALS, 40),
            Instrument.HARMONY_1: part(Instrument.HARMONY_1, 30),
            Instrument.HARMONY_2: part(Instrument.HARMONY_2, 36),  # The busiest part.
        },
    )
    stats = jobs.summarise(song)
    assert stats.tracks == ()  # No instrument tracks, so nothing with a difficulty.
    found = {v.instrument: (v.difficulty, v.notes, v.peak_nps) for v in stats.vocals}
    assert found == {"Vocals": ("", 40, 4.0), "Harmonies": ("", 36, 4.0)}
    assert stats.instruments == ("Vocals", "Harmonies")


def test_names_and_times() -> None:
    assert jobs.pitch_name(60) == "C4" and jobs.pitch_name(84) == "C6"
    assert jobs.clock(61.5) == "1:01.500"


def test_multipliers_for_one_difficulty(tmp_path: Path) -> None:
    chart = write_chart(tmp_path)
    expert = jobs.multipliers(chart, "Expert")
    assert set(expert) == {("Guitar", "Expert"), ("Drums", "Expert")}
    assert all(value is not None and value >= 1 for value in expert.values())
    assert set(jobs.multipliers(chart, "Hard")) == {("Drums", "Hard")}
    assert jobs.multipliers(chart, "Easy") == {}
    every = jobs.multipliers(chart, jobs.ALL)
    assert every == {**expert, **jobs.multipliers(chart, "Hard")}


def test_analysis_counts_mistakes_even_when_the_chart_cannot_be_read(tmp_path: Path) -> None:
    chart = write_chart(tmp_path)
    result = jobs.analyse(chart)
    assert result.errors >= 2  # No song.ini, and no audio.
    assert result.error is None
    chart.write_bytes(b"not a chart")
    broken = jobs.analyse(chart)
    assert broken.stats is None and broken.error
    assert broken.errors > result.errors  # The chart itself is now a mistake too.
