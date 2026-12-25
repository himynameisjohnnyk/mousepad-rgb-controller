"""Reusable widgets: cards, the mouse pad preview, colour picker and colour list."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (QBrush, QColor, QLinearGradient, QPainter, QPainterPath, QPen,
                           QRadialGradient)
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider,
                               QVBoxLayout, QWidget)

import theme

RGB = tuple[int, int, int]


def qcolor(rgb: RGB) -> QColor:
    return QColor(rgb[0], rgb[1], rgb[2])


def to_rgb(color: QColor) -> RGB:
    return (color.red(), color.green(), color.blue())


def to_hex(rgb: RGB) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)


class Card(QFrame):
    def __init__(self, title: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(18, 16, 18, 16)
        self.body.setSpacing(10)
        if title:
            label = QLabel(title.upper())
            label.setObjectName("CardTitle")
            self.body.addWidget(label)

    def add(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self.body.addWidget(widget, stretch)
        return widget


def label(text: str = "", name: str = "", wrap: bool = True) -> QLabel:
    lab = QLabel(text)
    if name:
        lab.setObjectName(name)
    lab.setWordWrap(wrap)
    lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lab


def restyle(widget: QWidget, name: str) -> None:
    """Change a widget's style class and make Qt re-apply the stylesheet."""
    if widget.objectName() != name:
        widget.setObjectName(name)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


class Swatch(QPushButton):
    def __init__(self, rgb: RGB = (0, 0, 0), size: int = 30, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rgb = rgb
        self._selected = False
        self._apply()

    def set_color(self, rgb: RGB) -> None:
        self._rgb = rgb
        self._apply()

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self._apply()

    def color(self) -> RGB:
        return self._rgb

    def _apply(self) -> None:
        border = "#FFFFFF" if self._selected else theme.BORDER
        width = 2 if self._selected else 1
        self.setStyleSheet(f"QPushButton {{ background: {to_hex(self._rgb)}; border: {width}px solid {border};"
                           f" border-radius: {self.width() // 4}px; padding: 0; }}")


class LabeledSlider(QWidget):
    valueChanged = Signal(int)

    def __init__(self, title: str, minimum: int, maximum: int, suffix: str = "",
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._suffix = suffix
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        row = QHBoxLayout()
        self._title = QLabel(title)
        self._value = QLabel("")
        self._value.setObjectName("Muted")
        row.addWidget(self._title)
        row.addStretch(1)
        row.addWidget(self._value)
        layout.addLayout(row)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(minimum, maximum)
        self.slider.setMinimumHeight(24)
        self.slider.valueChanged.connect(self._changed)
        layout.addWidget(self.slider)
        self._changed(self.slider.value())

    def _changed(self, value: int) -> None:
        self._value.setText(f"{value}{self._suffix}")
        self.valueChanged.emit(value)

    def set_value(self, value: int) -> None:
        if self.slider.value() != value:
            self.slider.blockSignals(True)
            self.slider.setValue(value)
            self.slider.blockSignals(False)
            self._value.setText(f"{value}{self._suffix}")

    def value(self) -> int:
        return self.slider.value()


class PadPreview(QWidget):
    """Draws a mouse pad whose lit edge follows the given colours, one per zone.

    It shows what the app is rendering.  Whether real LEDs follow is reported
    separately; `set_note` puts that fact on the picture itself.
    """

    zoneClicked = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(360, 190)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._frame: list[RGB] = [(0, 170, 255)]
        self._note = ""
        self._selected: int | None = None
        self._pickable = False
        self._path = QPainterPath()

    def set_frame(self, frame: list[RGB]) -> None:
        if frame and frame != self._frame:
            self._frame = list(frame)
            self.update()

    def set_note(self, note: str) -> None:
        if note != self._note:
            self._note = note
            self.update()

    def set_pickable(self, pickable: bool, selected: int | None = None) -> None:
        self._pickable = pickable
        self._selected = selected if pickable else None
        self.setCursor(Qt.CursorShape.PointingHandCursor if pickable else Qt.CursorShape.ArrowCursor)
        self.update()

    def _pad_rect(self) -> QRectF:
        margin = 26
        w, h = self.width() - 2 * margin, self.height() - 2 * margin
        ratio = 2.5                                   # extended mouse pads are wide
        if w / max(h, 1) > ratio:
            w = h * ratio
        else:
            h = w / ratio
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self._pad_rect()
        radius = min(rect.height() * 0.11, 26)
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        self._path = path
        zones = len(self._frame)

        # Soft light spilling onto the desk.
        avg = [sum(c[i] for c in self._frame) // zones for i in range(3)]
        halo = QRadialGradient(rect.center(), rect.width() * 0.62)
        halo.setColorAt(0.0, QColor(avg[0], avg[1], avg[2], 60))
        halo.setColorAt(1.0, QColor(avg[0], avg[1], avg[2], 0))
        p.fillRect(self.rect(), QBrush(halo))

        surface = QLinearGradient(rect.topLeft(), rect.bottomRight())
        surface.setColorAt(0.0, QColor("#1B202B"))
        surface.setColorAt(1.0, QColor("#0F1219"))
        p.fillPath(path, QBrush(surface))

        # The lit edge: each zone owns an equal stretch of the border.
        steps = max(zones, 1)
        sub = max(1, 240 // steps)
        for width, alpha in ((20, 38), (11, 95), (4, 255)):
            for zone in range(steps):
                r, g, b = self._frame[zone]
                pen = QPen(QColor(r, g, b, alpha), width)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap if steps == 1 else Qt.PenCapStyle.FlatCap)
                p.setPen(pen)
                start, end = zone / steps, (zone + 1) / steps
                seg = QPainterPath()
                seg.moveTo(path.pointAtPercent(start))
                for i in range(1, sub + 1):
                    seg.lineTo(path.pointAtPercent(min(1.0, start + (end - start) * i / sub)))
                p.drawPath(seg)

        if self._pickable and self._selected is not None and 0 <= self._selected < steps:
            centre = path.pointAtPercent((self._selected + 0.5) / steps)
            p.setPen(QPen(QColor("#FFFFFF"), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(centre, 9, 9)

        if self._note:
            p.setPen(QColor(theme.MUTED))
            font = p.font()
            font.setPointSizeF(9)
            font.setBold(True)
            p.setFont(font)
            p.drawText(rect.adjusted(0, 0, 0, -12), Qt.AlignmentFlag.AlignHCenter
                       | Qt.AlignmentFlag.AlignBottom, self._note)
        p.end()

    def mousePressEvent(self, event) -> None:
        if not self._pickable or len(self._frame) < 2:
            return
        pos = event.position()
        best, best_d = 0, float("inf")
        steps = len(self._frame)
        for zone in range(steps):
            c = self._path.pointAtPercent((zone + 0.5) / steps)
            d = (c.x() - pos.x()) ** 2 + (c.y() - pos.y()) ** 2
            if d < best_d:
                best, best_d = zone, d
        self._selected = best
        self.update()
        self.zoneClicked.emit(best)


class _SvSquare(QWidget):
    changed = Signal(float, float)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(190, 150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.hue, self.sat, self.val = 0.55, 1.0, 1.0
        self.setCursor(Qt.CursorShape.CrossCursor)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self._area()
        clip = QPainterPath()
        clip.addRoundedRect(r, 8, 8)
        p.setClipPath(clip)
        p.fillRect(r, QColor.fromHsvF(self.hue, 1.0, 1.0))
        white = QLinearGradient(r.topLeft(), r.topRight())
        white.setColorAt(0, QColor(255, 255, 255, 255))
        white.setColorAt(1, QColor(255, 255, 255, 0))
        p.fillRect(r, white)
        black = QLinearGradient(r.topLeft(), r.bottomLeft())
        black.setColorAt(0, QColor(0, 0, 0, 0))
        black.setColorAt(1, QColor(0, 0, 0, 255))
        p.fillRect(r, black)
        p.setClipping(False)
        centre = QPointF(r.left() + self.sat * r.width(), r.top() + (1 - self.val) * r.height())
        p.setPen(QPen(QColor("#000000"), 3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(centre, 7, 7)
        p.setPen(QPen(QColor("#FFFFFF"), 2))
        p.drawEllipse(centre, 7, 7)
        p.end()

    def _area(self) -> QRectF:
        return QRectF(self.rect()).adjusted(8, 8, -8, -8)

    def _pick(self, pos) -> None:
        r = self._area()
        self.sat = max(0.0, min(1.0, (pos.x() - r.left()) / r.width()))
        self.val = max(0.0, min(1.0, 1 - (pos.y() - r.top()) / r.height()))
        self.update()
        self.changed.emit(self.sat, self.val)

    def mousePressEvent(self, event) -> None:
        self._pick(event.position())

    def mouseMoveEvent(self, event) -> None:
        self._pick(event.position())


class _HueBar(QWidget):
    changed = Signal(float)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedHeight(22)
        self.hue = 0.55
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(8, 4, -8, -4)
        grad = QLinearGradient(r.topLeft(), r.topRight())
        for i in range(7):
            grad.setColorAt(i / 6, QColor.fromHsvF(min(i / 6, 0.999), 1.0, 1.0))
        clip = QPainterPath()
        clip.addRoundedRect(r, 6, 6)
        p.fillPath(clip, grad)
        x = r.left() + self.hue * r.width()
        p.setPen(QPen(QColor("#000000"), 3))
        p.setBrush(QColor.fromHsvF(min(self.hue, 0.999), 1.0, 1.0))
        p.drawEllipse(QPointF(x, self.height() / 2), 8, 8)
        p.setPen(QPen(QColor("#FFFFFF"), 2))
        p.drawEllipse(QPointF(x, self.height() / 2), 8, 8)
        p.end()

    def _pick(self, pos) -> None:
        self.hue = max(0.0, min(0.999, (pos.x() - 8) / max(1, self.width() - 16)))
        self.update()
        self.changed.emit(self.hue)

    def mousePressEvent(self, event) -> None:
        self._pick(event.position())

    def mouseMoveEvent(self, event) -> None:
        self._pick(event.position())


class ColorPicker(QWidget):
    """Hue bar plus saturation/brightness square: every 24-bit colour is reachable."""

    colorChanged = Signal(tuple)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.square = _SvSquare()
        self.bar = _HueBar()
        layout.addWidget(self.square, 1)
        layout.addWidget(self.bar)
        self.square.changed.connect(lambda *_: self._emit())
        self.bar.changed.connect(self._hue_changed)

    def _hue_changed(self, hue: float) -> None:
        self.square.hue = hue
        self.square.update()
        self._emit()

    def color(self) -> RGB:
        c = QColor.fromHsvF(self.square.hue, self.square.sat, self.square.val)
        return to_rgb(c)

    def _emit(self) -> None:
        self.colorChanged.emit(self.color())

    def set_color(self, rgb: RGB) -> None:
        if rgb == self.color():
            return
        c = qcolor(rgb)
        h, s, v, _ = c.getHsvF()
        if h >= 0:                       # greys have no hue; keep the current one
            self.square.hue = self.bar.hue = min(h, 0.999)
        self.square.sat, self.square.val = s, v
        self.square.update()
        self.bar.update()


class GradientBar(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedHeight(16)
        self._colors: list[RGB] = []

    def set_colors(self, colors: list[RGB]) -> None:
        self._colors = list(colors)
        self.update()

    def paintEvent(self, _event) -> None:
        if not self._colors:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0, 1, 0, -1)
        grad = QLinearGradient(r.topLeft(), r.topRight())
        n = len(self._colors)
        for i, c in enumerate(self._colors):
            grad.setColorAt(i / (n - 1) if n > 1 else 0, qcolor(c))
        clip = QPainterPath()
        clip.addRoundedRect(r, 6, 6)
        p.fillPath(clip, grad)
        p.end()


class ColorList(QWidget):
    """An ordered list of colours (gradient stops / sequence steps)."""

    changed = Signal(list)
    selected = Signal(int)

    MAX = 8

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._colors: list[RGB] = []
        self._index = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.bar = GradientBar()
        layout.addWidget(self.bar)
        self._row = QHBoxLayout()
        self._row.setSpacing(6)
        layout.addLayout(self._row)
        self._swatches: list[Swatch] = []
        self._add = QPushButton("+")
        self._add.setFixedSize(30, 30)
        self._add.setToolTip("Add a colour")
        self._add.clicked.connect(self._add_color)
        self._remove = QPushButton("−")
        self._remove.setFixedSize(30, 30)
        self._remove.setToolTip("Remove the selected colour")
        self._remove.clicked.connect(self._remove_color)

    def colors(self) -> list[RGB]:
        return list(self._colors)

    def index(self) -> int:
        return self._index

    def set_colors(self, colors: list[RGB]) -> None:
        colors = list(colors)[:self.MAX] or [(255, 255, 255)]
        if colors == self._colors:
            return
        self._colors = colors
        self._index = min(self._index, len(colors) - 1)
        self._rebuild()

    def set_current_color(self, rgb: RGB) -> None:
        if self._colors and self._colors[self._index] != rgb:
            self._colors[self._index] = rgb
            self._swatches[self._index].set_color(rgb)
            self.bar.set_colors(self._colors)
            self.changed.emit(self.colors())

    def _rebuild(self) -> None:
        while self._row.count():
            item = self._row.takeAt(0)
            w = item.widget()
            if w is not None and w not in (self._add, self._remove):
                w.deleteLater()
        self._swatches = []
        for i, c in enumerate(self._colors):
            sw = Swatch(c)
            sw.set_selected(i == self._index)
            sw.clicked.connect(lambda _=False, i=i: self._select(i))
            self._row.addWidget(sw)
            self._swatches.append(sw)
        self._row.addWidget(self._add)
        self._row.addWidget(self._remove)
        self._row.addStretch(1)
        self._add.setEnabled(len(self._colors) < self.MAX)
        self._remove.setEnabled(len(self._colors) > 1)
        self.bar.set_colors(self._colors)

    def _select(self, index: int) -> None:
        self._index = index
        for i, sw in enumerate(self._swatches):
            sw.set_selected(i == index)
        self.selected.emit(index)

    def _add_color(self) -> None:
        self._colors.append(self._colors[-1])
        self._index = len(self._colors) - 1
        self._rebuild()
        self.changed.emit(self.colors())
        self.selected.emit(self._index)

    def _remove_color(self) -> None:
        if len(self._colors) > 1:
            del self._colors[self._index]
            self._index = min(self._index, len(self._colors) - 1)
            self._rebuild()
            self.changed.emit(self.colors())
            self.selected.emit(self._index)
