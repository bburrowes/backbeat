"""Build portable Backbeat for this computer's system: ``uv run python packaging/build.py``.

Makes ``dist/Backbeat``, a folder that runs without Python or an installer, and
``dist/Backbeat-<version>-<system>.zip`` to share. The folder holds a
``portable.txt``, so settings, backups and caches are kept in a ``data`` folder
beside the program: see ``backbeat.paths``. Delete it to use the usual places.

``--check FOLDER`` then runs the built program on a folder of songs, with
``--self-test``, and fails unless everything worked: see ``backbeat.selftest``.
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
DIST = ROOT / "dist"
SYSTEMS = {"win32": "windows", "darwin": "macos"}

README = """Backbeat {version}

Run Backbeat{suffix}. Nothing needs installing.

This copy is portable: settings, backups and caches are kept in the "data" folder
beside it, so it can be moved, or run from a USB stick. Delete portable.txt to keep
them in the usual places for your system instead.

Windows may say the program is from an unknown publisher the first time. Choose
"More info", then "Run anyway".

The licences of the software Backbeat includes are in the licenses folder.
"""


def make_icon() -> Path:
    """The program's icon for Windows, at every size Windows uses."""
    BUILD.mkdir(exist_ok=True)
    icon = BUILD / "backbeat.ico"
    picture = Image.open(ROOT / "src" / "backbeat" / "icons" / "backbeat.png").convert("RGBA")
    sizes = [(n, n) for n in (16, 20, 24, 32, 40, 48, 64, 128, 256)]
    picture.save(icon, sizes=sizes)
    return icon


def build() -> Path:
    """Run PyInstaller, and make the folder portable. Gives the folder."""
    make_icon()
    import PyInstaller.__main__

    PyInstaller.__main__.run(
        [
            str(ROOT / "packaging" / "backbeat.spec"),
            "--noconfirm",
            "--clean",
            f"--distpath={DIST}",
            f"--workpath={BUILD / 'pyinstaller'}",
        ]
    )
    folder = DIST / "Backbeat"
    version = metadata.version("backbeat")
    suffix = ".exe" if sys.platform == "win32" else ""
    (folder / "portable.txt").write_text(
        "Keep settings and data in the data folder beside Backbeat.\n", encoding="utf-8"
    )
    (folder / "README.txt").write_text(
        README.format(version=version, suffix=suffix), encoding="utf-8"
    )
    gather_licences(folder)
    return folder


LICENCE_NAME = re.compile(r"(LICEN[CS]E|COPYING|NOTICE)", re.IGNORECASE)
LICENCES_README = """Licences of the software included in Backbeat

backbeat/LICENSE: Backbeat itself, under the MIT License. Its icons are not covered: the
difficulty icons are from Clone Hero and belong to Clone Hero's makers, and the bass
drum icon is by Magnific.

Each other folder holds the licence files that came with one library. Also here:

- LGPL-3.0.txt and GPL-3.0.txt: Qt and PySide6 (pyside6_essentials, shiboken6) are used
  under the LGPL-3.0, which is written as additions to the GPL-3.0. Their own package
  only includes Qt's commercial licence text. Qt is kept as separate libraries in the
  _internal folder, so it can be replaced with another build, as the LGPL requires.
- libsndfile-COPYING.txt: libsndfile, used by soundfile to read audio, under the
  LGPL-2.1. It is _internal/_soundfile_data/libsndfile_x64.dll, which can be replaced.
- PortAudio-LICENSE.txt: PortAudio, used by sounddevice to play audio.
- Python-LICENSE.txt: Python itself.
- chartography/THIRD_PARTY_NOTICES.md: scan-chart, whose checks chartography ports, and
  profanity-list, the list of slurs it includes, masked.
"""


def gather_licences(folder: Path) -> None:
    """Put every licence beside the program, in a ``licenses`` folder, with an index."""
    licences = folder / "licenses"
    shutil.rmtree(licences, ignore_errors=True)
    licences.mkdir()
    for info in sorted((folder / "_internal").glob("*.dist-info")):
        name = info.name.split("-")[0]
        for file in info.rglob("*"):
            if file.is_file() and LICENCE_NAME.search(file.name):
                # Kept where they were: numpy has several files of one name, one per part.
                relative = file.relative_to(info)
                if relative.parts[0] == "licenses":
                    relative = relative.relative_to("licenses")
                target = licences / name / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(file, target)
    # Editable installs, as Backbeat always is when built from here, and chartography
    # can be, have no licence files in their metadata: take them from the source.
    from chartography import __file__ as chartography_package

    sources = {
        "backbeat": (ROOT, ("LICENSE",)),
        "chartography": (
            Path(chartography_package).resolve().parent.parent.parent,  # src/chartography/..
            ("LICENSE", "THIRD_PARTY_NOTICES.md"),
        ),
    }
    for name, (source, names) in sources.items():
        if (licences / name).is_dir():
            continue
        for file in names:
            if (source / file).is_file():
                (licences / name).mkdir(exist_ok=True)
                shutil.copyfile(source / file, licences / name / file)
    for file in (ROOT / "packaging" / "licenses").iterdir():
        shutil.copyfile(file, licences / file.name)
    sndfile = folder / "_internal" / "_soundfile_data" / "COPYING"
    if sndfile.is_file():
        shutil.copyfile(sndfile, licences / "libsndfile-COPYING.txt")
    python = Path(sys.base_prefix) / "LICENSE.txt"
    if python.is_file():
        shutil.copyfile(python, licences / "Python-LICENSE.txt")
    (licences / "README.txt").write_text(LICENCES_README, encoding="utf-8")


def package(folder: Path) -> Path:
    """Zip the folder to share. Its own data folder, if a check made one, is left out."""
    system = SYSTEMS.get(sys.platform, sys.platform)
    name = f"Backbeat-{metadata.version('backbeat')}-{system}-{platform.machine().lower()}"
    archive = DIST / f"{name}.zip"
    archive.unlink(missing_ok=True)
    data = folder / "data"
    held = data.rename(BUILD / "data-held") if data.exists() else None
    try:
        shutil.make_archive(str(DIST / name), "zip", DIST, folder.name)
    finally:
        if held is not None:
            held.rename(data)
    return archive


def check(folder: Path, songs: Path) -> dict[str, object]:
    """Run the built program's self-test on a folder of songs."""
    program = folder / ("Backbeat.exe" if sys.platform == "win32" else "Backbeat")
    report = BUILD / "self-test.json"
    report.unlink(missing_ok=True)
    shutil.rmtree(folder / "data", ignore_errors=True)  # Start as a new copy would.
    subprocess.run([str(program), "--self-test", str(songs), str(report)], timeout=300)
    result: dict[str, object] = json.loads(report.read_text(encoding="utf-8"))
    shutil.rmtree(folder / "data", ignore_errors=True)  # Leave the folder as built.
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", type=Path, help="a folder of songs to test the build on")
    options = parser.parse_args()
    folder = build()
    if options.check is not None:
        result = check(folder, options.check)
        print(json.dumps(result, indent=1))
        if not result.get("ok"):
            print("The self-test failed: not packaged.", file=sys.stderr)
            return 1
    archive = package(folder)
    size = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
    zipped = archive.stat().st_size / 1e6
    print(f"Built {folder} ({size / 1e6:.0f} MB) and {archive} ({zipped:.0f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
