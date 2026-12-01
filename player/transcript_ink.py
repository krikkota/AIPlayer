"""Paint the newest transcript glyphs and their short-lived trail."""
from bisect import bisect_right

from PySide6.QtCore import Property, QPointF, QRectF, Qt, QTextBoundaryFinder, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QRadialGradient, QTextLayout, QTextOption
from PySide6.QtQml import QmlElement
from PySide6.QtQuick import QQuickPaintedItem

QML_IMPORT_NAME = "AIPlayer.Transcript"
QML_IMPORT_MAJOR_VERSION = 1


def ease(value):
    value = max(0, min(1, value))
    return value * value * (3 - 2 * value)


@QmlElement
class TranscriptInk(QQuickPaintedItem):
    textChanged = Signal()
    frameChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._text = ""
        self._frame = {}
        self._layout = None
        self._layout_width = 0
        self._boundaries = [0]
        self.setAntialiasing(True)

    @Property(str, notify=textChanged)
    def text(self):
        return self._text

    @text.setter
    def text(self, value):
        if value == self._text:
            return
        self._text = value
        finder = QTextBoundaryFinder(QTextBoundaryFinder.Grapheme, value)
        self._boundaries = [0]
        while (position := finder.toNextBoundary()) > 0:
            self._boundaries.append(position)
        self._layout = None
        self.textChanged.emit()
        self.update()

    @Property("QVariantMap", notify=frameChanged)
    def frame(self):
        return self._frame

    @frame.setter
    def frame(self, value):
        self._frame = value
        self.frameChanged.emit()
        self.update()

    def _reflow(self, width):
        self._layout_width = width
        font = QFont("Onest")
        font.setPixelSize(14)
        self._layout = layout = QTextLayout(self._text, font)
        option = QTextOption()
        option.setWrapMode(QTextOption.WordWrap)
        layout.setTextOption(option)
        layout.beginLayout()
        height = 0.0
        while (line := layout.createLine()).isValid():
            line.setLineWidth(width)
            line.setPosition(QPointF(0, height))
            height += line.height() * 1.38
        layout.endLayout()

    def paint(self, painter):
        width = self.width()
        if not self._text or not self._frame or width <= 0:
            return
        if self._layout is None or width != self._layout_width:
            self._reflow(width)
        frame = self._frame
        prefix = frame["prefix"]
        elapsed = frame["elapsed"]
        duration = frame["duration"]
        caret_alpha = frame["caret"]
        bounds = self._boundaries
        first = bisect_right(bounds, prefix) - 1
        length = len(bounds) - 1 - first
        if length <= 0:
            return
        step = duration / length
        position = max(0, min(length, elapsed / step))
        visible = first + int(position)
        trail_decay = min(260, max(75, step * 11))
        settled = min(visible, first + max(0, int((elapsed - trail_decay - 35) / step)))
        cursor = None

        for number in range(self._layout.lineCount()):
            line = self._layout.lineAt(number)
            start = line.textStart()
            end = start + line.textLength()
            if start > bounds[visible]:
                break
            y = line.position().y()
            painter.setPen(QColor("#eeeef0"))
            if bounds[settled] >= end:
                line.draw(painter, QPointF())
            elif bounds[settled] > start:
                x = line.cursorToX(bounds[settled])[0]
                painter.save()
                painter.setClipRect(QRectF(0, y, x + .05, line.height() + 1))
                line.draw(painter, QPointF())
                painter.restore()

            glyphs = []
            for index in range(max(settled, bisect_right(bounds, start) - 1), visible):
                if bounds[index] >= end:
                    break
                age = max(0.0, elapsed - (index + 1 - first) * step)
                visibility = .27 + .73 * ease(age / 46)
                strength = ease(age / 45) * (1 - ease((age - 33) / trail_decay))
                glyphs.append((bounds[index], bounds[index + 1], visibility, strength))
            if glyphs:
                self.draw_trail(painter, line, glyphs)

            if start <= bounds[visible] <= end:
                x = line.cursorToX(bounds[visible])[0]
                if visible + 1 < len(bounds) and bounds[visible + 1] <= end:
                    x += (line.cursorToX(bounds[visible + 1])[0] - x) * (position % 1)
                alpha = caret_alpha
                if number > 0 and start == bounds[visible]:
                    alpha *= ease(position % 1)
                if number + 1 < self._layout.lineCount() and visible + 1 < len(bounds) and end == bounds[visible + 1]:
                    alpha *= ease(1 - position % 1)
                cursor = x, y, line.height(), alpha
        if cursor is not None and cursor[-1] > 0:
            self.draw_caret(painter, *cursor)

    def draw_trail(self, painter, line, glyphs):
        painter.save()
        for start, end, visibility, strength in glyphs:
            runs = line.glyphRuns(start, end - start)
            tint = QColor(
                round(184 - 81 * strength),
                round(143 + 75 * strength),
                255,
            )
            if strength > .01:
                for distance, opacity in ((3.4, .105), (1.65, .16)):
                    halo = QColor(tint)
                    halo.setAlphaF(opacity * strength * visibility)
                    painter.setPen(halo)
                    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-.7, -.7), (.7, .7)):
                        for run in runs:
                            painter.drawGlyphRun(QPointF(dx * distance, dy * distance), run)
            ink = QColor(
                round(238 - 72 * strength),
                round(238 - 15 * strength),
                round(240 + 15 * strength),
            )
            ink.setAlphaF(visibility)
            painter.setPen(ink)
            for run in runs:
                painter.drawGlyphRun(QPointF(), run)
        painter.restore()

    def draw_caret(self, painter, text_x, line_y, line_height, alpha):
        x = min(self.width() - 3, text_x + 2.0)
        top = line_y + max(0.0, (line_height - 15) / 2)
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        for y, color in ((top + 3.5, QColor("#e1acff")), (top + 12.5, QColor("#62ccff"))):
            halo = QRadialGradient(QPointF(x, y), 6.5)
            for position, strength in ((0.0, .30), (.44, .14), (1.0, 0.0)):
                stop = QColor(color)
                stop.setAlphaF(strength * alpha)
                halo.setColorAt(position, stop)
            painter.setBrush(halo)
            painter.drawEllipse(QPointF(x, y), 6.5, 6.5)
        body = QLinearGradient(x, top, x, top + 15)
        for position, color in ((0.0, "#eac0ff"), (.45, "#fff7fa"), (.66, "#e1f1ff"), (1.0, "#81d9ff")):
            stop = QColor(color)
            stop.setAlphaF(alpha)
            body.setColorAt(position, stop)
        painter.setBrush(body)
        painter.drawRoundedRect(QRectF(x - 1, top, 2.0, 15), 1, 1)
        painter.restore()
