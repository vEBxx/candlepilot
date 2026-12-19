"""Strategie-Vergleich: mehrere Varianten auf denselben Kerzen und mit denselben Kosten.

Liefert eine Tabelle (Liste von Zeilen-Dicts) mit Rendite nach Kosten (Test = Out-of-Sample),
Buy and Hold, Trades, Trefferquote, Profitfaktor, max. Drawdown und Kosten. Keine Gewinnzusage.
"""

from __future__ import annotations

from dataclasses import replace

from .backtest import run_backtest
from .config import AppConfig

# (Modus, Anzeigename, Konfig-Änderungen) – identische Kosten und Risiko-Einstellungen für alle
DEFAULT_VARIANTS: tuple[tuple[str, str, dict], ...] = (
    ("trend_dca", "Trend/DCA (EMA-200)", {"strategy_mode": "trend_dca", "ai_veto": False}),
    ("donchian", "4h-Donchian-Breakout", {"strategy_mode": "donchian", "ai_veto": False}),
    ("rules", "EMA 9/21 + RSI (Regel)", {"strategy_mode": "rules", "ai_veto": False}),
    ("rules_veto", "Regel + KI-Veto (Standard an)", {"strategy_mode": "rules", "ai_veto": True}),
)

COMPARE_COLUMNS = (
    "variante", "modus", "test_net_pct", "test_buy_hold_pct", "test_trades", "test_win_rate",
    "test_profit_factor", "test_max_dd_pct", "test_fees_eur", "train_net_pct", "warnungen",
)


def comparison_row(report) -> dict:
    """Eine Tabellenzeile aus einem BacktestReport (Testabschnitt + Training)."""
    t = report.test.metrics
    tr = report.train.metrics
    pf = t.profit_factor
    pf_value = None if pf is None or pf == float("inf") else round(float(pf), 4)
    return {
        "variante": report.strategy_name,
        "modus": report.strategy_mode,
        "test_net_pct": round(t.net_pct, 4),
        "test_buy_hold_pct": round(t.buy_hold_pct, 4),
        "test_trades": int(t.trades),
        "test_win_rate": round(t.win_rate, 2),
        "test_profit_factor": pf_value,
        "test_max_dd_pct": round(t.max_drawdown_pct, 4),
        "test_fees_eur": round(t.fees_eur, 4),
        "train_net_pct": round(tr.net_pct, 4),
        "warnungen": list(report.warnings),
    }


def compare_strategies(
    candles,
    config: AppConfig,
    symbol: str,
    timeframe: str,
    *,
    variants=None,
    slippage_pct: float = 0.0,
    folds: int = 1,
    ai_check_limit: int = 1,
    cancel=None,
) -> list[dict]:
    """Startet für jede Variante einen ehrlichen Backtest auf denselben Kerzen/Kosten."""
    rows: list[dict] = []
    for mode, label, overrides in (variants or DEFAULT_VARIANTS):
        cfg = replace(config, symbol=symbol, timeframe=timeframe, **overrides)
        report = run_backtest(
            candles, cfg, symbol, timeframe,
            slippage_pct=slippage_pct, folds=folds, ai_check_limit=ai_check_limit, cancel=cancel,
        )
        row = comparison_row(report)
        row["modus"] = mode
        row["variante"] = label
        row["strategie"] = report.strategy_name
        rows.append(row)
    return rows
