from pathlib import Path

from chartography.model import Metadata

from backbeat.fields import can_write, has_tags, rich_html, strip_tags
from backbeat.songs import SongRecord, read_record


def test_staging_and_going_back_to_the_saved_value() -> None:
    record = SongRecord(Path("x/notes.chart"), disk={"name": "A", "year": "1999"}, has_ini=True)
    record.stage("NAME", " B ")
    assert record.value("name") == "B" and record.is_staged("name") and record.dirty
    record.stage("name", "A")
    assert not record.dirty
    record.stage("year", None)
    assert record.value("year") is None and record.keys() == ["name"]
    record.stage("icon", None)  # Removing a key that is not there changes nothing.
    assert list(record.staged) == ["year"]


def test_undo_state_round_trips() -> None:
    record = SongRecord(Path("x/notes.chart"), disk={"name": "A"})
    before = record.staged_state("name")
    record.stage("name", "B")
    record.restore("name", before)
    assert not record.dirty


def test_reading_a_folder(pack: Path) -> None:
    record = read_record(pack / "A song" / "notes.chart", None)
    assert record.has_ini and record.editable and record.disk["name"] == "Bravo"
    assert record.album_art == pack / "A song" / "album.png"
    broken = read_record(pack / "F broken ini" / "notes.chart", None)
    assert not broken.editable and "[song]" in (broken.ini_problem or "")
    new = read_record(pack / "D no ini" / "notes.chart", Metadata(name="Delta", artist="Wu"))
    assert not new.has_ini and new.editable and new.disk == {"name": "Delta", "artist": "Wu"}


def test_rich_text_tags_become_html() -> None:
    assert rich_html("<color=#6ff536><b>py</b></color>") == (
        '<span style="color:#6ff536"><b>py</b></span>'
    )
    assert rich_html("<i>A</i> & <u>B</u> <s>C</s>") == "<i>A</i> &amp; <u>B</u> <s>C</s>"
    assert rich_html("<COLOR=red>x</COLOR>") == '<span style="color:red">x</span>'
    # Tags that would not fit are left out, and anything else shows as written.
    assert rich_html("<size=200%>Big</size> <3 a<b") == "Big &lt;3 a&lt;b"
    # A colour that cannot be read is not passed on to Qt.
    assert rich_html('<color="x;y:z">a</color>') == "<span>a</span>"
    assert has_tags("<i>a</i>") and not has_tags("a <3")


def test_titles_and_tags() -> None:
    record = SongRecord(Path("pack/folder/notes.chart"), disk={"charter": "<color=#f00>Me</color>"})
    assert record.charter == "Me" and record.title() == "folder"
    assert strip_tags("<b>x</b>") == "x"
    assert can_write("diff_guitar") and not can_write("bad key")
