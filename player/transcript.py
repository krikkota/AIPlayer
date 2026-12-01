"""Stable QML rows: highlight changes must not reset the list or its scroll position."""
from time import monotonic

from PySide6.QtCore import Property, QAbstractListModel, QModelIndex, Qt, QTimer, Signal


class TranscriptModel(QAbstractListModel):
    typingChanged = Signal()
    typingFrameChanged = Signal()
    RecordRole = int(Qt.UserRole) + 1

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items = []
        self._typing = {}
        self._typing_frame = 0.0
        self._typing_end = 0.0
        self._fade_at = 0.0
        self._quick_reveal = False
        self._typing_timer = QTimer(self, interval=16, timerType=Qt.PreciseTimer)
        self._typing_timer.timeout.connect(self._advance_typing)

    @Property("QVariantMap", notify=typingChanged)
    def typingRows(self):
        return self._typing

    @Property(float, notify=typingFrameChanged)
    def typingFrame(self):
        return self._typing_frame

    @Property(float, notify=typingFrameChanged)
    def typingFadeAt(self):
        return self._fade_at

    @Property(bool, notify=typingFrameChanged)
    def typingQuickReveal(self):
        return self._quick_reveal

    def _clear_typing(self):
        self._typing_timer.stop()
        if self._typing:
            self._typing = {}
            self.typingChanged.emit()

    def finish_typing(self, quick=False):
        if self._typing and not self._fade_at:
            self._quick_reveal = quick
            now = monotonic() * 1000
            self._fade_at = now if quick else max(now, self._typing_end + 120)
            self._advance_typing()
            self._typing_timer.start()

    def _advance_typing(self):
        self._typing_frame = monotonic() * 1000
        self.typingFrameChanged.emit()
        if self._fade_at and self._typing_frame >= self._fade_at + 220:
            self._clear_typing()
        elif not self._fade_at and self._typing_frame >= self._typing_end + 300:
            self._typing_timer.stop()

    def _start_typing(self, additions):
        self._typing_frame = start = monotonic() * 1000
        self._fade_at = 0.0
        self._quick_reveal = False
        total = sum(length for _, _, length in additions)
        milliseconds_per_character = min(14, 960 / total)
        self._typing = {}
        for position, (index, prefix, length) in enumerate(additions):
            end = start + length * milliseconds_per_character
            self._typing[str(index)] = {
                "prefix": prefix, "start": start, "end": end,
                "last": position == len(additions) - 1,
            }
            start = end
        self._typing_end = end
        self.typingChanged.emit()
        self.typingFrameChanged.emit()
        self._typing_timer.start()

    def roleNames(self):
        return {self.RecordRole: b"record"}

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._items)

    def data(self, index, role=Qt.DisplayRole):
        if index.isValid() and 0 <= index.row() < len(self._items) and role == self.RecordRole:
            return self._items[index.row()]
        return None

    def replace(self, rows, reset=False, animate=False):
        before = self._items
        if reset or len(rows) < len(before):
            self._clear_typing()
            self.beginResetModel()
            self._items = rows
            self.endResetModel()
            return
        changed = [i for i in range(len(before)) if before[i] != rows[i]]
        text_changed = len(rows) != len(before) or any(
            before[i]["text"] != rows[i]["text"] for i in changed
        )
        additions = []
        if animate and text_changed:
            for i in changed + list(range(len(before), len(rows))):
                prefix = before[i]["text"] if i < len(before) else ""
                text = rows[i]["text"]
                if text.startswith(prefix) and len(text) > len(prefix):
                    additions.append((i, len(prefix.encode("utf-16-le")) // 2,
                                      len(text[len(prefix):].encode("utf-16-le")) // 2))
        if len(rows) > len(before):
            self.beginInsertRows(QModelIndex(), len(before), len(rows)-1)
            self._items = rows
            self.endInsertRows()
        else:
            self._items = rows
        if changed:
            self.dataChanged.emit(self.index(changed[0]), self.index(changed[-1]), [self.RecordRole])

        if additions:
            self._start_typing(additions)
        elif text_changed:
            self._clear_typing()
