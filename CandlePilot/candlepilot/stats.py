"""Statistik über abgeschlossene Trades: gesamt und pro Tag."""

from __future__ import annotations

from dataclasses import dataclass

from .models import Trade
from .util import local_date


@dataclass(frozen=True)
class OverallStats:
    count: int
    wins: int
    losses: int
    breakeven: int
    win_rate: float          # in Prozent
    gross_profit: float      # Summe der positiven Ergebnisse
    gross_loss: float        # Summe der negativen Ergebnisse (negativ oder 0)
    fees: float
    net: float


@dataclass(frozen=True)
class DayStats:
    date_iso: str
    count: int
    wins: int
    losses: int
    fees: float
    net: float


def closed_trades(trades: list[Trade]) -> list[Trade]:
    return [t for t in trades if t.exit_time is not None and t.pnl is not None]


def overall_stats(trades: list[Trade]) -> OverallStats:
    closed = closed_trades(trades)
    wins = [t for t in closed if t.pnl > 0]
    losses = [t for t in closed if t.pnl < 0]
    count = len(closed)
    net = sum(t.pnl for t in closed)
    return OverallStats(
        count=count,
        wins=len(wins),
        losses=len(losses),
        breakeven=count - len(wins) - len(losses),
        win_rate=(len(wins) / count * 100.0) if count else 0.0,
        gross_profit=sum(t.pnl for t in wins),
        gross_loss=sum(t.pnl for t in losses),
        fees=sum(t.total_fees for t in closed),
        net=net,
    )


def daily_stats(trades: list[Trade]) -> list[DayStats]:
    """Pro Kalendertag (lokale Zeit) nach Ausstiegszeitpunkt, neueste zuerst."""
    buckets: dict[str, list[Trade]] = {}
    for t in closed_trades(trades):
        key = local_date(t.exit_time).isoformat()
        buckets.setdefault(key, []).append(t)
    result: list[DayStats] = []
    for key in sorted(buckets.keys(), reverse=True):
        items = buckets[key]
        result.append(
            DayStats(
                date_iso=key,
                count=len(items),
                wins=sum(1 for t in items if t.pnl > 0),
                losses=sum(1 for t in items if t.pnl < 0),
                fees=sum(t.total_fees for t in items),
                net=sum(t.pnl for t in items),
            )
        )
    return result
