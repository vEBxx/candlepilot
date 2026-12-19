"""Ehrlicher Strategie-Vergleich auf echten Börsendaten (OKX, nur öffentliche Kerzen).

Vergleicht Trend/DCA, 4h-Donchian-Breakout, EMA/RSI-Regel und Regel+KI-Veto auf denselben Daten
(BTC/USDT und ETH/USDT, 1h und 4h) mit denselben Kosten (Gebühr, Spread, Slippage).
Ausgabe: Tabelle mit Rendite nach Kosten, Buy and Hold, Trades, Trefferquote, Profitfaktor,
max. Drawdown und Kosten – jeweils für Training und Test (Out-of-Sample, letzte 30 %).

Aufruf:  .venv/bin/python tools/compare_strategies.py [--days-4h 540] [--days-1h 180]
Keine Order, keine Schlüssel, nur Lesen öffentlicher Kerzen. Keine Gewinnzusage.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from candlepilot.backtest import run_backtest  # noqa: E402
from candlepilot.config import AppConfig  # noqa: E402
from candlepilot.market_data import MarketDataError, OkxProvider  # noqa: E402

SYMBOLS = ["BTC/USDT", "ETH/USDT"]
VARIANTS = [
    ("trend_dca", "Trend/DCA (EMA-200)", {"strategy_mode": "trend_dca", "ai_veto": False}),
    ("donchian", "4h-Donchian-Breakout", {"strategy_mode": "donchian", "ai_veto": False}),
    ("rules", "EMA 9/21 + RSI (Regel)", {"strategy_mode": "rules", "ai_veto": False}),
    ("rules_veto", "Regel + KI-Veto (Standard an)", {"strategy_mode": "rules", "ai_veto": True}),
]


def base_config() -> AppConfig:
    return AppConfig(
        stake_eur=10.0,
        starting_balance=100.0,
        fee_rate_pct=0.10,
        spread_pct=0.05,
        stop_loss_pct=0.60,
        take_profit_pct=1.00,
        max_trades_per_hour=5,
        max_trades_per_day=20,
        strategy_mode="rules",
        ai_veto=False,
        trade_filters=True,
    )


def fetch_candles(provider: OkxProvider, symbol: str, timeframe: str, days: int):
    end_ms = int(time.time() * 1000)
    end_ms -= end_ms % (3_600_000 if timeframe == "1h" else 14_400_000)
    start_ms = end_ms - days * 86_400_000
    return provider.fetch_range(symbol, timeframe, start_ms, end_ms)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days-4h", type=int, default=540)
    parser.add_argument("--days-1h", type=int, default=180)
    parser.add_argument("--slippage", type=float, default=0.10)
    parser.add_argument("--json-out", default="")
    parser.add_argument("--no-fetch", action="store_true")
    args = parser.parse_args()
    provider = OkxProvider(timeout=20.0)
    results: list[dict] = []
    rows: list[str] = []
    for timeframe, days in (("4h", args.days_4h), ("1h", args.days_1h)):
        for symbol in SYMBOLS:
            try:
                candles = fetch_candles(provider, symbol, timeframe, days)
            except MarketDataError as exc:
                print(f"Übersprungen {symbol} {timeframe}: {exc}")
                continue
            if len(candles) < 260:
                print(f"Übersprungen {symbol} {timeframe}: nur {len(candles)} Kerzen")
                continue
            print(f"\n=== {symbol} · {timeframe} · {len(candles)} Kerzen · Slippage {args.slippage:g} % je Seite ===")
            header = (
                f"{'Variante':32} {'Test %':>8} {'B&H %':>8} {'Trades':>6} {'Treffer':>8} {'PF':>6} "
                f"{'maxDD %':>8} {'Kosten €':>9} {'Train %':>8}"
            )
            print(header)
            print("-" * len(header))
            rows.append(f"| {symbol} · {timeframe} | Variante | Test % | Buy&Hold % | Trades | Trefferquote | Profitfaktor | max. DD % | Kosten (Gebühren) | Training % |")
            rows.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
            for mode, label, overrides in VARIANTS:
                cfg = replace(base_config(), symbol=symbol, timeframe=timeframe, **overrides)
                report = run_backtest(candles, cfg, symbol, timeframe, slippage_pct=args.slippage, provider="okx")
                t = report.test.metrics
                tr = report.train.metrics
                pf = "∞" if t.profit_factor == float("inf") else ("–" if t.profit_factor is None else f"{t.profit_factor:.2f}")
                print(
                    f"{label:32} {t.net_pct:8.2f} {t.buy_hold_pct:8.2f} {t.trades:6d} {t.win_rate:7.1f}% {pf:>6} "
                    f"{t.max_drawdown_pct:8.2f} {t.fees_eur:9.3f} {tr.net_pct:8.2f}"
                )
                passed = report.warnings
                if passed:
                    print(f"    Hinweise: {' | '.join(passed)}")
                rows.append(
                    f"| {symbol} · {timeframe} | {label} | {t.net_pct:+.2f} | {t.buy_hold_pct:+.2f} | {t.trades} | "
                    f"{t.win_rate:.1f} % | {pf} | {t.max_drawdown_pct:.2f} | {t.fees_eur:.3f} € | {tr.net_pct:+.2f} |"
                )
                results.append({
                    "symbol": symbol, "timeframe": timeframe, "variant": mode, "label": label,
                    "candles": len(candles), "start_ms": report.start_ms, "end_ms": report.end_ms,
                    "test_net_pct": round(t.net_pct, 4), "test_buy_hold_pct": round(t.buy_hold_pct, 4),
                    "test_trades": t.trades, "test_win_rate": round(t.win_rate, 2),
                    "test_profit_factor": (None if t.profit_factor is None or t.profit_factor == float("inf") else round(t.profit_factor, 4)),
                    "test_max_dd_pct": round(t.max_drawdown_pct, 4), "test_fees_eur": round(t.fees_eur, 4),
                    "train_net_pct": round(tr.net_pct, 4), "train_trades": tr.trades,
                    "warnings": list(report.warnings),
                    "cost_roundtrip_pct": report.cost_roundtrip_pct,
                })
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nJSON gespeichert: {args.json_out}")
    print("\nMarkdown:\n")
    print("\n".join(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
