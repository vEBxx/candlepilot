"""Technische Indikatoren: EMA und RSI (Wilder-Glättung), ohne Fremdbibliotheken."""

from __future__ import annotations

from typing import Iterable

Number = float | int


def ema(values: Iterable[Number], period: int) -> list[float | None]:
    """Exponentieller gleitender Mittelwert.

    Der erste Wert (Index ``period - 1``) ist der einfache Mittelwert der ersten
    ``period`` Werte, danach folgt die übliche Rekursion. Davor steht ``None``.
    """
    vals = [float(v) for v in values]
    n = len(vals)
    out: list[float | None] = [None] * n
    if period <= 0 or n < period:
        return out
    seed = sum(vals[:period]) / period
    out[period - 1] = seed
    k = 2.0 / (period + 1)
    prev = seed
    for i in range(period, n):
        prev = vals[i] * k + prev * (1.0 - k)
        out[i] = prev
    return out


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    if avg_gain == 0.0 and avg_loss == 0.0:
        return 50.0
    if avg_loss == 0.0:
        return 100.0
    if avg_gain == 0.0:
        return 0.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def macd(
    values: Iterable[Number],
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """MACD: (MACD-Linie, Signal-Linie, Histogramm), alle Listen so lang wie ``values``.

    Die Signal-Linie ist der EMA der MACD-Linie; das Histogramm ist MACD minus Signal.
    """
    vals = [float(v) for v in values]
    n = len(vals)
    ema_fast = ema(vals, fast)
    ema_slow = ema(vals, slow)
    macd_line: list[float | None] = [
        None if (a is None or b is None) else a - b for a, b in zip(ema_fast, ema_slow)
    ]
    signal_line: list[float | None] = [None] * n
    valid = [(i, v) for i, v in enumerate(macd_line) if v is not None]
    signal_values = ema([v for _, v in valid], signal)
    for (index, _), sig in zip(valid, signal_values):
        signal_line[index] = sig
    hist: list[float | None] = [
        None if (m is None or s is None) else m - s for m, s in zip(macd_line, signal_line)
    ]
    return macd_line, signal_line, hist


def rsi(values: Iterable[Number], period: int = 14) -> list[float | None]:
    """Relative Strength Index nach Wilder.

    Der erste Wert steht bei Index ``period`` (benötigt also ``period + 1`` Kurse).
    Davor steht ``None``.
    """
    vals = [float(v) for v in values]
    n = len(vals)
    out: list[float | None] = [None] * n
    if period <= 0 or n <= period:
        return out
    gain_sum = 0.0
    loss_sum = 0.0
    for i in range(1, period + 1):
        diff = vals[i] - vals[i - 1]
        if diff > 0:
            gain_sum += diff
        else:
            loss_sum -= diff
    avg_gain = gain_sum / period
    avg_loss = loss_sum / period
    out[period] = _rsi_value(avg_gain, avg_loss)
    for i in range(period + 1, n):
        diff = vals[i] - vals[i - 1]
        gain = diff if diff > 0 else 0.0
        loss = -diff if diff < 0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        out[i] = _rsi_value(avg_gain, avg_loss)
    return out


def atr(candles, period: int = 14) -> list[float | None]:
    """Average True Range (Wilder-Glättung) aus OHLC-Kerzen.

    Der erste Wert steht bei Index ``period``; davor ``None``. True Range ist das Maximum aus
    Hoch−Tief, |Hoch−Vortagesschluss| und |Tief−Vortagesschluss|.
    """
    n = len(candles)
    out: list[float | None] = [None] * n
    if period <= 0 or n <= period:
        return out
    trs: list[float] = []
    for i in range(1, n):
        high = float(candles[i].high)
        low = float(candles[i].low)
        prev_close = float(candles[i - 1].close)
        trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    first = sum(trs[:period]) / period
    out[period] = first
    prev = first
    for i in range(period + 1, n):
        prev = (prev * (period - 1) + trs[i - 1]) / period
        out[i] = prev
    return out


def atr_pct(candles, period: int = 14) -> float | None:
    """ATR in Prozent des letzten Schlusskurses (None, wenn zu wenige Kerzen)."""
    if not candles:
        return None
    values = atr(candles, period)
    last = values[-1]
    close = float(candles[-1].close)
    if last is None or close <= 0:
        return None
    return last / close * 100.0
