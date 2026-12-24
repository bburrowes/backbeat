"""Removing metadata (tags and pictures) from audio files, without touching the audio. No Qt here.

Nothing is decoded or encoded: the audio's bytes are copied as they are, so no
quality can be lost. What is removed depends on the format, found from the
file's contents rather than its name:

- Ogg Vorbis and Opus: every comment in the comment header, pictures
  included. The encoder's name, which the format requires, is kept. Its pages
  are numbered again if the header now takes fewer pages.
- MP3: ID3v2 tags at the start, and ID3v1, APE, Lyrics3 and ID3v2 tags at the end.
- WAV: tag chunks, such as LIST INFO, id3 and bext. Cue points and the like stay.
- FLAC: Vorbis comments and pictures, and an ID3v2 tag before the stream.

A file whose layout is not understood is left alone, with why.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import struct
import tempfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Final

from chartography.edit.files import backup_path

from backbeat.audio import AUDIO_TYPES
from backbeat.backups import Entry, long_path

COPY_BLOCK: Final = 1 << 20


class Unsupported(Exception):
    """The file's layout is not one this module can safely change."""


# --- Ogg's checksum


def _reverse_bits(byte: int) -> int:
    return int(f"{byte:08b}"[::-1], 2)


_REVERSE: Final = bytes(_reverse_bits(n) for n in range(256))


def ogg_crc(data: bytes) -> int:
    """Ogg's page checksum: CRC-32, polynomial 0x04C11DB7, not reflected, no XOR.

    It is zlib's CRC-32 in a mirror, so it is worked out by zlib, quickly.

    >>> hex(ogg_crc(b"OggS"))
    '0x5fb0a94f'
    """
    raw = zlib.crc32(data.translate(_REVERSE), 0xFFFFFFFF) ^ 0xFFFFFFFF
    return int(f"{raw:032b}"[::-1], 2)


# --- What to write


@dataclass(frozen=True, slots=True)
class OggPages:
    """Ogg pages from ``offset`` to the end, with ``renumber`` added to each page's number."""

    offset: int
    renumber: int


Piece = bytes | tuple[int, int] | OggPages
"""Bytes to write, ``(offset, length)`` to copy from the original, or Ogg pages."""


@dataclass(slots=True)
class Layout:
    """How to write a file without its metadata.

    Attributes:
        removed: What is removed, for people. Empty if there is nothing.
        pieces: What to write, in order.
    """

    removed: list[str] = field(default_factory=list)
    pieces: list[Piece] = field(default_factory=list)


def layout(path: Path) -> Layout:
    """How to remove a file's metadata. Reads only the parts that hold it.

    Raises:
        Unsupported: If the file's layout is not understood.
        OSError: If it cannot be read.
    """
    with open(long_path(path), "rb") as file:
        size = os.fstat(file.fileno()).st_size
        start = file.read(12)
        file.seek(0)
        if start.startswith(b"OggS"):
            return _ogg(file)
        if start[:4] == b"RIFF" and start[8:12] == b"WAVE":
            return _wav(file, size)
        skip = _id3_size(start)
        file.seek(skip)
        if file.read(4) == b"fLaC":
            return _flac(file, size, skip)
        return _mp3(file, size)


def _syncsafe(data: bytes) -> int:
    return (data[0] << 21) | (data[1] << 14) | (data[2] << 7) | data[3]


def _id3_size(header: bytes) -> int:
    """The size of an ID3v2 tag starting with this header, or 0 if it is not one."""
    if len(header) < 10 or header[:3] != b"ID3" or any(b & 0x80 for b in header[6:10]):
        return 0
    return 10 + _syncsafe(header[6:10]) + (10 if header[5] & 0x10 else 0)


def _mp3(file: BinaryIO, size: int) -> Layout:
    found = Layout()
    start = 0
    while True:  # Some files have several, one after another.
        file.seek(start)
        tag = _id3_size(file.read(10))
        if not tag:
            break
        start += tag
        found.removed.append("ID3v2 tag")
    end = size
    while True:
        before = end
        if end - 128 >= start:
            file.seek(end - 128)
            if file.read(3) == b"TAG":
                end -= 128
                found.removed.append("ID3v1 tag")
                if end - 227 >= start:
                    file.seek(end - 227)
                    if file.read(4) == b"TAG+":
                        end -= 227
        if end - 32 >= start:
            file.seek(end - 32)
            footer = file.read(32)
            if footer[:8] == b"APETAGEX":
                length, flags = struct.unpack("<I4xI", footer[12:24])
                end -= length + (32 if flags & 0x80000000 else 0)
                found.removed.append("APE tag")
        if end - 15 >= start:
            file.seek(end - 15)
            tail = file.read(15)
            if tail[6:] == b"LYRICS200" and tail[:6].isdigit():
                end -= int(tail[:6]) + 15
                found.removed.append("Lyrics3 tag")
        if end - 10 >= start:
            file.seek(end - 10)
            footer = file.read(10)
            if footer[:3] == b"3DI" and not any(b & 0x80 for b in footer[6:10]):
                end -= 20 + _syncsafe(footer[6:10])
                found.removed.append("ID3v2 tag at the end")
        if end == before:
            break
    if end < start:
        raise Unsupported("its tags overlap")
    file.seek(start)
    sync = file.read(2)
    if len(sync) < 2 or sync[0] != 0xFF or sync[1] & 0xE0 != 0xE0:  # An MPEG frame.
        raise Unsupported("it is not in a format this knows: Ogg, MP3, WAV or FLAC")
    if found.removed:
        found.pieces = [(start, end - start)]
    return found


# WAV chunks that only hold metadata.
_WAV_TAGS: Final = frozenset(
    {b"id3 ", b"ID3 ", b"bext", b"iXML", b"_PMX", b"DISP", b"axml", b"cart"}
)


def _wav(file: BinaryIO, size: int) -> Layout:
    found = Layout()
    kept: list[tuple[int, int]] = []
    at = 12
    while at + 8 <= size:
        file.seek(at)
        name, length = struct.unpack("<4sI", file.read(8))
        whole = 8 + length + (length & 1)
        if at + 8 + length > size:
            if name == b"data":  # A data chunk that says it is longer: keep it all.
                whole = size - at
            else:
                raise Unsupported(f"its {name.decode('latin-1')!r} chunk is cut short")
        info = name == b"LIST" and file.read(4) == b"INFO"
        if name in _WAV_TAGS or info:
            label = "LIST INFO" if info else name.decode("latin-1").strip()
            found.removed.append(f"{label} chunk")
        else:
            kept.append((at, min(whole, size - at)))
        at += whole
    if not found.removed:
        return found
    body = sum(length for _, length in kept)
    found.pieces = [b"RIFF" + struct.pack("<I", 4 + body) + b"WAVE", *kept]
    return found


def _flac(file: BinaryIO, size: int, start: int) -> Layout:
    found = Layout()
    if start:
        found.removed.append("ID3v2 tag")
    blocks: list[tuple[int, int, int]] = []  # Type, offset of its body, length.
    at = start + 4
    while True:
        file.seek(at)
        header = file.read(4)
        if len(header) < 4:
            raise Unsupported("its metadata is cut short")
        kind, length = header[0] & 0x7F, int.from_bytes(header[1:4], "big")
        blocks.append((kind, at + 4, length))
        at += 4 + length
        if header[0] & 0x80:  # The last block.
            break
    names = {4: "Vorbis comments", 6: "picture"}
    for kind, _, _ in blocks:
        if kind in names:
            found.removed.append(names[kind])
    if not found.removed:
        return found
    kept = [block for block in blocks if block[0] not in names]
    pieces: list[Piece] = [b"fLaC"]
    for number, (kind, body, length) in enumerate(kept):
        last = 0x80 if number == len(kept) - 1 else 0
        pieces += [bytes([kind | last]) + length.to_bytes(3, "big"), (body, length)]
    pieces.append((at, size - at))
    found.pieces = pieces
    return found


# --- Ogg


@dataclass(frozen=True, slots=True)
class _Page:
    offset: int
    flags: int
    granule: int
    serial: int
    number: int
    lacing: bytes
    body: bytes

    @property
    def size(self) -> int:
        return 27 + len(self.lacing) + len(self.body)


def _read_page(file: BinaryIO, offset: int) -> _Page | None:
    file.seek(offset)
    header = file.read(27)
    if len(header) < 27:
        return None
    if header[:4] != b"OggS" or header[4] != 0:
        raise Unsupported("its Ogg pages are damaged")
    flags, granule, serial, number = struct.unpack("<BqII", header[5:22])
    lacing = file.read(header[26])
    body = file.read(sum(lacing))
    if len(body) < sum(lacing):
        raise Unsupported("its Ogg pages are cut short")
    return _Page(offset, flags, granule, serial, number, lacing, body)


def _page_bytes(
    flags: int, granule: int, serial: int, number: int, lacing: bytes, body: bytes
) -> bytes:
    header = b"OggS\x00" + struct.pack("<BqIII", flags, granule, serial, number, 0)
    page = bytearray(header + bytes([len(lacing)]) + lacing + body)
    page[22:26] = struct.pack("<I", ogg_crc(bytes(page)))
    return bytes(page)


def paginate(packets: list[bytes], serial: int, first: int) -> list[bytes]:
    """Header packets laid out on pages, numbered from ``first``.

    Each page holds up to 255 segments. Pages where a packet ends have granule
    position 0, as header pages do; pages where none ends have -1.
    """
    pages = []
    segments: list[tuple[int, bytes]] = []  # Lacing value and data, packet by packet.
    for packet in packets:
        for at in range(0, len(packet) + 1, 255):
            piece = packet[at : at + 255]
            segments.append((len(piece), piece))
            if len(piece) < 255:
                break
    number, continued = first, False
    for at in range(0, len(segments), 255):
        chunk = segments[at : at + 255]
        lacing = bytes(length for length, _ in chunk)
        ends = any(length < 255 for length, _ in chunk)
        flags = 0x01 if continued else 0
        pages.append(
            _page_bytes(
                flags, 0 if ends else -1, serial, number, lacing, b"".join(p for _, p in chunk)
            )
        )
        continued = chunk[-1][0] == 255
        number += 1
    return pages


def _comments(packet: bytes, prefix: bytes) -> tuple[bytes, list[bytes]]:
    """The vendor string and comments of an Opus or Vorbis comment header."""
    at = len(prefix)
    (vendor,) = struct.unpack_from("<I", packet, at)
    name = packet[at + 4 : at + 4 + vendor]
    at += 4 + vendor
    (count,) = struct.unpack_from("<I", packet, at)
    at += 4
    comments = []
    for _ in range(count):
        (length,) = struct.unpack_from("<I", packet, at)
        comments.append(packet[at + 4 : at + 4 + length])
        at += 4 + length
    if at > len(packet):
        raise Unsupported("its comment header is damaged")
    return name, comments


def _ogg(file: BinaryIO) -> Layout:
    found = Layout()
    pages: list[_Page] = []
    packets: list[bytes] = []
    partial = b""
    needed = None
    offset = 0
    while needed is None or len(packets) < needed:
        page = _read_page(file, offset)
        if page is None:
            raise Unsupported("its headers are cut short")
        if pages and page.serial != pages[0].serial:
            raise Unsupported("it holds more than one stream")
        pages.append(page)
        offset += page.size
        at = 0
        for length in page.lacing:
            partial += page.body[at : at + length]
            at += length
            if length < 255:
                packets.append(partial)
                partial = b""
                if needed is None:
                    if packets[0].startswith(b"OpusHead"):
                        needed = 2
                    elif packets[0].startswith(b"\x01vorbis"):
                        needed = 3
                    else:
                        raise Unsupported("it is neither Opus nor Vorbis")
                if len(packets) == needed and at != len(page.body):
                    raise Unsupported("its audio starts on a header page")
    opus = needed == 2
    prefix = b"OpusTags" if opus else b"\x03vorbis"
    if len(pages[0].lacing) != 1 or partial:
        raise Unsupported("its first page holds more than the first header")
    vendor, comments = _comments(packets[1], prefix)
    if not comments:
        return found
    pictures = sum(c.upper().startswith(b"METADATA_BLOCK_PICTURE=") for c in comments)
    text = len(comments) - pictures
    parts = [f"{text} tag{'s' if text != 1 else ''}"] if text else []
    if pictures:
        parts.append(f"{pictures} picture{'s' if pictures != 1 else ''}")
    found.removed.append(" and ".join(parts) + " in the comment header")
    empty = prefix + struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", 0)
    if not opus:
        empty += b"\x01"  # Vorbis's framing bit.
    first = pages[0]
    header = _page_bytes(
        first.flags, first.granule, first.serial, first.number, first.lacing, first.body
    )
    rest = paginate([empty, *packets[2:]], first.serial, first.number + 1)
    found.pieces = [header, *rest, OggPages(offset, len(rest) + 1 - len(pages))]
    return found


def _ogg_pages(file: BinaryIO, offset: int, renumber: int) -> Iterator[bytes]:
    """Pages from ``offset`` on, renumbered, with their checksums worked out again."""
    while (page := _read_page(file, offset)) is not None:
        offset += page.size
        yield _page_bytes(
            page.flags, page.granule, page.serial, page.number + renumber, page.lacing, page.body
        )


def write(path: Path, found: Layout, out: BinaryIO) -> None:
    """Write the file without its metadata, as ``found`` says."""
    with open(long_path(path), "rb") as file:
        for piece in found.pieces:
            if isinstance(piece, bytes):
                out.write(piece)
            elif isinstance(piece, OggPages):
                if piece.renumber == 0:  # The same numbers: the pages are copied as they are.
                    file.seek(piece.offset)
                    shutil.copyfileobj(file, out, COPY_BLOCK)
                else:
                    for page in _ogg_pages(file, piece.offset, piece.renumber):
                        out.write(page)
            else:
                start, length = piece
                file.seek(start)
                while length > 0:
                    block = file.read(min(COPY_BLOCK, length))
                    if not block:
                        raise Unsupported("it is shorter than it was")
                    out.write(block)
                    length -= len(block)


# --- Song folders


@dataclass(frozen=True, slots=True)
class Strip:
    """What clearing one audio file's metadata does.

    Attributes:
        source: The file.
        removed: What is removed, for people. Empty if it is left alone.
        skip: Why it is left alone, if it cannot be changed.
        size: Its size and change time when planned, to know it is unchanged.
    """

    source: Path
    removed: tuple[str, ...] = ()
    skip: str | None = None
    size: tuple[int, int] = (0, 0)

    def describe(self) -> str:
        """One line, for the review."""
        if self.skip is not None:
            return f"{self.source.name}: left alone, as {self.skip}"
        if not self.removed:
            return f"{self.source.name}: no metadata"
        return f"{self.source.name}: remove {', '.join(self.removed)}"


def plan(folder: Path) -> list[Strip]:
    """What clearing a song folder's audio metadata would do. Changes nothing."""
    try:
        files = sorted(
            (p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_TYPES),
            key=lambda p: p.name.lower(),
        )
    except OSError:
        return []
    found = []
    for source in files:
        try:
            status = long_path(source).stat()
            removed = tuple(layout(source).removed)
        except Unsupported as why:
            found.append(Strip(source, skip=str(why)))
            continue
        except (OSError, struct.error, IndexError, ValueError) as error:
            found.append(Strip(source, skip=f"it cannot be read: {error}"))
            continue
        found.append(Strip(source, removed, size=(status.st_size, status.st_mtime_ns)))
    return found


@dataclass(frozen=True, slots=True)
class Stripped:
    """What clearing a song's audio metadata did.

    Attributes:
        steps: Each audio file, as planned.
        entries: Each file changed, to record for reverting.
        errors: Files that failed, with why. The others are still changed.
    """

    steps: tuple[Strip, ...]
    entries: tuple[Entry, ...] = ()
    errors: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StripJob:
    """Plans clearing a song folder's audio metadata, and does it if ``backup`` is set.

    Run in worker processes. Each original is copied to the backup folder,
    where ``FileEdit.save`` would put it, before it is replaced.
    """

    backup: str | None = None

    def __call__(self, folder: Path) -> Stripped:
        steps = tuple(plan(folder))
        if self.backup is None:
            return Stripped(steps)
        entries, errors = [], []
        for step in steps:
            if step.removed and step.skip is None:
                try:
                    entries.append(strip(step, Path(self.backup)))
                except Exception as error:  # The other files are still changed.
                    errors.append(f"{step.source.name}: {error}")
        return Stripped(steps, tuple(entries), tuple(errors))


def strip(step: Strip, backup: Path) -> Entry:
    """Remove one file's metadata, keeping the original in ``backup``.

    The new file is written under a temporary name first, so nothing is changed
    until it is complete.

    Raises:
        RuntimeError: If the file changed since it was planned.
    """
    source = step.source
    status = long_path(source).stat()
    if (status.st_size, status.st_mtime_ns) != step.size:
        raise RuntimeError("it changed since this was planned")
    found = layout(source)
    handle, temporary = tempfile.mkstemp(
        prefix=".backbeat-", suffix=source.suffix, dir=long_path(source.parent)
    )
    written = Path(temporary)
    try:
        with os.fdopen(handle, "wb") as out:
            write(source, found, out)
        after = _digest(written)
        copy = long_path(backup_path(backup, source))
        if not copy.exists():
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(long_path(source), copy)
        os.replace(written, long_path(source))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(written)
        raise
    return Entry(source, "changed", after)


def _digest(path: Path) -> str:
    """The fingerprint ``backups`` keeps, read a block at a time."""
    import hashlib

    md5 = hashlib.md5()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(COPY_BLOCK), b""):
            md5.update(block)
    return md5.hexdigest()
