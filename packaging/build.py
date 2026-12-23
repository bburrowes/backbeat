"""Build portable Backbeat for this computer's system: ``uv run python packaging/build.py``.

Makes ``dist/Backbeat``, a folder that runs without Python or an installer, and
``dist/Backbeat-<version>-<system>.zip`` to share. The folder holds a
``portable.txt``, so settings, backups and caches are kept in a ``data`` folder
beside the program: see ``backbeat.paths``. Delete it to use the usual places.

It is built and tested in ``build/dist/Backbeat`` first, and zipped from there, so
the zip never holds anyone's data. Only then is the program in ``dist/Backbeat``
replaced. Its ``data`` folder is never touched, so a copy run from there keeps its
settings and backups.

``--check FOLDER`` runs the built program on a folder of songs, with
``--self-test``, before anything is zipped or replaced, and stops unless everything
worked: see ``backbeat.selftest``.
"""

from __future__ import annotations

import argparse
import json
import os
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
STAGE = BUILD / "dist"  # Built and tested here, away from any data in DIST.
KEEP = "data"  # In DIST/Backbeat: the settings and backups of a copy run from there.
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
    """Run PyInstaller in ``STAGE``, and make the folder portable. Gives the folder."""
    make_icon()
    import PyInstaller.__main__

    PyInstaller.__main__.run(
        [
            str(ROOT / "packaging" / "backbeat.spec"),
            "--noconfirm",
            "--clean",
            f"--distpath={STAGE}",
            f"--workpath={BUILD / 'pyinstaller'}",
        ]
    )
    folder = STAGE / "Backbeat"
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
    """Zip the built folder to share. It is only ever the one in ``STAGE``."""
    if folder.parent != STAGE:
        raise SystemExit(f"Only a fresh build in {STAGE} is zipped, never a copy in use.")
    if (folder / KEEP).exists():
        raise SystemExit(f"{folder / KEEP} exists, and must not be shared: not packaged.")
    system = SYSTEMS.get(sys.platform, sys.platform)
    name = f"Backbeat-{metadata.version('backbeat')}-{system}-{platform.machine().lower()}"
    archive = DIST / f"{name}.zip"
    DIST.mkdir(exist_ok=True)
    archive.unlink(missing_ok=True)
    shutil.make_archive(str(DIST / name), "zip", STAGE, folder.name)
    return archive


def check(folder: Path, songs: Path) -> dict[str, object]:
    """Run the built program's self-test on a folder of songs, in ``STAGE`` only."""
    if folder.parent != STAGE:  # It deletes the data folder, so never on a copy in use.
        raise SystemExit(f"The self-test only runs on a fresh build in {STAGE}.")
    program = folder / ("Backbeat.exe" if sys.platform == "win32" else "Backbeat")
    report = BUILD / "self-test.json"
    report.unlink(missing_ok=True)
    shutil.rmtree(folder / KEEP, ignore_errors=True)  # Start as a new copy would.
    subprocess.run([str(program), "--self-test", str(songs), str(report)], timeout=300)
    result: dict[str, object] = json.loads(report.read_text(encoding="utf-8"))
    shutil.rmtree(folder / KEEP, ignore_errors=True)  # Leave the folder as built.
    return result


def _long(path: Path) -> str:
    """A path Windows accepts past 260 characters."""
    text = str(path.resolve())
    return "\\\\?\\" + text if sys.platform == "win32" and not text.startswith("\\\\") else text


def install(built: Path) -> Path:
    """Put the new program in ``DIST/Backbeat``, keeping its ``data`` folder.

    Everything else there is replaced. If Backbeat is running from there, its
    files cannot be replaced, so nothing is changed and the build stops.
    """
    target = DIST / "Backbeat"
    target.mkdir(parents=True, exist_ok=True)
    internal = target / "_internal"
    if internal.exists():
        # Windows will not rename a folder whose files are in use: a test that
        # changes nothing if it fails.
        moved = target / "_internal.old"
        try:
            os.rename(_long(internal), _long(moved))
        except OSError:
            raise SystemExit(
                f"Backbeat is running from {target}: close it and build again. "
                f"Nothing there was changed. The new build is in {built}."
            ) from None
    for item in list(target.iterdir()):
        if item.name == KEEP:
            continue
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(_long(item))
        else:
            os.remove(_long(item))
    for item in built.iterdir():
        if item.name == KEEP:
            continue
        if item.is_dir():
            shutil.copytree(item, target / item.name)
        else:
            shutil.copy2(item, target / item.name)
    return target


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
    target = install(folder)
    zipped = archive.stat().st_size / 1e6
    print(f"Built {target} ({size / 1e6:.0f} MB) and {archive} ({zipped:.0f} MB)")
    if (target / KEEP).exists():
        print(f"Kept {target / KEEP}: its settings and backups are as they were.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
