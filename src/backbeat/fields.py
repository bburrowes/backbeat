"""The ``song.ini`` fields Backbeat knows about. No Qt here."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

KEY: Final = re.compile(r"[A-Za-z][\w./-]*")
"""Keys that chartography's ``edit_ini`` can write."""

_TAG: Final = re.compile(r"</?[a-zA-Z][^<>]*>")


@dataclass(frozen=True, slots=True)
class Field:
    """A known ``song.ini`` key."""

    key: str
    label: str
    group: str
    numeric: bool = False
    hint: str = ""


def _fields(
    group: str, numeric: bool, *items: tuple[str, str] | tuple[str, str, str]
) -> list[Field]:
    return [
        Field(item[0], item[1], group, numeric, item[2] if len(item) > 2 else "") for item in items
    ]


FIELDS: Final = (
    _fields(
        "Song",
        False,
        ("name", "Name"),
        ("artist", "Artist"),
        ("album", "Album"),
        ("genre", "Genre"),
        ("year", "Year"),
        ("charter", "Charter", "Colour tags such as <color=#f00> are allowed"),
        ("icon", "Icon", "Source icon name, for example mypack"),
        ("playlist", "Playlist"),
        ("sub_playlist", "Sub-playlist"),
        ("loading_phrase", "Loading phrase"),
        ("tags", "Tags"),
    )
    + _fields(
        "Numbers",
        True,
        ("album_track", "Album track"),
        ("playlist_track", "Playlist track"),
        ("song_length", "Song length", "Milliseconds"),
        ("preview_start_time", "Preview start", "Milliseconds"),
        ("video_start_time", "Video start", "Milliseconds"),
        ("delay", "Delay", "Milliseconds; positive makes notes later"),
    )
    + _fields(
        "Difficulty",
        True,
        ("diff_band", "Band"),
        ("diff_guitar", "Guitar"),
        ("diff_guitar_coop", "Co-op guitar"),
        ("diff_rhythm", "Rhythm"),
        ("diff_bass", "Bass"),
        ("diff_drums", "Drums"),
        ("diff_drums_real", "Pro drums"),
        ("diff_keys", "Keys"),
        ("diff_guitarghl", "GHL guitar"),
        ("diff_guitar_coop_ghl", "GHL co-op guitar"),
        ("diff_rhythm_ghl", "GHL rhythm"),
        ("diff_bassghl", "GHL bass"),
        ("diff_vocals", "Vocals"),
        ("diff_vocals_harm", "Harmonies"),
    )
    + _fields(
        "Settings",
        False,
        ("pro_drums", "Pro drums", "True or False"),
        ("five_lane_drums", "Five-lane drums", "True or False"),
        ("eighthnote_hopo", "Eighth-note HOPOs", "True or False"),
        ("hopo_frequency", "HOPO frequency", "Ticks"),
        ("multiplier_note", "Star power note", "103 or 116"),
        ("sustain_cutoff_threshold", "Sustain cutoff", "Ticks"),
        ("explicit_lyrics", "Explicit lyrics", "True or False"),
        ("modchart", "Modchart", "True or False"),
    )
)

BY_KEY: Final = {field.key: field for field in FIELDS}
GROUPS: Final = tuple(dict.fromkeys(field.group for field in FIELDS))
OTHER_GROUP: Final = "Other"


def strip_tags(text: str) -> str:
    """Remove colour and other markup, as games show it.

    >>> strip_tags("<color=#ff0000>Me</color>")
    'Me'
    """
    return _TAG.sub("", text)


_RICH_TAG: Final = re.compile(r"<(/?)([a-zA-Z]+)(?:\s*=\s*([^<>]*))?>")
_SIMPLE: Final = frozenset({"b", "i", "u", "s"})
_COLOUR: Final = re.compile(r"#[0-9a-fA-F]{3,8}|[a-zA-Z]+")


def _html_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def rich_html(text: str) -> str:
    """Turn the rich text tags games show into HTML that Qt can draw.

    ``<color=…>``, ``<b>``, ``<i>``, ``<u>`` and ``<s>`` are kept. Other tags,
    such as ``<size>``, are left out, because they would not fit the place the
    text is shown. Everything else is escaped, so it shows as written.

    >>> rich_html("<color=#6ff536><b>python</b></color> & co")
    '<span style="color:#6ff536"><b>python</b></span> &amp; co'
    >>> rich_html("<size=20>Big</size> <3")
    'Big &lt;3'
    """
    parts = []
    last = 0
    for match in _RICH_TAG.finditer(text):
        parts.append(_html_escape(text[last : match.start()]))
        last = match.end()
        closing, name, value = match[1], match[2].lower(), (match[3] or "").strip(" \"'")
        if name in _SIMPLE:
            parts.append(f"<{closing}{name}>")
        elif name == "color":
            if closing:
                parts.append("</span>")
            elif _COLOUR.fullmatch(value):
                parts.append(f'<span style="color:{value}">')
            else:
                parts.append("<span>")  # A colour that cannot be read: keep the nesting.
    parts.append(_html_escape(text[last:]))
    return "".join(parts)


def has_tags(text: str) -> bool:
    """Whether text has rich text tags in it."""
    return _RICH_TAG.search(text) is not None


def can_write(key: str) -> bool:
    """Whether chartography can write this key back to ``song.ini``."""
    return KEY.fullmatch(key) is not None


def label(key: str) -> str:
    """A name for a key, for people."""
    field = BY_KEY.get(key)
    return field.label if field else key
