"""Kosten- und Gewinnschwellen-Rechnung: Gebühren, Spread, Slippage im Verhältnis zum Risiko.

Alle Angaben sind ehrliche Kennzahlen der *Einstellungen*, keine Gewinnversprechen.
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import AppConfig
from .util import fmt_number, fmt_pct

SHORT_TIMEFRAMES = ("1m", "5m", "15m")


@dataclass(frozen=True)
class CostInfo:
    roundtrip_pct: float              # Kosten hin und zurück in Prozent des Einsatzes
    cost_share_of_stop_pct: float     # Anteil der Kosten am Stop-Loss-Risiko in Prozent
    breakeven_win_rate_pct: float | None  # nötige Trefferquote, um mit Kosten bei null herauszukommen
    warnings: tuple[str, ...]


def cost_info(config: AppConfig, slippage_pct: float = 0.0) -> CostInfo:
    """Berechnet Kosten je Hin-und-Rück-Trade und die nötige Trefferquote.

    Roundtrip-Kosten = 2 × Gebühr + Spread + 2 × Slippage (jeweils in Prozent des Einsatzes).
    Gewinnschwelle: p × (Ziel − Kosten) = (1 − p) × (Stop + Kosten)
    → p = (Stop + Kosten) / (Stop + Ziel).
    """
    fee = max(0.0, float(config.fee_rate_pct))
    spread = max(0.0, float(config.spread_pct))
    slip = max(0.0, float(slippage_pct))
    cost = 2.0 * fee + spread + 2.0 * slip
    stop = max(0.0, float(config.stop_loss_pct))
    take = max(0.0, float(config.take_profit_pct))
    share = (cost / stop * 100.0) if stop > 0 else 0.0
    breakeven: float | None = None
    if stop > 0 and take > 0 and (stop + take) > 0:
        breakeven = (stop + cost) / (stop + take) * 100.0
    warnings: list[str] = []
    if share >= 25.0 and stop > 0:
        warnings.append(
            f"Kosten fressen {fmt_number(share, 0)} % des Stop-Loss-Risikos "
            f"({fmt_pct(cost)} hin und zurück bei {fmt_pct(stop)} Stop)."
        )
    if breakeven is not None and (breakeven >= 56.0 or (breakeven >= 50.0 and stop < 1.5)):
        warnings.append(
            f"Die Gewinnschwelle liegt bei {fmt_number(breakeven, 1)} % Trefferquote "
            f"(Stop {fmt_pct(stop)}, Ziel {fmt_pct(take)}, Kosten {fmt_pct(cost)}). "
            "Mehr als jeder zweite Trade muss gewinnen, nur um die Kosten auszugleichen."
        )
    if stop < 1.5 and str(config.timeframe) in SHORT_TIMEFRAMES:
        warnings.append(
            f"Stop-Loss {fmt_pct(stop)} ist auf Zeitrahmen {config.timeframe} kleiner als das normale "
            "Marktrauschen – enge Stops auf kurzen Zeitrahmen verlieren nach Kosten fast immer."
        )
    if int(config.max_trades_per_hour) >= 10:
        warnings.append(
            f"Sehr viele Trades pro Stunde erlaubt ({int(config.max_trades_per_hour)}): "
            "jeder Trade kostet Gebühren und Spread, die Kosten laufen mit."
        )
    return CostInfo(
        roundtrip_pct=cost,
        cost_share_of_stop_pct=share,
        breakeven_win_rate_pct=breakeven,
        warnings=tuple(warnings),
    )


def cost_summary_lines(config: AppConfig, slippage_pct: float = 0.0) -> list[str]:
    """Kurze Textzeilen für Einstellungen/Backtest-Bericht."""
    info = cost_info(config, slippage_pct)
    lines = [
        f"Kosten je Hin-und-Rück-Trade: {fmt_pct(info.roundtrip_pct)} "
        f"(Gebühr {fmt_pct(2 * config.fee_rate_pct)}, Spread {fmt_pct(config.spread_pct)}"
        + (f", Slippage {fmt_pct(2 * slippage_pct)}" if slippage_pct else "")
        + ")",
        f"Anteil am Stop-Loss-Risiko: {fmt_number(info.cost_share_of_stop_pct, 0)} % "
        f"(Stop {fmt_pct(config.stop_loss_pct)})",
    ]
    if info.breakeven_win_rate_pct is not None:
        lines.append(
            f"Nötige Trefferquote (Gewinnschwelle): {fmt_number(info.breakeven_win_rate_pct, 1)} % "
            f"bei Ziel {fmt_pct(config.take_profit_pct)}"
        )
    return lines
