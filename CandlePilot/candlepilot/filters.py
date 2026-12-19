"""Regeln „nicht handeln“ (Schutzfilter vor jedem Kauf).

Jede Ablehnung liefert einen klaren deutschen Grund, der ins Audit und in die Oberfläche
(„Kein Trade: Grund“) geht. Die Filter sind bewusst einfach und konservativ:

- dünne Handelsstunden (2–5 Uhr UTC),
- Spread über der Grenze,
- zu viele Verluste in Folge,
- Chop / zu niedrige ATR (Seitwärtsmarkt),
- Preis unter der EMA 200 (Abwärtstrend – prüfen die Strategien selbst).
"""

from __future__ import annotations

from datetime import datetime, timezone

from .indicators import atr_pct, ema
from .models import Trade

THIN_HOURS_UTC = (2, 3, 4)
ATR_PERIOD = 14
TREND_EMA_PERIOD = 200


def utc_hour(ms: int) -> int:
    return datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc).hour


def loss_streak(trades: list[Trade]) -> int:
    """Anzahl der letzten abgeschlossenen Trades in Folge mit Verlust."""
    count = 0
    for trade in reversed(trades):
        if trade.is_open or trade.pnl is None:
            continue
        if trade.pnl < 0:
            count += 1
        else:
            break
    return count


def trend_ema_state(candles) -> tuple[float | None, bool | None]:
    """(EMA 200, Preis darunter?). ``(None, None)`` wenn zu wenige Kerzen (unter 201)."""
    if len(candles) < TREND_EMA_PERIOD + 1:
        return None, None
    closes = [c.close for c in candles]
    values = ema(closes, TREND_EMA_PERIOD)
    last = values[-1]
    if last is None:
        return None, None
    return last, closes[-1] < last


def check_entry_filters(
    config,
    candles,
    loss_streak_count: int = 0,
    *,
    now_ms: int | None = None,
    check_trend: bool = True,
) -> str:
    """Prüft die Schutzfilter vor einem Kauf. Liefert den Grund oder "" (freigegeben)."""
    if not bool(getattr(config, "trade_filters", True)):
        return ""
    last = candles[-1] if candles else None
    ms = int(now_ms if now_ms is not None else (last.time if last is not None else 0))

    if bool(getattr(config, "avoid_thin_hours", True)) and utc_hour(ms) in THIN_HOURS_UTC:
        return "dünne Handelsstunden (2–5 Uhr UTC) – kaum Umsatz, hohe Kosten"

    max_spread = float(getattr(config, "max_spread_pct", 0.20))
    if float(config.spread_pct) > max_spread:
        return (
            f"Spread zu hoch ({config.spread_pct:g} % über der Grenze {max_spread:g} %) – "
            "Kosten zu hoch für einen Einstieg"
        )

    pause_after = int(getattr(config, "loss_streak_pause", 2))
    if pause_after > 0 and loss_streak_count >= pause_after:
        return f"nach {loss_streak_count} Verlusten in Folge Pause ({pause_after} erlaubt)"

    min_atr = float(getattr(config, "min_atr_pct", 0.0))
    if min_atr > 0:
        value = atr_pct(candles, ATR_PERIOD)
        if value is not None and value < min_atr:
            return (
                f"Chop / ATR zu niedrig ({value:.2f} % unter {min_atr:g} %) – "
                "Seitwärtsmarkt, kein klarer Trend"
            )

    if check_trend:
        _ema200, below = trend_ema_state(candles)
        if below:
            return "Preis unter EMA 200 – Abwärtstrend, kein Kauf"
    return ""
