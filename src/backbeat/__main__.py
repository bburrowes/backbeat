"""Start Backbeat: ``uv run backbeat [folder]`` or ``python -m backbeat [folder]``."""

from __future__ import annotations

import multiprocessing
import sys
from pathlib import Path


def main() -> int:
    """Open the window, and the folder given or the last one used."""
    multiprocessing.freeze_support()
    from PySide6.QtWidgets import QApplication

    from backbeat.window import MainWindow, app_icon

    if sys.platform == "win32":
        import ctypes

        # Without its own ID, the taskbar groups Backbeat with Python and shows Python's icon.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Backbeat.Backbeat")
    app = QApplication(sys.argv)
    app.setApplicationName("Backbeat")
    app.setOrganizationName("Backbeat")
    app.setWindowIcon(app_icon())
    window = MainWindow()
    window.show()
    arguments = [argument for argument in sys.argv[1:] if not argument.startswith("-")]
    folder = (
        Path(arguments[0]) if arguments else Path(str(window.settings.value("library/folder", "")))
    )
    if str(folder) not in ("", ".") and folder.is_dir():
        window.open_folder(folder)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
