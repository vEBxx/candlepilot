"""Markt-Kennzahlen für die Kopfzeile: 24h-Statistik, Sparkline und Marktstimmung.

Alles wird ausschließlich aus den vorhandenen Kerzen berechnet – es werden keine
Werte erfunden. Reichen die Daten nicht für 24 Stunden, wird das Fenster
entsprechend kürzer beschriftet (siehe ``window_label``).
"""

from __future__ import annotations

from dataclasses import dataclass

from .indicators import ema, rsi
from .models import Candle
from .util import fmt_number

DAY_MS = 86_400_000
HOUR_MS = 3_600_000
TREND_SCALE_PCT = 0.25  # EMA-Abstand in Prozent für den vollen Trend-Ausschlag


def _clamp(value: float, low: float = -1.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


@dataclass(frozen=True)
class MarketSnapshot:
    last_price: float
    change_abs: float
    change_pct: float
    high: float
    low: float
    volume_base: float       # gehandelte Menge in der Coin-Einheit
    volume_quote: float      # ungefährer Umsatz in USDT (Menge × typischer Preis)
    window_ms: int           # tatsächlich abgedeckter Zeitraum
    window_candles: int
    covers_24h: bool         # True, wenn das Fenster wirklich 24 Stunden abdeckt
    sparkline: tuple[float, ...]


def _downsample(values: list[float], points: int) -> tuple[float, ...]:
    if points < 2 or len(values) <= points:
        return tuple(values)
    result: list[float] = []
    last_index = len(values) - 1
    for k in range(points):
        idx = round(k * last_index / (points - 1))
        result.append(values[idx])
    return tuple(result)


def market_snapshot(
    candles: list[Candle],
    max_window_ms: int = DAY_MS,
    spark_points: int = 48,
) -> MarketSnapshot | None:
    """Kennzahlen über die letzten ``max_window_ms`` (begrenzt auf vorhandene Kerzen)."""
    if not candles:
        return None
    last = candles[-1]
    cutoff = last.time - max_window_ms
    window = [c for c in candles if c.time >= cutoff]
    if not window:
        window = [last]
    first = window[0]
    reference = first.open if first.open > 0 else first.close
    change_abs = last.close - reference
    change_pct = (change_abs / reference * 100.0) if reference else 0.0
    high = max(c.high for c in window)
    low = min(c.low for c in window)
    volume_base = sum(c.volume for c in window)
    volume_quote = sum(c.volume * (c.high + c.low + c.close) / 3.0 for c in window)
    window_ms = max(0, last.time - first.time)
    covers_24h = window_ms >= max_window_ms - 65_000
    sparkline = _downsample([c.close for c in window], spark_points)
    return MarketSnapshot(
        last_price=last.close,
        change_abs=change_abs,
        change_pct=change_pct,
        high=high,
        low=low,
        volume_base=volume_base,
        volume_quote=volume_quote,
        window_ms=window_ms,
        window_candles=len(window),
        covers_24h=covers_24h,
        sparkline=sparkline,
    )


def window_label(window_ms: int, covers_24h: bool) -> str:
    """Kurze Beschriftung des Datenfensters, z. B. "24h" oder "17,9h"."""
    if covers_24h:
        return "24h"
    hours = window_ms / HOUR_MS
    if hours < 1.0:
        return f"{fmt_number(hours * 60.0, 0)}min"
    return f"{fmt_number(hours, 1)}h"


def fmt_compact(value: float) -> str:
    """Große Zahlen kompakt mit deutschem Format, z. B. "1,23 Mrd."."""
    magnitude = abs(value)
    if magnitude >= 1e9:
        return fmt_number(value / 1e9, 2) + " Mrd."
    if magnitude >= 1e6:
        return fmt_number(value / 1e6, 2) + " Mio."
    if magnitude >= 1e4:
        return fmt_number(value / 1e3, 1) + " Tsd."
    return fmt_number(value, 2)


@dataclass(frozen=True)
class Sentiment:
    """Marktstimmung als score von -1 (sehr schwach) bis +1 (sehr stark)."""

    available: bool
    score: float
    label: str
    rsi_value: float | None
    trend: str               # "aufwärts" | "abwärts" | "seitwärts"
    ema_gap_pct: float | None


def market_sentiment(
    candles: list[Candle],
    fast: int = 9,
    slow: int = 21,
    rsi_period: int = 14,
) -> Sentiment:
    """Ehrliche Stimmung aus zwei vorhandenen Indikatoren:

    - RSI: (RSI − 50) / 30, begrenzt auf −1 … +1
    - Trend: Abstand EMA schnell zu EMA langsam in Prozent, skaliert mit TREND_SCALE_PCT
    Beide gehen zu gleichen Teilen ein. Ohne genug Kerzen gibt es keine Aussage.
    """
    closes = [c.close for c in candles]
    needed = max(slow + 1, rsi_period + 1)
    if len(closes) < needed:
        return Sentiment(False, 0.0, "Zu wenig Daten", None, "seitwärts", None)
    fast_ema = ema(closes, fast)
    slow_ema = ema(closes, slow)
    rsi_vals = rsi(closes, rsi_period)
    ef, es, rv = fast_ema[-1], slow_ema[-1], rsi_vals[-1]
    if ef is None or es is None or rv is None or es <= 0:
        return Sentiment(False, 0.0, "Zu wenig Daten", None, "seitwärts", None)
    rsi_component = _clamp((rv - 50.0) / 30.0)
    gap_pct = (ef - es) / es * 100.0
    trend_component = _clamp(gap_pct / TREND_SCALE_PCT)
    score = _clamp(0.5 * rsi_component + 0.5 * trend_component)
    if score >= 0.55:
        label = "Stark bullisch"
    elif score >= 0.15:
        label = "Bullisch"
    elif score > -0.15:
        label = "Neutral"
    elif score > -0.55:
        label = "Bearish"
    else:
        label = "Stark bearish"
    if gap_pct > 0.05:
        trend = "aufwärts"
    elif gap_pct < -0.05:
        trend = "abwärts"
    else:
        trend = "seitwärts"
    return Sentiment(True, score, label, rv, trend, gap_pct)
