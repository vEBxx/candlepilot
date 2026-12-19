"""Kleine, selbst gezeichnete Bausteine: Logo, Icon-Leiste, Coin-Badge, Sparkline,
Marktstimmungs-Halbkreis, Kennzahl-Kacheln und Text-Helfer."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..market import Sentiment
from ..util import fmt_number
from .theme import COIN_COLORS, COLORS


# ---------------------------------------------------------------------- Helfer
def add_glow(widget: QWidget, color: str, blur: float = 26.0, alpha: int = 150, dy: float = 0.0) -> None:
    """Weichen Farbschein (Glow) um ein Widget legen."""
    effect = QGraphicsDropShadowEffect(widget)
    effect.setBlurRadius(blur)
    effect.setOffset(0.0, dy)
    glow = QColor(color)
    glow.setAlpha(alpha)
    effect.setColor(glow)
    widget.setGraphicsEffect(effect)


def cap_label(text: str, spacing: float = 1.1) -> QLabel:
    """Kleine Großbuchstaben-Beschriftung mit Sperrung in gedämpftem Blaugrau."""
    label = QLabel(text.upper())
    label.setObjectName("cap")
    font = label.font()
    font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    label.setFont(font)
    return label


def chip_label(text: str, accent: bool = True, spacing: float = 0.8) -> QLabel:
    label = QLabel(text.upper())
    label.setObjectName("chipAccent" if accent else "chipMuted")
    font = label.font()
    font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    label.setFont(font)
    return label


def repolish(widget: QWidget) -> None:
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)


def set_state(widget: QWidget, state: str) -> None:
    if widget.property("state") != state:
        widget.setProperty("state", state)
        repolish(widget)


def set_tone(widget: QWidget, tone: str) -> None:
    if widget.property("tone") != tone:
        widget.setProperty("tone", tone)
        repolish(widget)


def value_color(value: float) -> str:
    if value > 0.005:
        return COLORS["green"]
    if value < -0.005:
        return COLORS["red"]
    return COLORS["text"]


# ---------------------------------------------------------------------- Logo
class LogoWidget(QWidget):
    def __init__(self, size: int = 34, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = self.width()
        rect = QRectF(0.5, 0.5, s - 1, s - 1)
        grad = QLinearGradient(0, 0, s, s)
        grad.setColorAt(0.0, QColor("#67e8f9"))
        grad.setColorAt(0.55, QColor(COLORS["accent"]))
        grad.setColorAt(1.0, QColor("#0891b2"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawRoundedRect(rect, s * 0.27, s * 0.27)
        # Aufsteigende Kurslinie mit Punkt
        pen = QPen(QColor("#061420"), s * 0.085)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        path = QPainterPath()
        path.moveTo(s * 0.24, s * 0.68)
        path.lineTo(s * 0.42, s * 0.50)
        path.lineTo(s * 0.55, s * 0.59)
        path.lineTo(s * 0.76, s * 0.30)
        p.drawPath(path)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#061420"))
        p.drawEllipse(QPointF(s * 0.76, s * 0.30), s * 0.075, s * 0.075)
        p.end()


# ---------------------------------------------------------------------- Icon-Leiste
def _draw_icon(p: QPainter, kind: str, cx: float, cy: float, color: QColor) -> None:
    pen = QPen(color, 1.7)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if kind == "dashboard":
        half = 4.2
        for dx in (-1, 1):
            for dy in (-1, 1):
                p.drawRoundedRect(QRectF(cx + dx * 5.0 - half, cy + dy * 5.0 - half, half * 2, half * 2), 1.8, 1.8)
    elif kind == "chart":
        for dx, top, bottom in ((-6.5, -6.0, 4.0), (0.0, -9.5, 7.5), (6.5, -3.0, 9.0)):
            p.drawLine(QPointF(cx + dx, cy + top), QPointF(cx + dx, cy + bottom))
            p.setBrush(color)
            body_top = cy + top + 3.0
            p.drawRoundedRect(QRectF(cx + dx - 2.3, body_top, 4.6, max(4.0, (bottom - top) - 6.0)), 1.0, 1.0)
            p.setBrush(Qt.BrushStyle.NoBrush)
    elif kind == "positions":
        p.drawRoundedRect(QRectF(cx - 9.0, cy - 4.5, 18.0, 12.5), 2.6, 2.6)
        p.drawLine(QPointF(cx - 4.0, cy - 4.5), QPointF(cx - 4.0, cy - 7.5))
        p.drawLine(QPointF(cx + 4.0, cy - 4.5), QPointF(cx + 4.0, cy - 7.5))
        p.drawLine(QPointF(cx - 4.0, cy - 7.5), QPointF(cx + 4.0, cy - 7.5))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawEllipse(QPointF(cx, cy + 1.8), 1.7, 1.7)
    elif kind == "ai":
        font = QFont(p.font())
        font.setPixelSize(13)
        font.setBold(True)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.4)
        p.setFont(font)
        p.drawText(QRectF(cx - 12, cy - 9.5, 24, 19), Qt.AlignmentFlag.AlignCenter, "AI")
    elif kind == "backtest":
        # Bericht mit kleiner Kurve
        p.drawRoundedRect(QRectF(cx - 7.5, cy - 9.0, 15.0, 18.0), 2.4, 2.4)
        path = QPainterPath()
        path.moveTo(cx - 4.2, cy + 3.6)
        path.lineTo(cx - 1.4, cy + 0.4)
        path.lineTo(cx + 0.8, cy + 2.2)
        path.lineTo(cx + 4.4, cy - 3.2)
        p.drawPath(path)
        p.drawLine(QPointF(cx - 4.0, cy - 5.6), QPointF(cx + 1.6, cy - 5.6))
    elif kind == "history":
        p.drawEllipse(QPointF(cx, cy), 8.6, 8.6)
        p.drawLine(QPointF(cx, cy), QPointF(cx, cy - 4.6))
        p.drawLine(QPointF(cx, cy), QPointF(cx + 3.6, cy + 1.8))
    elif kind == "settings":
        for dy, knob in ((-5.2, -3.6), (0.0, 3.4), (5.2, -1.2)):
            p.drawLine(QPointF(cx - 9.0, cy + dy), QPointF(cx + 9.0, cy + dy))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawEllipse(QPointF(cx + knob, cy + dy), 2.5, 2.5)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)


class NavButton(QWidget):
    """Eintrag der linken Icon-Leiste. Aktiver Punkt: Cyan-Balken mit Glow."""

    clicked = Signal(str)

    def __init__(self, key: str, label: str, icon_kind: str, parent=None) -> None:
        super().__init__(parent)
        self.key = key
        self.label = label
        self.icon_kind = icon_kind
        self._active = False
        self._hover = False
        self.setFixedSize(86, 64)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setToolTip(label)

    def set_active(self, active: bool) -> None:
        if self._active != active:
            self._active = active
            self.update()

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.key)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        if self._active:
            # Cyan-Balken links mit weichem Glow
            glow_top = QLinearGradient(0, 0, 24, 0)
            glow_top.setColorAt(0.0, QColor(34, 211, 238, 110))
            glow_top.setColorAt(1.0, QColor(34, 211, 238, 0))
            p.fillRect(QRectF(0, 8, 24, h - 16), glow_top)
            p.fillRect(QRectF(0, 8, 3, h - 16), QColor(COLORS["accent"]))
            # Leichter Glow hinter dem Icon
            halo = QRadialGradient(w / 2, h * 0.40, w * 0.58)
            halo.setColorAt(0.0, QColor(34, 211, 238, 46))
            halo.setColorAt(1.0, QColor(34, 211, 238, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            p.drawRoundedRect(QRectF(6, 4, w - 12, h - 8), 11, 11)
        elif self._hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 12))
            p.drawRoundedRect(QRectF(6, 4, w - 12, h - 8), 11, 11)
        if self._active:
            color = QColor(COLORS["accent"])
        elif self._hover:
            color = QColor(COLORS["text"])
        else:
            color = QColor(COLORS["muted"])
        _draw_icon(p, self.icon_kind, w / 2, 24, color)
        font = QFont(self.font())
        font.setPixelSize(10)
        font.setBold(self._active)
        p.setFont(font)
        p.setPen(color)
        p.drawText(
            QRectF(2, h - 24, w - 4, 18),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
            self.label,
        )
        p.end()


# ---------------------------------------------------------------------- Coin-Badge
class CoinBadge(QWidget):
    def __init__(self, size: int = 44, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._coin = "BTC"

    def set_symbol(self, symbol: str) -> None:
        base = symbol.split("/")[0].upper()
        if base != self._coin:
            self._coin = base
            self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        light, dark, letter = COIN_COLORS.get(self._coin, ("#5eead4", "#0f766e", self._coin[:1]))
        s = self.width()
        rect = QRectF(1.5, 1.5, s - 3, s - 3)
        grad = QLinearGradient(0, 0, s, s)
        grad.setColorAt(0.0, QColor(light))
        grad.setColorAt(1.0, QColor(dark))
        p.setPen(QPen(QColor(255, 255, 255, 46), 1.2))
        p.setBrush(grad)
        p.drawEllipse(rect)
        font = QFont(self.font())
        font.setPixelSize(int(s * 0.40))
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor("#061420"))
        p.drawText(QRectF(0, 0, s, s), Qt.AlignmentFlag.AlignCenter, letter)
        p.end()


# ---------------------------------------------------------------------- Sparkline
class SparklineWidget(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._values: list[float] = []
        self.setFixedSize(136, 40)

    def set_values(self, values) -> None:
        self._values = [float(v) for v in values if v is not None]
        self.update()

    def paintEvent(self, event) -> None:
        values = self._values
        if len(values) < 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        low, high = min(values), max(values)
        span = (high - low) or 1.0
        left, right, top, bottom = 2.0, w - 2.0, 5.0, h - 5.0
        points = []
        for i, value in enumerate(values):
            x = left + (right - left) * i / (len(values) - 1)
            y = bottom - (value - low) / span * (bottom - top)
            points.append(QPointF(x, y))
        up = values[-1] >= values[0]
        color = QColor(COLORS["green"] if up else COLORS["red"])
        # Fläche unter der Linie
        area = QPainterPath()
        area.moveTo(points[0].x(), bottom)
        for pt in points:
            area.lineTo(pt)
        area.lineTo(points[-1].x(), bottom)
        area.closeSubpath()
        fill = QLinearGradient(0, top, 0, bottom)
        c_top = QColor(color)
        c_top.setAlpha(70)
        c_bottom = QColor(color)
        c_bottom.setAlpha(0)
        fill.setColorAt(0.0, c_top)
        fill.setColorAt(1.0, c_bottom)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawPath(area)
        line = QPainterPath()
        line.moveTo(points[0])
        for pt in points[1:]:
            line.lineTo(pt)
        pen = QPen(color, 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(line)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawEllipse(points[-1], 2.4, 2.4)
        p.end()


class EquityCurveWidget(QWidget):
    """Kapitalkurve für den Backtest: Training, Test, Buy and Hold und Startguthaben."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(220)
        self.setFixedHeight(236)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._train: list[tuple[int, float]] = []
        self._test: list[tuple[int, float]] = []
        self._buy_hold: list[tuple[int, float]] = []
        self._baseline = 100.0

    def set_data(self, train, test=None, buy_hold=None, baseline: float = 100.0) -> None:
        self._train = list(train or [])
        self._test = list(test or [])
        self._buy_hold = list(buy_hold or [])
        self._baseline = float(baseline)
        self.update()

    def clear(self) -> None:
        self._train = []
        self._test = []
        self._buy_hold = []
        self.update()

    def paintEvent(self, event) -> None:
        from ..util import fmt_eur, fmt_short

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(COLORS["inset"]))
        p.drawRoundedRect(QRectF(0, 0, w, h), 10, 10)
        all_points = self._train + self._test + self._buy_hold
        if len(all_points) < 2:
            p.setPen(QColor(COLORS["muted"]))
            font = QFont(self.font())
            font.setPixelSize(12)
            p.setFont(font)
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, "Noch kein Backtest – links starten.")
            p.end()
            return
        left, right, top, bottom = 68.0, w - 12.0, 12.0, h - 24.0
        x_min = min(t for t, _ in all_points)
        x_max = max(t for t, _ in all_points)
        values = [v for _, v in all_points] + [self._baseline]
        lo, hi = min(values), max(values)
        if hi - lo < 1e-9:
            hi = lo + 1.0
        pad = (hi - lo) * 0.08
        lo -= pad
        hi += pad

        def X(t: int) -> float:
            return left + (t - x_min) / max(1, x_max - x_min) * (right - left)

        def Y(v: float) -> float:
            return bottom - (v - lo) / (hi - lo) * (bottom - top)

        # Gitter und Beschriftung der senkrechten Achse
        grid_pen = QPen(QColor(COLORS["border"]), 1.0)
        p.setFont(QFont(self.font().family(), 8))
        for k in range(5):
            value = lo + (hi - lo) * k / 4.0
            y = Y(value)
            p.setPen(grid_pen)
            p.drawLine(QPointF(left, y), QPointF(right, y))
            p.setPen(QColor(COLORS["muted"]))
            p.drawText(
                QRectF(2, y - 8, left - 8, 16),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                fmt_eur(value),
            )

        # Testbereich leicht einfärben
        if self._test:
            split_x = X(self._test[0][0])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(22, 199, 132, 14))
            p.drawRect(QRectF(split_x, top, right - split_x, bottom - top))

        # Startguthaben-Linie
        base_pen = QPen(QColor(COLORS["amber"]), 1.1, Qt.PenStyle.DashLine)
        base_pen.setColor(QColor(240, 185, 11, 130))
        p.setPen(base_pen)
        p.drawLine(QPointF(left, Y(self._baseline)), QPointF(right, Y(self._baseline)))

        def polyline(points: list[tuple[int, float]], color: str, width: float, dashed: bool = False) -> None:
            if len(points) < 2:
                return
            path = QPainterPath()
            path.moveTo(X(points[0][0]), Y(points[0][1]))
            for t, v in points[1:]:
                path.lineTo(X(t), Y(v))
            pen = QPen(QColor(color), width)
            if dashed:
                pen.setStyle(Qt.PenStyle.DashLine)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)

        polyline(self._buy_hold, "#5b7189", 1.3, dashed=True)
        polyline(self._train, COLORS["accent"], 1.8)
        polyline(self._test, COLORS["green"], 1.8)
        if self._test:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(COLORS["green"]))
            p.drawEllipse(QPointF(X(self._test[-1][0]), Y(self._test[-1][1])), 3.0, 3.0)

        # Beschriftung der waagerechten Achse: Start, Trennung, Ende
        p.setPen(QColor(COLORS["muted"]))
        marks = [(x_min, Qt.AlignmentFlag.AlignLeft)]
        if self._train and self._test:
            marks.append((self._test[0][0], Qt.AlignmentFlag.AlignHCenter))
        marks.append((x_max, Qt.AlignmentFlag.AlignRight))
        for ts, align in marks:
            x = X(ts)
            if align == Qt.AlignmentFlag.AlignLeft:
                rect = QRectF(left, h - 20, 120, 16)
            elif align == Qt.AlignmentFlag.AlignRight:
                rect = QRectF(right - 120, h - 20, 120, 16)
            else:
                rect = QRectF(x - 60, h - 20, 120, 16)
            p.drawText(rect, align | Qt.AlignmentFlag.AlignVCenter, fmt_short(ts))
        p.end()


# ---------------------------------------------------------------------- Marktstimmung
class GaugeWidget(QWidget):
    """Halbkreis-Anzeige der Marktstimmung, gespeist aus EMA-Abstand und RSI."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._sentiment: Sentiment | None = None
        self.setMinimumHeight(150)
        self.setMaximumHeight(150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_sentiment(self, sentiment: Sentiment | None) -> None:
        self._sentiment = sentiment
        self.update()

    @staticmethod
    def _mix(c1: QColor, c2: QColor, t: float) -> QColor:
        return QColor(
            int(c1.red() + (c2.red() - c1.red()) * t),
            int(c1.green() + (c2.green() - c1.green()) * t),
            int(c1.blue() + (c2.blue() - c1.blue()) * t),
        )

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        cx = w / 2.0
        cy = 74.0
        radius = max(30.0, min(w / 2.0 - 16.0, cy - 12.0, 56.0))
        rect = QRectF(cx - radius, cy - radius, radius * 2.0, radius * 2.0)
        s = self._sentiment
        available = s is not None and s.available
        red = QColor(COLORS["red"])
        amber = QColor(COLORS["amber"])
        green = QColor(COLORS["green"])
        idle = QColor("#22384f")
        segments = 48
        pen = QPen()
        pen.setWidthF(10.0)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        for k in range(segments):
            t0 = k / segments
            t1 = (k + 1) / segments
            if available:
                if t0 < 0.5:
                    col = self._mix(red, amber, t0 / 0.5)
                else:
                    col = self._mix(amber, green, (t0 - 0.5) / 0.5)
            else:
                col = idle
            pen.setColor(col)
            p.setPen(pen)
            a0 = (1.0 - t0) * 180.0
            a1 = (1.0 - t1) * 180.0
            p.drawArc(rect, int(a0 * 16), int((a1 - a0) * 16))

        if available:
            t = (s.score + 1.0) / 2.0
            angle = math.radians(180.0 * (1.0 - t))
            nx = cx + (radius - 1.0) * math.cos(angle)
            ny = cy - (radius - 1.0) * math.sin(angle)
            needle = QPen(QColor(COLORS["text"]), 2.4)
            needle.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(needle)
            p.drawLine(QPointF(cx, cy), QPointF(nx, ny))
            p.setPen(QPen(QColor(COLORS["text"]), 1.6))
            p.setBrush(QColor(COLORS["panel"]))
            p.drawEllipse(QPointF(cx, cy), 5.5, 5.5)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(COLORS["text"]))
            p.drawEllipse(QPointF(nx, ny), 3.2, 3.2)
            if s.score > 0.15:
                tone = green
            elif s.score < -0.15:
                tone = red
            else:
                tone = amber
            label_text = s.label.upper()
            score_text = "Score " + fmt_number(s.score, 2, signed=True)
        else:
            tone = QColor(COLORS["muted"])
            label_text = "KEINE DATEN"
            score_text = ""

        font = QFont(self.font())
        font.setPixelSize(13)
        font.setBold(True)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.7)
        p.setFont(font)
        p.setPen(tone)
        p.drawText(
            QRectF(0, cy + 11.0, w, 20.0),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
            label_text,
        )
        small = QFont(self.font())
        small.setPixelSize(11)
        small.setBold(False)
        small.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.0)
        p.setFont(small)
        p.setPen(QColor(COLORS["muted"]))
        if score_text:
            p.drawText(
                QRectF(0, cy + 31.0, w, 16.0),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                score_text,
            )
        if available and s.rsi_value is not None:
            facts = f"RSI {fmt_number(s.rsi_value, 1)}  ·  Trend {s.trend}"
        else:
            facts = "Noch nicht genug Kerzen für eine Aussage"
        p.drawText(
            QRectF(0, h - 25.0, w, 18.0),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
            facts,
        )
        p.end()


# ---------------------------------------------------------------------- Kennzahl-Kachel
class StatTile(QFrame):
    def __init__(self, title: str, value: str = "–", sub: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("tile")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(11, 11, 11, 11)
        lay.setSpacing(3)
        lay.addWidget(cap_label(title))
        self.value = QLabel(value)
        self.value.setObjectName("valTile")
        lay.addWidget(self.value)
        self.sub = QLabel(sub)
        self.sub.setObjectName("hint")
        self.sub.setVisible(bool(sub))
        lay.addWidget(self.sub)

    def set_value(self, text: str, color: str | None = None, sub: str | None = None) -> None:
        self.value.setText(text)
        self.value.setStyleSheet(f"color: {color};" if color else "")
        if sub is not None:
            self.sub.setText(sub)
            self.sub.setVisible(bool(sub))
