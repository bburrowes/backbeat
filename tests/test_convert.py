from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest
import soundfile
from chartography.edit.files import backup_path

from backbeat import backups
from backbeat.convert import ConvertJob, Target, plan


def clicks(path: Path, rate: int = 44100, seconds: float = 3.0, **options: object) -> Path:
    """Quiet noise with a click at 1 s and 2 s, so timing can be checked."""
    frames = int(rate * seconds)
    audio = 0.01 * np.random.default_rng(0).standard_normal((frames, 2)).astype("float32")
    audio[rate] = audio[2 * rate] = 0.9
    soundfile.write(str(path), audio, rate, **options)  # type: ignore[arg-type]
    return path


def click_times(path: Path) -> list[float]:
    audio, rate = soundfile.read(str(path), dtype="float32", always_2d=True)
    return [
        (int(np.argmax(np.abs(audio[int(a * rate) : int(b * rate), 0]))) + int(a * rate)) / rate
        for a, b in ((0.5, 1.5), (1.5, 2.5))
    ]


def test_wav_becomes_opus_in_sync_and_backed_up(tmp_path: Path) -> None:
    song = tmp_path / "Song"
    song.mkdir()
    source = clicks(song / "song.wav")
    original = source.read_bytes()
    backup = tmp_path / "backup"
    result = ConvertJob(Target("opus"), backup=str(backup))(song)

    assert result.errors == ()
    opus = song / "song.opus"
    assert not source.exists() and opus.exists()
    info = soundfile.info(str(opus))
    assert (info.format, info.subtype, info.samplerate) == ("OGG", "OPUS", 48000)
    assert info.duration == pytest.approx(3.0, abs=1 / 48000)  # Not a sample longer.
    assert click_times(opus) == pytest.approx([1.0, 2.0], abs=1 / 48000)
    kbps = opus.stat().st_size * 8 / info.duration / 1000
    assert 70 < kbps < 95  # 80 kbps, plus Ogg's own share.
    assert backup_path(backup, source).read_bytes() == original
    assert [(e.path.name, e.action) for e in result.entries] == [
        ("song.opus", "created"),
        ("song.wav", "removed"),
    ]
    # Recorded, it can be reverted like any save.
    backups.record(backup, "Convert", result.entries)
    steps = backups.plan_revert(backups.runs(tmp_path)[0])
    assert all(step.edit is not None for step in steps)
    done = backups.revert(steps, tmp_path / "revert backup", "Revert")
    assert [error for _, error in done] == [None, None]
    assert sorted(p.name for p in song.iterdir()) == ["song.wav"]
    assert source.read_bytes() == original


def test_vorbis_keeps_the_sample_rate_and_the_name_if_it_can(tmp_path: Path) -> None:
    song = tmp_path / "Song"
    song.mkdir()
    # An Ogg file holding Opus: only its contents change, and its name is kept.
    clicks(song / "Guitar.OGG", 48000, format="OGG", subtype="OPUS")
    clicks(song / "drums.flac", 44100)
    target = Target("vorbis", quality=6, convert_lossy=True)
    result = ConvertJob(target, backup=str(tmp_path / "backup"))(song)
    assert result.errors == ()
    assert sorted(p.name for p in song.iterdir()) == ["Guitar.OGG", "drums.ogg"]
    for name, rate in (("Guitar.OGG", 48000), ("drums.ogg", 44100)):
        info = soundfile.info(str(song / name))
        assert (info.subtype, info.samplerate) == ("VORBIS", rate)
        assert click_times(song / name) == pytest.approx([1.0, 2.0], abs=1 / rate)
    assert ("Guitar.OGG", "changed") in [(e.path.name, e.action) for e in result.entries]


def test_files_are_not_encoded_again_unless_asked(tmp_path: Path) -> None:
    song = tmp_path / "Song"
    song.mkdir()
    clicks(song / "song.opus", 48000, format="OGG", subtype="OPUS")
    clicks(song / "guitar.ogg", 44100, format="OGG", subtype="VORBIS")
    clicks(song / "bass.wav")
    clicks(song / "keys.wav")
    clicks(song / "keys.opus", 48000, format="OGG", subtype="OPUS")  # The name is taken.

    steps = {step.source.name: step for step in plan(song, Target("opus"))}
    assert steps["song.opus"].output is None and "already Opus" in (steps["song.opus"].skip or "")
    assert steps["guitar.ogg"].output is None and steps["guitar.ogg"].lossy
    assert steps["bass.wav"].output == song / "bass.opus"
    assert steps["bass.wav"].resample == (44100, 48000)
    assert steps["keys.wav"].output is None and "keys.opus" in (steps["keys.wav"].skip or "")

    # Only when asked is a lossy file encoded again, and it says so.
    lossy = {step.source.name: step for step in plan(song, Target("opus", convert_lossy=True))}
    assert lossy["guitar.ogg"].output == song / "guitar.opus"
    assert "already lossy" in lossy["guitar.ogg"].describe()
    assert lossy["song.opus"].output is None  # Never the same codec again.


def test_a_file_changed_since_planning_is_left_alone(tmp_path: Path) -> None:
    song = tmp_path / "Song"
    song.mkdir()
    source = clicks(song / "song.wav")
    job = ConvertJob(Target("opus"), backup=str(tmp_path / "backup"))
    step = plan(song, Target("opus"))[0]
    clicks(source, seconds=2.5)  # Changed by something else.
    os.utime(source, ns=(0, step.size[1] + 1))
    from backbeat.convert import convert

    with pytest.raises(RuntimeError, match="changed"):
        convert(step, job.target, tmp_path / "backup", [])
    assert sorted(p.name for p in song.iterdir()) == ["song.wav"]  # Nothing left behind.
