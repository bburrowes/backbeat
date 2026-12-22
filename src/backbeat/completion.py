"""Suggesting field names after ``=``, for copying one field into another."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from PySide6.QtCore import QEvent, QModelIndex, QObject, QPersistentModelIndex, Qt
from PySide6.QtGui import QKeyEvent, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QAbstractItemView, QApplication, QCompleter, QLineEdit

from backbeat.fields import BY_KEY, FIELDS, label
from backbeat.songs import referenced_key

KEY_ROLE = Qt.ItemDataRole.UserRole + 1
_NOTHING = "\x00"  # A prefix that matches no field, to keep the list closed.


def field_keys(*extra: Iterable[str], leave_out: str | None = None) -> list[str]:
    """Every known field, then any others given, without ``leave_out``.

    >>> keys = field_keys(["zz_custom", "name"], leave_out="year")
    >>> keys[:2], keys[-1], "year" in keys
    (['name', 'artist'], 'zz_custom', False)
    """
    found = dict.fromkeys(field.key for field in FIELDS)
    for keys in extra:
        found.update(dict.fromkeys(sorted(key for key in keys if key not in BY_KEY)))
    found.pop(leave_out or "", None)
    return list(found)


class FieldCompleter(QCompleter):
    """A list of field names that opens when ``=`` is typed, and narrows as letters follow.

    Up and down move through it. Tab puts the chosen name in, after the ``=``;
    Enter does too, and then applies the value; Escape closes it. The first
    suggestion is always chosen, so Tab completes the best match at once.

    Args:
        edit: The text box to suggest names in.
        keys: Gives the fields to suggest, read each time ``=`` is typed, since
            the songs shown can change.
    """

    def __init__(self, edit: QLineEdit, keys: Callable[[], Iterable[str]]) -> None:
        self.fields = QStandardItemModel()
        super().__init__(self.fields, edit)
        self.fields.setParent(self)
        self._keys = keys
        self._putting_in = False
        self.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.setFilterMode(Qt.MatchFlag.MatchContains)
        self.setCompletionRole(KEY_ROLE)
        self.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.setMaxVisibleItems(12)
        # Watching the box, but not its completer: a text box changes its text to
        # whichever suggestion is chosen, which would stop the list narrowing.
        self.setWidget(edit)
        edit.textEdited.connect(self._edited)
        self.suggestions().installEventFilter(self)
        self.suggestions().clicked.connect(self.put_in)
        self.refresh()

    def refresh(self) -> None:
        """Read the fields to suggest again."""
        self.fields.clear()
        for key in self._keys():
            name = label(key)
            item = QStandardItem(key if name == key else f"{key}    {name}")
            item.setData(key, KEY_ROLE)
            item.setToolTip(f"Copy each song's own {name}")
            self.fields.appendRow(item)

    def splitPath(self, path: str) -> list[str]:  # noqa: N802 - Qt's name.
        """Only the part after ``=`` is matched, and only for a single ``=``."""
        if path.startswith("=") and not path.startswith("=="):
            rest = path[1:].strip()
            if rest == "" or referenced_key("=" + rest) is not None:
                return [rest]
        return [_NOTHING]

    def pathFromIndex(self, index: QModelIndex | QPersistentModelIndex) -> str:  # noqa: N802 - Qt's name.
        """The text a suggestion puts in the box."""
        return "=" + str(index.data(KEY_ROLE))

    def _edited(self, text: str) -> None:
        popup = self.suggestions()
        if self._putting_in:
            return
        if self.splitPath(text) == [_NOTHING]:
            popup.hide()
            return
        if text.strip() == "=":  # Starting again: the songs shown may have changed.
            self.refresh()
        self.setCompletionPrefix(text)
        if not self.completionCount():
            popup.hide()
            return
        self.complete()
        # The best match is chosen, so Tab completes it at once.
        popup.setCurrentIndex(self.completionModel().index(0, 0))

    def suggestions(self) -> QAbstractItemView:
        """The list of suggestions."""
        popup = self.popup()
        assert popup is not None  # QCompleter always makes one.
        return popup

    def accept(self) -> bool:
        """Put the chosen name in the box, as Tab does. Gives whether there was one."""
        popup = self.suggestions()
        index = popup.currentIndex() if popup.isVisible() else QModelIndex()
        if not index.isValid():
            return False
        self.put_in(index)
        return True

    def put_in(self, index: QModelIndex | QPersistentModelIndex) -> None:
        """Put a suggestion in the box, in place of what was typed."""
        edit = self.widget()
        assert isinstance(edit, QLineEdit)
        self.suggestions().hide()
        # Typed in, rather than set, so the box knows it was edited. That counts as
        # typing, which must not open the list again.
        self._putting_in = True
        try:
            edit.selectAll()
            edit.insert(self.pathFromIndex(index))
        finally:
            self._putting_in = False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt's name.
        if (
            watched is self.suggestions()
            and event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
        ):
            if event.key() == Qt.Key.Key_Tab and self.accept():
                return True  # Tab chose a name; it does not move to the next box.
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.accept():
                # Enter chooses the name and then applies it, as Enter does in the box.
                edit = self.widget()
                press = QKeyEvent(QEvent.Type.KeyPress, event.key(), event.modifiers())
                QApplication.sendEvent(edit, press)
                return True
        return super().eventFilter(watched, event)
