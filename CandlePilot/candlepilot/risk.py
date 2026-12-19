"""Risikomanagement: Einsatz, Stop-Loss/Take-Profit, Tagesverlust-Grenze,
Trade-Limits pro Stunde und Tag, kein Nachkaufen, Not-Aus."""

from __future__ import annotations

from dataclasses import dataclass

from .config import AppConfig
from .models import Trade
from .util import local_date

HOUR_MS = 3_600_000
EPS = 1e-9


@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    reason: str = ""


class RiskManager:
    def __init__(self, config: AppConfig) -> None:
        self.config = config

    # --- Kennzahlen -------------------------------------------------------
    def trades_today(self, trades: list[Trade], now_ms: int) -> int:
        today = local_date(now_ms)
        return sum(1 for t in trades if local_date(t.entry_time) == today)

    def trades_last_hour(self, trades: list[Trade], now_ms: int) -> int:
        return sum(1 for t in trades if 0 <= now_ms - t.entry_time < HOUR_MS)

    def realized_pnl_today(self, trades: list[Trade], now_ms: int) -> float:
        today = local_date(now_ms)
        total = 0.0
        for t in trades:
            if t.exit_time is not None and t.pnl is not None and local_date(t.exit_time) == today:
                total += t.pnl
        return total

    def daily_loss_reached(self, trades: list[Trade], now_ms: int) -> bool:
        return self.realized_pnl_today(trades, now_ms) <= -self.config.max_daily_loss_eur + EPS

    # --- Regeln -----------------------------------------------------------
    def pause_reason(self, trades: list[Trade], now_ms: int) -> str:
        """Grund für eine Handelspause durch Tagesverlust-Grenze oder Trade-Limits ("" = keine)."""
        cfg = self.config
        if self.daily_loss_reached(trades, now_ms):
            return (
                f"Tagesverlust-Grenze erreicht ({cfg.max_daily_loss_eur:.2f} €) – Pause bis morgen"
            )
        per_hour = self.trades_last_hour(trades, now_ms)
        if per_hour >= cfg.max_trades_per_hour:
            return f"Stunden-Limit erreicht ({per_hour}/{cfg.max_trades_per_hour} Trades)"
        per_day = self.trades_today(trades, now_ms)
        if per_day >= cfg.max_trades_per_day:
            return f"Tages-Limit erreicht ({per_day}/{cfg.max_trades_per_day} Trades)"
        return ""

    def can_open(
        self,
        now_ms: int,
        trades: list[Trade],
        has_position: bool,
        required_cash: float,
        cash: float,
        halted: bool,
    ) -> RiskDecision:
        cfg = self.config
        if halted:
            return RiskDecision(False, "Not-Aus aktiv")
        if has_position:
            # Kein Nachkaufen bei Verlust: es ist immer nur eine Position offen.
            return RiskDecision(False, "Position bereits offen (kein Nachkaufen)")
        if required_cash > cash + EPS:
            return RiskDecision(False, "zu wenig virtuelles Guthaben")
        pause = self.pause_reason(trades, now_ms)
        if pause:
            return RiskDecision(False, pause)
        return RiskDecision(True)

    def required_cash(self) -> float:
        """Einsatz plus Einstiegsgebühr."""
        cfg = self.config
        return cfg.stake_eur * (1.0 + cfg.fee_rate_pct / 100.0)
