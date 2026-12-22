# PyInstaller build of portable Backbeat. Run packaging/build.py rather than this.
# One folder, not one file: it starts faster, and so do its worker processes.

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

root = Path(SPECPATH).parent  # noqa: F821 - PyInstaller defines SPECPATH.
icon = root / "build" / "backbeat.ico"  # Made by build.py from the app's icon.

analysis = Analysis(  # noqa: F821
    [str(root / "src" / "backbeat" / "__main__.py")],
    pathex=[str(root / "src")],
    # The difficulty icons and the app's icon, found beside the code.
    datas=collect_data_files("backbeat")
    + collect_data_files("chartography")
    # Each library's metadata, which holds its licence files: build.py gathers them.
    + [
        item
        for name in (
            "backbeat",
            "chartography",
            "pyside6-essentials",
            "shiboken6",
            "numpy",
            "soundfile",
            "sounddevice",
            "cffi",
            "pycparser",
            "pillow",
        )
        for item in copy_metadata(name)
    ],
    # Work runs in other processes, which import these by name.
    hiddenimports=collect_submodules("backbeat") + collect_submodules("chartography"),
    excludes=[
        "tkinter",
        "unittest",
        "pydoc",
        "PyInstaller",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtQuickWidgets",
        "PySide6.QtNetwork",
        "PySide6.QtSql",
        "PySide6.QtTest",
        "PySide6.QtDesigner",
        "PySide6.QtUiTools",
        "PySide6.QtHelp",
        "PySide6.QtOpenGL",
        "PySide6.QtOpenGLWidgets",
        "PySide6.QtPdf",
        "PySide6.QtPdfWidgets",
        # Pictures are PNG or JPEG. Pillow skips plugins it cannot load.
        "PIL.AvifImagePlugin",
        "PIL._avif",
    ],
    noarchive=False,
)
# Qt's software OpenGL, a fallback for 3D. Backbeat draws plain widgets: 20 MB saved.
analysis.binaries = [b for b in analysis.binaries if Path(b[0]).name != "opengl32sw.dll"]
pyz = PYZ(analysis.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="Backbeat",
    icon=str(icon),
    console=False,  # A window, with no console beside it.
    upx=False,  # Packed files trip antivirus programs more often.
)
COLLECT(  # noqa: F821
    exe,
    analysis.binaries,
    analysis.datas,
    name="Backbeat",
    upx=False,
)
