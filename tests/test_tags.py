from __future__ import annotations

import struct
from pathlib import Path

import numpy as np
import pytest
import soundfile

from backbeat import backups
from backbeat.tags import (
    OggPages,
    StripJob,
    _comments,
    _page_bytes,
    _read_page,
    layout,
    ogg_crc,
    paginate,
    plan,
)

RATE = 48000


def audio(seconds: float = 1.0) -> np.ndarray:
    frames = int(RATE * seconds)
    rng = np.random.default_rng(0)
    return (0.2 * rng.standard_normal((frames, 2))).astype("float32")


def tagged(path: Path, **options: object) -> Path:
    """A file with a title and an artist, as libsndfile writes them."""
    with soundfile.SoundFile(str(path), "w", RATE, 2, **options) as file:  # type: ignore[arg-type]
        file.title = "A title"
        file.artist = "An artist"
        file.write(audio())
    return path


def samples(path: Path) -> np.ndarray:
    data, _ = soundfile.read(str(path), dtype="float32", always_2d=True)
    return data


def strip_all(folder: Path, backup: Path) -> list[str]:
    result = StripJob(backup=str(backup))(folder)
    assert result.errors == ()
    return [entry.path.name for entry in result.entries]


def comments(path: Path, prefix: bytes) -> list[bytes]:
    with open(path, "rb") as file:
        first = _read_page(file, 0)
        assert first is not None
        second = _read_page(file, first.size)
        assert second is not None
    return _comments(second.body, prefix)[1]


@pytest.mark.parametrize(
    ("name", "options", "removed"),
    [
        # libsndfile adds an ENCODER comment of its own to Vorbis.
        ("song.ogg", {"format": "OGG", "subtype": "VORBIS"}, "3 tags in the comment header"),
        ("song.opus", {"format": "OGG", "subtype": "OPUS"}, "2 tags in the comment header"),
        ("song.wav", {"format": "WAV", "subtype": "PCM_16"}, "LIST INFO chunk"),
        ("song.flac", {"format": "FLAC"}, "Vorbis comments"),
    ],
)
def test_tags_go_and_the_audio_stays(
    tmp_path: Path, name: str, options: dict[str, object], removed: str
) -> None:
    song = tmp_path / "Song"
    song.mkdir()
    path = tagged(song / name, **options)
    before = samples(path)
    original = path.read_bytes()
    assert soundfile.info(str(path)).extra_info  # Something to remove.
    (step,) = plan(song)
    assert step.removed == (removed,)

    assert strip_all(song, tmp_path / "backup") == [name]
    assert np.array_equal(samples(path), before)  # Not one sample different.
    assert layout(path).removed == []  # Nothing left.
    assert len(path.read_bytes()) < len(original)
    with soundfile.SoundFile(str(path)) as file:
        assert (file.title, file.artist) == ("", "")
    if name == "song.wav":  # The RIFF size is right.
        data = path.read_bytes()
        assert struct.unpack_from("<I", data, 4)[0] == len(data) - 8
    if name.endswith((".ogg", ".opus")):
        prefix = b"\x03vorbis" if name.endswith(".ogg") else b"OpusTags"
        assert comments(path, prefix) == []


def with_comments(path: Path, extra: list[bytes]) -> None:
    """Give an Opus file more comments, so its header spans many pages."""
    with open(path, "rb") as file:
        first = _read_page(file, 0)
        assert first is not None
        second = _read_page(file, first.size)
        assert second is not None
        vendor, found = _comments(second.body, b"OpusTags")
        file.seek(first.size + second.size)
        rest = file.read()
    every = found + extra
    packet = b"OpusTags" + struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", len(every))
    packet += b"".join(struct.pack("<I", len(c)) + c for c in every)
    header = paginate([packet], first.serial, 1)
    pages = []
    offset = 0
    while offset < len(rest):  # Renumbered after the longer header.
        page = _read_page(_Bytes(rest), offset)
        assert page is not None
        pages.append(
            _page_bytes(
                page.flags, page.granule, page.serial, page.number + len(header) - 1,
                page.lacing, page.body,
            )
        )  # fmt: skip
        offset += page.size
    raw = path.read_bytes()[: first.size]
    path.write_bytes(raw + b"".join(header) + b"".join(pages))


class _Bytes:
    """Enough of a file, over bytes, for ``_read_page``."""

    def __init__(self, data: bytes) -> None:
        self.data, self.at = data, 0

    def seek(self, at: int) -> None:
        self.at = at

    def read(self, count: int) -> bytes:
        piece = self.data[self.at : self.at + count]
        self.at += len(piece)
        return piece


def test_a_header_with_a_picture_takes_fewer_pages_after(tmp_path: Path) -> None:
    song = tmp_path / "Song"
    song.mkdir()
    path = tagged(song / "song.opus", format="OGG", subtype="OPUS")
    picture = b"METADATA_BLOCK_PICTURE=" + bytes(range(256)) * 400  # About 100 KB.
    with_comments(path, [picture])
    before = samples(path)
    assert len(before) == RATE  # It still plays, whole.
    (step,) = plan(song)
    assert step.removed == ("2 tags and 1 picture in the comment header",)
    renumber = [p for p in layout(path).pieces if isinstance(p, OggPages)]
    assert renumber and renumber[0].renumber < 0  # Fewer header pages: the rest are renumbered.

    strip_all(song, tmp_path / "backup")
    assert np.array_equal(samples(path), before)
    assert path.stat().st_size < 10_000 + len(before) // 4
    # Every page's number follows the last, and every checksum is right.
    offset, number = 0, 0
    with open(path, "rb") as file:
        while (page := _read_page(file, offset)) is not None:
            assert page.number == number
            file.seek(offset)
            raw = bytearray(file.read(page.size))
            stored = struct.unpack_from("<I", raw, 22)[0]
            raw[22:26] = bytes(4)
            assert ogg_crc(bytes(raw)) == stored
            offset, number = offset + page.size, number + 1


def id3v2(text: bytes) -> bytes:
    frame = b"TIT2" + struct.pack(">I", len(text) + 1) + b"\x00\x00" + b"\x00" + text
    size = len(frame) + 100  # With padding.
    syncsafe = bytes([(size >> 21) & 0x7F, (size >> 14) & 0x7F, (size >> 7) & 0x7F, size & 0x7F])
    return b"ID3\x03\x00\x00" + syncsafe + frame + bytes(100)


def test_mp3_tags_at_both_ends_go_and_every_audio_byte_stays(tmp_path: Path) -> None:
    song = tmp_path / "Song"
    song.mkdir()
    plain = tmp_path / "plain.mp3"
    soundfile.write(str(plain), audio(), RATE, format="MP3", subtype="MPEG_LAYER_III")
    frames = plain.read_bytes()
    assert not frames.startswith(b"ID3")  # libsndfile wrote no tag of its own.
    items = b"\x05\x00\x00\x00\x00\x00\x00\x00Title\x00Hello"
    # Version, size of the items and footer, number of items, flags.
    ape_footer = b"APETAGEX" + struct.pack("<IIII", 2000, len(items) + 32, 1, 0) + bytes(8)
    ape = items + ape_footer
    id3v1 = b"TAG" + b"A title".ljust(30, b"\0") + bytes(95)
    path = song / "song.mp3"
    path.write_bytes(id3v2(b"A title") + id3v2(b"Again") + frames + ape + id3v1)
    assert soundfile.info(str(path)).frames > 0  # It plays, tags and all.

    (step,) = plan(song)
    assert step.removed == ("ID3v2 tag", "ID3v2 tag", "ID3v1 tag", "APE tag")
    strip_all(song, tmp_path / "backup")
    assert path.read_bytes() == frames  # Exactly the audio, byte for byte.


def test_files_without_metadata_are_left_alone(tmp_path: Path) -> None:
    song = tmp_path / "Song"
    song.mkdir()
    soundfile.write(str(song / "song.wav"), audio(), RATE)
    (song / "guitar.ogg").write_bytes(b"not audio at all")
    steps = {step.source.name: step for step in plan(song)}
    assert steps["song.wav"].removed == () and steps["song.wav"].skip is None
    assert steps["guitar.ogg"].skip is not None
    assert StripJob(backup=str(tmp_path / "backup"))(song).entries == ()


def test_clearing_can_be_reverted(tmp_path: Path) -> None:
    song = tmp_path / "Song"
    song.mkdir()
    path = tagged(song / "song.ogg", format="OGG", subtype="VORBIS")
    original = path.read_bytes()
    backup = tmp_path / "backup"
    result = StripJob(backup=str(backup))(song)
    backups.record(backup, "Clear audio metadata", result.entries)
    steps = backups.plan_revert(backups.runs(tmp_path)[0])
    done = backups.revert(steps, tmp_path / "revert", "Revert")
    assert [error for _, error in done] == [None]
    assert path.read_bytes() == original
