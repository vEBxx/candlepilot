"""Terminal-Chart: Candlesticks, drei EMA-Linien mit Preis-Etiketten, Volumen,
MACD und RSI sowie Markierungen für Signale, Trades und offene Position."""

from __future__ import annotations

import time

import pyqtgraph as pg
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QFont, QFontMetricsF, QPainter, QPicture
from PySide6.QtWidgets import QVBoxLayout, QWidget

from ..indicators import ema, macd, rsi
from ..models import Candle, Signal, Trade
from ..market import fmt_compact
from ..util import fmt_number, fmt_price
from .theme import COLORS, EMA_COLORS

pg.setConfigOptions(antialias=True, background=COLORS["chart_bg"], foreground=COLORS["muted"])

VISIBLE_CANDLES = 100
RIGHT_MARGIN_CANDLES = 11


class CandlestickItem(pg.GraphicsObject):
    """Zeichnet Kerzen als QPicture (schnell, auch bei vielen Kerzen)."""

    def __init__(self) -> None:
        super().__init__()
        self.picture = QPicture()
        self._rect = QRectF()

    def set_candles(self, candles: list[Candle], body_width: float, width_px: float = 1.0) -> None:
        pic = QPicture()
        painter = QPainter(pic)
        up_pen = pg.mkPen(COLORS["green"], width=width_px)
        down_pen = pg.mkPen(COLORS["red"], width=width_px)
        up_brush = pg.mkBrush(COLORS["green"])
        down_brush = pg.mkBrush(COLORS["red"])
        half = body_width / 2.0
        for c in candles:
            x = c.time / 1000.0
            up = c.close >= c.open
            painter.setPen(up_pen if up else down_pen)
            painter.drawLine(QPointF(x, c.low), QPointF(x, c.high))
            top = max(c.open, c.close)
            bottom = min(c.open, c.close)
            painter.setBrush(up_brush if up else down_brush)
            painter.drawRect(QRectF(x - half, bottom, body_width, max(top - bottom, 1e-12)))
        painter.end()
        self.prepareGeometryChange()
        self.picture = pic
        self._rect = pic.boundingRect()
        self.update()

    def paint(self, painter, *args) -> None:  # noqa: D401
        self.picture.play(painter)

    def boundingRect(self) -> QRectF:
        return self._rect


def _fix_height(item, height: int) -> None:
    if hasattr(item, "setFixedHeight"):
        item.setFixedHeight(height)
    else:
        item.setMinimumHeight(height)
        item.setMaximumHeight(height)


def _nan_list(values: list[float | None]) -> list[float]:
    return [float("nan") if v is None else v for v in values]


class ChartWidget(QWidget):
    def __init__(
        self,
        ema_fast: int = 9,
        ema_slow: int = 21,
        ema_trend: int = 50,
        rsi_period: int = 14,
        macd_fast: int = 12,
        macd_slow: int = 26,
        macd_signal: int = 9,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.ema_fast = ema_fast
        self.ema_slow = ema_slow
        self.ema_trend = ema_trend
        self.rsi_period = rsi_period
        self.macd_fast = macd_fast
        self.macd_slow = macd_slow
        self.macd_signal = macd_signal
        self.tf_seconds = 60
        self.candles: list[Candle] = []
        self._by_time: dict[int, Candle] = {}
        self._follow = True
        self._tag_data: list[tuple[float, str, str, str, str]] = []  # y, key, text, bg, fg
        self._tag_font = QFont()
        self._tag_font.setPixelSize(11)
        self._tag_font.setBold(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.glw = pg.GraphicsLayoutWidget()
        layout.addWidget(self.glw)

        offset = time.localtime().tm_gmtoff or 0
        self.price_plot = self.glw.addPlot(row=0, col=0)
        self.vol_plot = self.glw.addPlot(row=1, col=0)
        self.macd_plot = self.glw.addPlot(row=2, col=0)
        self.rsi_plot = self.glw.addPlot(row=3, col=0)
        self.glw.ci.layout.setRowStretchFactor(0, 1)
        _fix_height(self.vol_plot, 58)
        _fix_height(self.macd_plot, 88)
        _fix_height(self.rsi_plot, 90)

        for name, plot in (
            ("price", self.price_plot),
            ("vol", self.vol_plot),
            ("macd", self.macd_plot),
            ("rsi", self.rsi_plot),
        ):
            plot.setAxisItems({"bottom": pg.DateAxisItem(orientation="bottom", utcOffset=offset)})
            plot.getViewBox().setBackgroundColor(COLORS["chart_bg"])
            plot.showGrid(x=True, y=True, alpha=0.10)
            plot.hideButtons()
            plot.setMenuEnabled(False)
            plot.getViewBox().setMouseEnabled(x=True, y=False)
            left = plot.getAxis("left")
            left.setWidth(62)
            left.setTextPen(COLORS["muted"])
            left.setPen(COLORS["border"])
            bottom = plot.getAxis("bottom")
            bottom.setTextPen(COLORS["muted"])
            bottom.setPen(COLORS["border"])
        for plot in (self.price_plot, self.vol_plot, self.macd_plot):
            plot.showAxis("bottom", False)
        self.vol_plot.getAxis("left").setStyle(showValues=False)
        self.vol_plot.getAxis("left").setWidth(62)
        self.macd_plot.getAxis("left").setStyle(showValues=False)
        self.macd_plot.getAxis("left").setWidth(62)
        self.rsi_plot.getAxis("left").setTicks([[(30, "30"), (70, "70")], []])
        self.rsi_plot.setYRange(0, 100, padding=0.04)

        self.vol_plot.setXLink(self.price_plot)
        self.macd_plot.setXLink(self.price_plot)
        self.rsi_plot.setXLink(self.price_plot)
        self.price_plot.getViewBox().sigRangeChangedManually.connect(self._on_manual_range)
        self.rsi_plot.getViewBox().sigRangeChangedManually.connect(self._on_manual_range)
        self.price_plot.getViewBox().sigRangeChanged.connect(self._on_range_changed)
        self.price_plot.getViewBox().sigResized.connect(self._on_range_changed)
        self.glw.scene().sigMouseClicked.connect(self._on_mouse_clicked)

        self._build_price_items()
        self._build_sub_panels()
        self._show_empty()

    # ------------------------------------------------------------------ Aufbau
    def _set_panel_title(self, plot, text: str) -> None:
        plot.setTitle(text, size="8pt", bold=False, color=COLORS["muted"])

    def _build_price_items(self) -> None:
        self.candle_item = CandlestickItem()
        self.price_plot.addItem(self.candle_item)

        self.ema_curves: list[pg.PlotDataItem] = []
        for period, color in zip(
            (self.ema_fast, self.ema_slow, self.ema_trend), EMA_COLORS
        ):
            curve = self.price_plot.plot([], [], pen=pg.mkPen(color, width=1.7), name=f"EMA {period}")
            self.ema_curves.append(curve)

        self.sig_buy_scatter = self._make_scatter("t1", COLORS["green"], 13)
        self.sig_sell_scatter = self._make_scatter("t", COLORS["red"], 13)
        self.trade_in_scatter = self._make_scatter("d", COLORS["amber"], 11)
        self.trade_out_win_scatter = self._make_scatter("s", COLORS["green"], 10)
        self.trade_out_loss_scatter = self._make_scatter("s", COLORS["red"], 10)

        self.pos_entry_line = self._make_hline(COLORS["amber"], "Einstieg", dashed=False)
        self.pos_stop_line = self._make_hline(COLORS["red"], "SL", dashed=True)
        self.pos_take_line = self._make_hline(COLORS["green"], "TP", dashed=True)

        self.tags: dict[str, pg.TextItem] = {}
        for key in ("last", "ema_fast", "ema_slow", "ema_trend"):
            tag = pg.TextItem("", anchor=(0, 0.5), fill=pg.mkBrush(COLORS["accent"]), border=pg.mkPen(None))
            tag.setFont(self._tag_font)
            tag.fill = pg.mkBrush(COLORS["accent"])
            tag.setZValue(60)
            tag.setVisible(False)
            self.price_plot.addItem(tag)
            self.tags[key] = tag

        self.placeholder = pg.TextItem("Warte auf Marktdaten …", color=COLORS["muted"], anchor=(0.5, 0.5))
        self.placeholder.setPos(0.5, 0.5)
        self.price_plot.addItem(self.placeholder)

    def _build_sub_panels(self) -> None:
        # Volumen
        self._set_panel_title(self.vol_plot, "VOLUMEN")
        self.vol_up = pg.BarGraphItem(x=[0], height=[0], width=1, brush=pg.mkBrush(22, 199, 132, 150), pen=pg.mkPen(None))
        self.vol_down = pg.BarGraphItem(x=[0], height=[0], width=1, brush=pg.mkBrush(234, 57, 67, 150), pen=pg.mkPen(None))
        self.vol_plot.addItem(self.vol_up)
        self.vol_plot.addItem(self.vol_down)

        # MACD
        self._set_panel_title(self.macd_plot, f"MACD ({self.macd_fast}, {self.macd_slow}, {self.macd_signal})")
        zero = pg.InfiniteLine(pos=0, angle=0, movable=False, pen=pg.mkPen("#2a4460", width=1))
        self.macd_plot.addItem(zero)
        self.hist_pos = pg.BarGraphItem(x=[0], height=[0], width=1, brush=pg.mkBrush(22, 199, 132, 150), pen=pg.mkPen(None))
        self.hist_neg = pg.BarGraphItem(x=[0], height=[0], width=1, brush=pg.mkBrush(234, 57, 67, 150), pen=pg.mkPen(None))
        self.macd_plot.addItem(self.hist_pos)
        self.macd_plot.addItem(self.hist_neg)
        self.macd_curve = self.macd_plot.plot([], [], pen=pg.mkPen(COLORS["blue"], width=1.5))
        self.macd_signal_curve = self.macd_plot.plot([], [], pen=pg.mkPen(COLORS["amber"], width=1.3))

        # RSI
        self._set_panel_title(self.rsi_plot, f"RSI ({self.rsi_period})")
        for level in (30, 70):
            line = pg.InfiniteLine(
                pos=level, angle=0, movable=False,
                pen=pg.mkPen("#2a4460", width=1, style=Qt.PenStyle.DashLine),
            )
            self.rsi_plot.addItem(line)
        self.rsi_curve = self.rsi_plot.plot([], [], pen=pg.mkPen(COLORS["accent"], width=1.6))

    def _make_scatter(self, symbol: str, color: str, size: int):
        item = pg.ScatterPlotItem(pen=pg.mkPen("#061420", width=1), brush=pg.mkBrush(color), size=size)
        item.setSymbol(symbol)
        self.price_plot.addItem(item)
        return item

    def _make_hline(self, color: str, label: str, dashed: bool):
        pen = pg.mkPen(color, width=1.2, style=Qt.PenStyle.DashLine if dashed else Qt.PenStyle.DotLine)
        line = pg.InfiniteLine(
            pos=0, angle=0, movable=False, pen=pen, label=label,
            labelOpts={"position": 0.04, "color": color, "fill": (11, 23, 37, 200)},
        )
        line.setVisible(False)
        self.price_plot.addItem(line)
        return line

    def _show_empty(self) -> None:
        self.candle_item.set_candles([], 0.5)
        for curve in (*self.ema_curves, self.macd_curve, self.macd_signal_curve, self.rsi_curve):
            curve.setData([], [])
        for scatter in (
            self.sig_buy_scatter, self.sig_sell_scatter, self.trade_in_scatter,
            self.trade_out_win_scatter, self.trade_out_loss_scatter,
        ):
            scatter.setData([], [])
        for bars in (self.vol_up, self.vol_down, self.hist_pos, self.hist_neg):
            bars.setOpts(x=[], height=[])
        for tag in self.tags.values():
            tag.setVisible(False)
        self._tag_data = []
        self.set_position(None)
        self.placeholder.setVisible(True)
        self.price_plot.setXRange(0, 1, padding=0)
        self.price_plot.enableAutoRange(axis="y", enable=True)

    # ------------------------------------------------------------------ Daten
    def set_timeframe(self, seconds: int) -> None:
        self.tf_seconds = seconds

    def set_candles(self, candles: list[Candle]) -> None:
        self.candles = candles
        self._by_time = {c.time: c for c in candles}
        if not candles:
            self._show_empty()
            return
        self.placeholder.setVisible(False)

        times = [c.time / 1000.0 for c in candles]
        closes = [c.close for c in candles]
        body_width = self.tf_seconds * 0.66
        self.candle_item.set_candles(candles, body_width=body_width, width_px=1.0)

        close_sets: list[list[float | None]] = []
        for period in (self.ema_fast, self.ema_slow, self.ema_trend):
            values = ema(closes, period)
            close_sets.append(values)
        for curve, values in zip(self.ema_curves, close_sets):
            curve.setData(times, _nan_list(values), connect="finite")

        rsi_values = rsi(closes, self.rsi_period)
        self.rsi_curve.setData(times, _nan_list(rsi_values), connect="finite")
        last_rsi = next((v for v in reversed(rsi_values) if v is not None), None)
        title = f"RSI ({self.rsi_period})"
        if last_rsi is not None:
            title += f"   {fmt_number(last_rsi, 1)}"
        self._set_panel_title(self.rsi_plot, title)

        # Volumen
        up_x, up_h, down_x, down_h = [], [], [], []
        for c in candles:
            if c.close >= c.open:
                up_x.append(c.time / 1000.0)
                up_h.append(c.volume)
            else:
                down_x.append(c.time / 1000.0)
                down_h.append(c.volume)
        self.vol_up.setOpts(x=up_x, height=up_h, width=body_width)
        self.vol_down.setOpts(x=down_x, height=down_h, width=body_width)
        # Volumen-Achse auf die sichtbaren Kerzen skalieren (alte Ausreißer würden die Balken platt drücken)
        visible = candles[-(VISIBLE_CANDLES + RIGHT_MARGIN_CANDLES):]
        max_vol = max((c.volume for c in visible), default=0.0)
        if max_vol > 0:
            self.vol_plot.setYRange(0.0, max_vol * 1.12, padding=0.0)

        # MACD
        macd_line, signal_line, hist = macd(closes, self.macd_fast, self.macd_slow, self.macd_signal)
        self.macd_curve.setData(times, _nan_list(macd_line), connect="finite")
        self.macd_signal_curve.setData(times, _nan_list(signal_line), connect="finite")
        pos_x, pos_h, neg_x, neg_h = [], [], [], []
        for t, value in zip(times, hist):
            if value is None:
                continue
            if value >= 0:
                pos_x.append(t)
                pos_h.append(value)
            else:
                neg_x.append(t)
                neg_h.append(value)
        self.hist_pos.setOpts(x=pos_x, height=pos_h, width=body_width)
        self.hist_neg.setOpts(x=neg_x, height=neg_h, width=body_width)
        visible_count = len(visible)
        visible_macd = [
            v for series in (macd_line, signal_line, hist)
            for v in series[-visible_count:] if v is not None
        ]
        if visible_macd:
            low = min(0.0, min(visible_macd))
            high = max(0.0, max(visible_macd))
            span = (high - low) or 1.0
            self.macd_plot.setYRange(low - span * 0.12, high + span * 0.12, padding=0.0)

        # Preis-Etiketten rechts: letzter Kurs und EMA-Werte
        last = candles[-1]
        tag_data: list[tuple[float, str, str, str, str]] = []
        up = last.close >= last.open
        tag_data.append((
            last.close,
            "last",
            fmt_price(last.close),
            COLORS["green"] if up else COLORS["red"],
            "#04121c",
        ))
        for key, values, color in zip(
            ("ema_fast", "ema_slow", "ema_trend"), close_sets, EMA_COLORS
        ):
            value = next((v for v in reversed(values) if v is not None), None)
            if value is not None:
                tag_data.append((value, key, fmt_price(value), color, "#061420"))
        self._tag_data = tag_data

        if self._follow:
            self._position_view()
        self.price_plot.getViewBox().updateAutoRange()
        self._layout_tags()

    def set_signals(self, signals: list[Signal], symbol: str, timeframe: str) -> None:
        buys, sells = [], []
        for s in signals:
            if s.symbol != symbol or s.timeframe != timeframe:
                continue
            candle = self._by_time.get(s.time)
            if candle is None:
                continue
            x = s.time / 1000.0
            if s.action == "buy":
                buys.append({"pos": (x, candle.low * (1 - 0.0015)), "data": s})
            elif s.action == "sell":
                sells.append({"pos": (x, candle.high * (1 + 0.0015)), "data": s})
        self.sig_buy_scatter.setData(buys)
        self.sig_sell_scatter.setData(sells)

    def set_trades(self, trades: list[Trade], symbol: str) -> None:
        entries, wins, losses = [], [], []
        for t in trades:
            if t.symbol != symbol:
                continue
            entries.append({"pos": (t.entry_time / 1000.0, t.entry_price), "data": t})
            if t.exit_time is not None and t.exit_price is not None and t.pnl is not None:
                point = {"pos": (t.exit_time / 1000.0, t.exit_price), "data": t}
                (wins if t.pnl >= 0 else losses).append(point)
        self.trade_in_scatter.setData(entries)
        self.trade_out_win_scatter.setData(wins)
        self.trade_out_loss_scatter.setData(losses)

    def set_position(self, trade: Trade | None) -> None:
        if trade is None:
            self.pos_entry_line.setVisible(False)
            self.pos_stop_line.setVisible(False)
            self.pos_take_line.setVisible(False)
            return
        self.pos_entry_line.setValue(trade.entry_price)
        self.pos_stop_line.setValue(trade.stop_price)
        self.pos_take_line.setValue(trade.take_price)
        self.pos_entry_line.setVisible(True)
        self.pos_stop_line.setVisible(True)
        # 0 = kein festes Ziel (Trailing/Strategie-Ausstieg) → keine Take-Profit-Linie zeichnen
        self.pos_take_line.setVisible(trade.take_price > 0)

    # ------------------------------------------------------------------ Ansicht und Etiketten
    def _position_view(self) -> None:
        if not self.candles:
            return
        last_t = self.candles[-1].time / 1000.0
        left = last_t - (VISIBLE_CANDLES - 1 + RIGHT_MARGIN_CANDLES) * self.tf_seconds
        right = last_t + RIGHT_MARGIN_CANDLES * self.tf_seconds
        self.price_plot.setXRange(left, right, padding=0)

    def _on_range_changed(self, *args) -> None:
        self._layout_tags()

    def _layout_tags(self) -> None:
        if not self._tag_data or not self.candles:
            for tag in self.tags.values():
                tag.setVisible(False)
            return
        vb = self.price_plot.getViewBox()
        (x0, x1), (y0, y1) = self.price_plot.viewRange()
        width_px = vb.width()
        if x1 <= x0 or y1 <= y0 or width_px <= 10:
            return
        px_per_x = width_px / (x1 - x0)
        metrics = QFontMetricsF(self._tag_font)
        entries = []
        for y, key, text, bg, fg in self._tag_data:
            text_px = metrics.horizontalAdvance(text) + 12.0
            entries.append([y, key, text, bg, fg, text_px])
        # Kollisionen vermeiden: von unten nach oben Mindestabstand einhalten
        entries.sort(key=lambda e: e[0])
        y_gap = (y1 - y0) * 0.055
        placed: list[float] = []
        for entry in entries:
            y = entry[0]
            if placed and y - placed[-1] < y_gap:
                y = placed[-1] + y_gap
            placed.append(y)
        overflow = placed[-1] - (y1 - (y1 - y0) * 0.035)
        if overflow > 0:
            placed = [p - overflow for p in placed]
        visible_keys = set()
        for entry, y in zip(entries, placed):
            _, key, text, bg, fg, text_px = entry
            tag = self.tags[key]
            tag.setText(text, color=fg)
            tag.fill = pg.mkBrush(bg)
            tag.setPos(x1 - (text_px + 8.0) / px_per_x, y)
            tag.setVisible(True)
            visible_keys.add(key)
        for key, tag in self.tags.items():
            if key not in visible_keys:
                tag.setVisible(False)

    def _on_manual_range(self, *args) -> None:
        self._follow = False

    def _on_mouse_clicked(self, event) -> None:
        # Doppelklick ins Chart: Ansicht ans Ende zurücksetzen und wieder folgen.
        if event.double():
            self.reset_view()

    def reset_view(self) -> None:
        """Ansicht wieder auf die letzten Kerzen setzen und automatisches Folgen aktivieren."""
        self._follow = True
        if self.candles:
            self._position_view()
            self.price_plot.getViewBox().updateAutoRange()
            self._layout_tags()
