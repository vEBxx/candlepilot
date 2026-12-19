"""Gemeinsame Testdaten: Kerzen, Trades, Zeitstempel."""

from __future__ import annotations

from datetime import datetime

from candlepilot.models import Candle, Trade

STEP_MS = 60_000


def ms(year: int, month: int, day: int, hour: int = 12, minute: int = 0, second: int = 0) -> int:
    """Lokale Zeit als Millisekunden (passend zur Tagesgrenze des Risikomanagers)."""
    return int(datetime(year, month, day, hour, minute, second).timestamp() * 1000)


def make_candles(closes: list[float], start_ms: int, step_ms: int = STEP_MS) -> list[Candle]:
    candles: list[Candle] = []
    prev = closes[0]
    for i, close in enumerate(closes):
        op = prev
        candles.append(
            Candle(
                time=start_ms + i * step_ms,
                open=op,
                high=max(op, close),
                low=min(op, close),
                close=close,
                volume=1.0,
            )
        )
        prev = close
    return candles


def wave_closes() -> list[float]:
    """Fallende, dann steigende, dann fallende Kursreihe, die EMA-Kreuzungen erzeugt."""
    closes: list[float] = [100.0] * 10
    closes += [100.0 - i * 0.25 for i in range(1, 21)]      # 99.75 ... 95.0
    closes += [95.0 + i * 0.2 for i in range(1, 36)]       # 95.2 ... 102.0
    closes += [102.0] * 4
    closes += [102.0 - i * 0.35 for i in range(1, 31)]     # 101.65 ... 91.5
    return closes


def make_trade(
    trade_id: int,
    entry_time: int,
    exit_time: int | None,
    pnl: float | None,
    symbol: str = "BTC/USDT",
) -> Trade:
    return Trade(
        id=trade_id,
        symbol=symbol,
        timeframe="1m",
        stake_eur=1.0,
        quantity=0.01,
        entry_time=entry_time,
        entry_price=100.0,
        entry_fee=0.001,
        stop_price=99.4,
        take_price=101.0,
        exit_time=exit_time,
        exit_price=(100.0 if exit_time is not None else None),
        exit_fee=(0.001 if exit_time is not None else None),
        pnl=pnl,
        exit_reason=("signal" if exit_time is not None else None),
    )
