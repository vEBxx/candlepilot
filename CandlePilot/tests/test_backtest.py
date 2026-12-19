"""Tests für den Backtest: ehrliche Ausführung, Risiko-Regeln, Kennzahlen, Train/Test, Walk-Forward, KI-Limit."""

import math
import threading
import time
import unittest

from candlepilot.backtest import (
    BacktestAccount,
    BacktestCancelled,
    BacktestError,
    DEFAULT_FOLDS,
    compute_metrics,
    overfit_warning,
    profit_factor_text,
    run_backtest,
    simulate_segment,
)
from candlepilot.config import AppConfig
from candlepilot.lmstudio import LmStudioStrategy
from candlepilot.market_data import (
    MarketDataClient,
    MarketDataError,
    MarketDataProvider,
    OkxProvider,
    TIMEFRAME_MS,
)
from candlepilot.models import Candle, Signal
from candlepilot.strategy import EmaCrossRsiStrategy, Strategy
from tests.helpers import make_candles, make_trade, ms, wave_closes
from tests.test_lmstudio import FakeClient, ok_json

SYM = "BTC/USDT"
TF = "1m"
START = ms(2026, 6, 15, 10, 0, 0)
STEP = TIMEFRAME_MS[TF]


class ScriptedStrategy(Strategy):
    """Liefert Signale nach Plan: Schlüssel = Anzahl der gesehenen abgeschlossenen Kerzen."""

    name = "Testplan"

    def __init__(self, plan=None, on_call=None):
        self.plan = dict(plan or {})
        self.seen: list[tuple[int, int]] = []  # (Anzahl Kerzen, Zeit der letzten Kerze)
        self.calls = 0
        self.on_call = on_call

    def on_candles(self, candles):
        self.calls += 1
        self.seen.append((len(candles), candles[-1].time))
        if self.on_call is not None:
            self.on_call(self.calls)
        action = self.plan.get(len(candles))
        if action is None:
            return None
        return Signal(action, candles[-1].time, candles[-1].close, f"Test {action}")


def make_factory(plan=None, on_call=None):
    created: list[ScriptedStrategy] = []

    def factory(config):
        strategy = ScriptedStrategy(plan, on_call)
        created.append(strategy)
        return strategy

    return factory, created


def flat(n, price=100.0, start=START, step=STEP):
    return [
        Candle(start + i * step, price, price, price, price, 1.0)
        for i in range(n)
    ]


def base_config(**overrides):
    values = dict(
        symbol=SYM,
        timeframe=TF,
        starting_balance=100.0,
        stake_eur=1.0,
        fee_rate_pct=0.10,
        spread_pct=0.10,
        stop_loss_pct=5.0,
        take_profit_pct=5.0,
        max_daily_loss_eur=50.0,
        max_trades_per_hour=50,
        max_trades_per_day=50,
        strategy_mode="rules",
        ai_veto=False,
    )
    values.update(overrides)
    return AppConfig(**values)


class CostAndTimingTests(unittest.TestCase):
    def test_entry_at_next_candle_open_with_ask_fee_and_slippage(self):
        cfg = base_config()
        candles = flat(20)
        # Eröffnung der Ausführungskerze (Index 5) weicht bewusst vom Schluss der Signalkerze (100) ab
        candles[5] = Candle(candles[5].time, 101.0, 101.2, 100.8, 101.0, 1.0)
        candles[9] = Candle(candles[9].time, 103.0, 103.2, 102.8, 103.0, 1.0)
        factory, _ = make_factory({5: "buy", 9: "sell"})
        seg = simulate_segment(candles, 0, len(candles), cfg, SYM, TF, slippage_pct=0.20, strategy_factory=factory)
        self.assertEqual(len(seg.trades), 1)
        trade = seg.trades[0]
        # Signal fiel auf Kerze 4 (Schluss 100), Ausführung auf Kerze 5 (Eröffnung 101)
        self.assertEqual(trade.entry_time, candles[5].time)
        ask = 101.0 * (1 + 0.10 / 200) * (1 + 0.20 / 100)
        self.assertAlmostEqual(trade.entry_price, ask, places=9)
        self.assertAlmostEqual(trade.quantity, 1.0 / ask, places=9)
        self.assertAlmostEqual(trade.entry_fee, 0.001, places=9)
        # Verkauf: Bid auf Eröffnungskurs 103 minus Slippage, plus Ausstiegsgebühr
        self.assertEqual(trade.exit_time, candles[9].time)
        bid = 103.0 * (1 - 0.10 / 200) * (1 - 0.20 / 100)
        self.assertAlmostEqual(trade.exit_price, bid, places=9)
        exit_fee = trade.quantity * bid * 0.001
        self.assertAlmostEqual(trade.exit_fee, exit_fee, places=9)
        expected_pnl = trade.quantity * bid - exit_fee - (1.0 + 0.001)
        self.assertAlmostEqual(trade.pnl, expected_pnl, places=9)
        self.assertEqual(trade.exit_reason, "signal")
        # Bericht: Gebühren gesamt = Ein- + Ausstiegsgebühr, Netto = Summe der Trades
        self.assertAlmostEqual(seg.metrics.fees_eur, 0.001 + exit_fee, places=9)
        self.assertAlmostEqual(seg.metrics.net_eur, expected_pnl, places=9)
        self.assertAlmostEqual(seg.metrics.end_balance, 100.0 + expected_pnl, places=9)

    def test_signal_candle_close_is_not_used_for_execution(self):
        cfg = base_config(spread_pct=0.0, fee_rate_pct=0.0)
        candles = flat(12)
        for i in range(5, 12):
            candles[i] = Candle(candles[i].time, 120.0, 121.0, 119.0, 120.0, 1.0)
        factory, _ = make_factory({5: "buy"})
        seg = simulate_segment(candles, 0, len(candles), cfg, SYM, TF, slippage_pct=0.0, strategy_factory=factory)
        trade = seg.trades[0]
        self.assertEqual(trade.entry_price, 120.0, "Einstieg = Eröffnung der nächsten Kerze")
        self.assertNotEqual(trade.entry_price, candles[4].close, "nicht der Schluss der Signalkerze")
        self.assertEqual(trade.entry_time, candles[5].time)
        self.assertGreater(trade.entry_time, candles[4].time)
        # Offene Position wird am Segmentende zum letzten Schlusskurs (Bid) geschlossen
        self.assertEqual(trade.exit_reason, "ende")
        self.assertEqual(trade.exit_time, candles[-1].time + STEP)
        self.assertAlmostEqual(trade.exit_price, candles[-1].close, places=9)

    def test_slippage_worsens_result(self):
        candles = flat(30)
        for i in range(8, 30):
            candles[i] = Candle(candles[i].time, 100.0 + (i - 7) * 0.3, 100.0 + (i - 7) * 0.3, 100.0, 100.0 + (i - 7) * 0.3, 1.0)
        plan = {5: "buy", 25: "sell"}
        factory_a, _ = make_factory(plan)
        no_slip = simulate_segment(candles, 0, len(candles), base_config(), SYM, TF, slippage_pct=0.0, strategy_factory=factory_a)
        factory_b, _ = make_factory(plan)
        with_slip = simulate_segment(candles, 0, len(candles), base_config(), SYM, TF, slippage_pct=0.50, strategy_factory=factory_b)
        self.assertGreater(with_slip.trades[0].entry_price, no_slip.trades[0].entry_price)
        self.assertLess(with_slip.trades[0].exit_price, no_slip.trades[0].exit_price)
        self.assertLess(with_slip.metrics.net_eur, no_slip.metrics.net_eur)

    def test_account_math_matches_paper_account_without_slippage(self):
        acc = BacktestAccount(100.0, 0.10, 0.05, 0.0)
        self.assertAlmostEqual(acc.ask(100.0), 100.0 * (1 + 0.05 / 200))
        self.assertAlmostEqual(acc.bid(100.0), 100.0 * (1 - 0.05 / 200))
        acc2 = BacktestAccount(100.0, 0.10, 0.05, 0.50)
        self.assertAlmostEqual(acc2.ask(100.0), 100.0 * (1 + 0.05 / 200) * 1.005)
        self.assertAlmostEqual(acc2.bid(100.0), 100.0 * (1 - 0.05 / 200) * 0.995)


class StoplossTakeprofitTests(unittest.TestCase):
    def run_one(self, patch, cfg=None, slippage=0.0):
        candles = flat(15)
        factory, _ = make_factory({5: "buy"})
        patch(candles)
        return simulate_segment(
            candles, 0, len(candles), cfg or base_config(), SYM, TF,
            slippage_pct=slippage, strategy_factory=factory,
        )

    def test_stop_loss_fills_at_stop_price(self):
        def patch(cs):
            cs[6] = Candle(cs[6].time, 100.0, 100.0, 98.0, 99.0, 1.0)

        seg = self.run_one(patch, base_config(stop_loss_pct=0.60))
        trade = seg.trades[0]
        self.assertEqual(trade.exit_reason, "stop_loss")
        self.assertEqual(trade.exit_time, seg.signals[0].time + 2 * STEP)
        self.assertAlmostEqual(trade.exit_price, trade.stop_price, places=9)
        self.assertLess(trade.pnl, 0)
        self.assertEqual(seg.metrics.losses, 1)
        self.assertEqual(seg.metrics.wins, 0)

    def test_take_profit_fills_at_take_price(self):
        def patch(cs):
            cs[6] = Candle(cs[6].time, 100.0, 103.0, 100.0, 102.5, 1.0)

        seg = self.run_one(patch, base_config(stop_loss_pct=0.60, take_profit_pct=1.00))
        trade = seg.trades[0]
        self.assertEqual(trade.exit_reason, "take_profit")
        self.assertAlmostEqual(trade.exit_price, trade.take_price, places=9)
        self.assertGreater(trade.pnl, 0)
        self.assertEqual(seg.metrics.wins, 1)

    def test_both_levels_in_same_candle_counts_as_stop_first(self):
        def patch(cs):
            cs[6] = Candle(cs[6].time, 100.0, 103.0, 98.0, 101.0, 1.0)

        seg = self.run_one(patch, base_config(stop_loss_pct=0.60, take_profit_pct=1.00))
        self.assertEqual(seg.trades[0].exit_reason, "stop_loss")

    def test_gap_below_stop_fills_at_open_not_at_stop(self):
        def patch(cs):
            cs[6] = Candle(cs[6].time, 95.0, 96.0, 94.0, 95.5, 1.0)

        seg = self.run_one(patch, base_config(stop_loss_pct=0.60), slippage=0.10)
        trade = seg.trades[0]
        self.assertEqual(trade.exit_reason, "stop_loss")
        expected = 95.0 * (1 - 0.10 / 200) * (1 - 0.10 / 100)
        self.assertAlmostEqual(trade.exit_price, expected, places=9)

    def test_stop_within_entry_candle_is_checked(self):
        def patch(cs):
            cs[5] = Candle(cs[5].time, 100.0, 100.0, 98.0, 99.0, 1.0)

        seg = self.run_one(patch, base_config(stop_loss_pct=0.60))
        trade = seg.trades[0]
        self.assertEqual(trade.exit_reason, "stop_loss")
        self.assertEqual(trade.entry_time, trade.exit_time)


class NoLookaheadTests(unittest.TestCase):
    def test_strategy_sees_only_closed_candles_and_each_once(self):
        candles = make_candles(wave_closes(), START)
        factory, created = make_factory({})
        simulate_segment(candles, 0, len(candles), base_config(), SYM, TF, strategy_factory=factory)
        strategy = created[0]
        # Aufruf für Kerze i sieht genau candles[:i], also endet mit candles[i-1]; Kerze 0 wird nie ausgewertet
        self.assertEqual([n for n, _ in strategy.seen], list(range(1, len(candles))))
        self.assertEqual([t for _, t in strategy.seen], [c.time for c in candles[:-1]])
        self.assertEqual(len(set(t for _, t in strategy.seen)), len(candles) - 1, "keine Kerze zählt doppelt")

    def test_real_strategy_never_trades_on_signal_candle(self):
        candles = make_candles(wave_closes(), START)
        cfg = base_config(stop_loss_pct=0.60, take_profit_pct=1.00)
        seg = simulate_segment(candles, 0, len(candles), cfg, SYM, TF, strategy_factory=None)
        index_by_time = {c.time: i for i, c in enumerate(candles)}
        self.assertGreater(len(seg.trades), 0, "Die Wellenreihe soll Trades erzeugen")
        for trade in seg.trades:
            idx = index_by_time[trade.entry_time]
            self.assertGreaterEqual(idx, 1)
            # Einstiegskurs basiert auf der Eröffnung dieser Kerze, nicht auf dem Schluss der vorherigen
            expected = candles[idx].open * (1 + cfg.spread_pct / 200)
            self.assertAlmostEqual(trade.entry_price, expected, places=9)
            self.assertNotEqual(candles[idx].open, candles[idx].close, "Testdaten: Eröffnung weicht vom Schluss ab")

    def test_segment_start_uses_only_earlier_history(self):
        candles = make_candles(wave_closes(), START)
        factory, created = make_factory({})
        simulate_segment(candles, 50, 80, base_config(), SYM, TF, strategy_factory=factory)
        seen = created[0].seen
        self.assertEqual([n for n, _ in seen], list(range(50, 80)))
        self.assertEqual(seen[-1][1], candles[78].time)


class RiskRuleTests(unittest.TestCase):
    def test_day_limit_blocks_second_entry(self):
        cfg = base_config(max_trades_per_day=1)
        candles = flat(40)
        plan = {5: "buy", 8: "sell", 12: "buy", 15: "sell"}
        factory, _ = make_factory(plan)
        seg = simulate_segment(candles, 0, len(candles), cfg, SYM, TF, strategy_factory=factory)
        self.assertEqual(len(seg.trades), 1)
        buys = [s for s in seg.signals if s.action == "buy"]
        self.assertEqual(len(buys), 2)
        self.assertTrue(buys[0].executed)
        self.assertFalse(buys[1].executed)
        self.assertIn("Nicht ausgeführt: Tages-Limit erreicht", buys[1].note)

    def test_hour_limit_blocks_second_entry(self):
        cfg = base_config(max_trades_per_hour=1, max_trades_per_day=50)
        candles = flat(40)
        plan = {5: "buy", 8: "sell", 12: "buy"}
        factory, _ = make_factory(plan)
        seg = simulate_segment(candles, 0, len(candles), cfg, SYM, TF, strategy_factory=factory)
        self.assertEqual(len(seg.trades), 1)
        blocked = [s for s in seg.signals if s.action == "buy"][-1]
        self.assertIn("Stunden-Limit erreicht", blocked.note)

    def test_no_rebuy_while_position_open(self):
        candles = flat(20)
        plan = {5: "buy", 7: "buy", 9: "sell"}
        factory, _ = make_factory(plan)
        seg = simulate_segment(candles, 0, len(candles), base_config(), SYM, TF, strategy_factory=factory)
        self.assertEqual(len(seg.trades), 1)
        buys = [s for s in seg.signals if s.action == "buy"]
        self.assertFalse(buys[1].executed)
        self.assertIn("Nachkaufen", buys[1].note)

    def test_daily_loss_limit_blocks_next_entry(self):
        cfg = base_config(stop_loss_pct=0.50, take_profit_pct=5.0, max_daily_loss_eur=0.002)
        candles = flat(30)
        candles[6] = Candle(candles[6].time, 100.0, 100.0, 98.0, 99.0, 1.0)  # Stop-Loss, Verlust ca. 0,006 €
        plan = {5: "buy", 10: "buy", 14: "sell"}
        factory, _ = make_factory(plan)
        seg = simulate_segment(candles, 0, len(candles), cfg, SYM, TF, slippage_pct=0.10, strategy_factory=factory)
        self.assertEqual(seg.trades[0].exit_reason, "stop_loss")
        self.assertEqual(len(seg.trades), 1)
        buys = [s for s in seg.signals if s.action == "buy"]
        self.assertIn("Tagesverlust-Grenze erreicht", buys[1].note)

    def test_insufficient_cash_blocks_entry(self):
        cfg = base_config(starting_balance=0.5)
        candles = flat(15)
        factory, _ = make_factory({5: "buy"})
        seg = simulate_segment(candles, 0, len(candles), cfg, SYM, TF, strategy_factory=factory)
        self.assertEqual(seg.trades, [])
        self.assertEqual(len(seg.signals), 1)
        self.assertFalse(seg.signals[0].executed)
        self.assertIn("Guthaben", seg.signals[0].note)

    def test_sell_without_position_is_only_marked(self):
        candles = flat(15)
        factory, _ = make_factory({5: "sell"})
        seg = simulate_segment(candles, 0, len(candles), base_config(), SYM, TF, strategy_factory=factory)
        self.assertEqual(seg.trades, [])
        self.assertEqual(seg.signals[0].note, "Keine offene Position")


class MetricsTests(unittest.TestCase):
    def test_metrics_are_computed_correctly(self):
        pnls = [1.0, 1.0, -0.5, -0.5, -0.5, 1.0]
        trades = [
            make_trade(i + 1, START + i * 1000, START + i * 1000 + 10, pnl)
            for i, pnl in enumerate(pnls)
        ]
        metrics = compute_metrics(trades, [100.0, 104.0, 102.0, 99.0, 101.0], 100.0, buy_hold_eur=2.0)
        self.assertEqual(metrics.trades, 6)
        self.assertEqual(metrics.wins, 3)
        self.assertEqual(metrics.losses, 3)
        self.assertAlmostEqual(metrics.win_rate, 50.0)
        self.assertAlmostEqual(metrics.gross_profit, 3.0)
        self.assertAlmostEqual(metrics.gross_loss, -1.5)
        self.assertAlmostEqual(metrics.net_eur, 1.5)
        self.assertAlmostEqual(metrics.net_pct, 1.5)
        self.assertAlmostEqual(metrics.profit_factor, 2.0)
        self.assertAlmostEqual(metrics.expectancy_eur, 0.25)
        self.assertEqual(metrics.best_streak, 2)
        self.assertEqual(metrics.worst_streak, 3)
        self.assertAlmostEqual(metrics.fees_eur, 6 * 0.002)
        self.assertAlmostEqual(metrics.max_drawdown_eur, 5.0)
        self.assertAlmostEqual(metrics.max_drawdown_pct, 5.0 / 104.0 * 100.0)
        self.assertAlmostEqual(metrics.buy_hold_eur, 2.0)
        self.assertAlmostEqual(metrics.buy_hold_pct, 2.0)
        self.assertAlmostEqual(metrics.end_balance, 101.5)

    def test_metrics_without_trades(self):
        metrics = compute_metrics([], [100.0, 100.0], 100.0, buy_hold_eur=-0.05)
        self.assertEqual(metrics.trades, 0)
        self.assertAlmostEqual(metrics.win_rate, 0.0)
        self.assertIsNone(metrics.profit_factor)
        self.assertAlmostEqual(metrics.expectancy_eur, 0.0)
        self.assertAlmostEqual(metrics.max_drawdown_eur, 0.0)
        self.assertAlmostEqual(metrics.buy_hold_pct, -0.05)

    def test_profit_factor_edge_cases(self):
        only_wins = [make_trade(1, START, START + 10, 1.0)]
        metrics = compute_metrics(only_wins, [100.0, 101.0], 100.0, 0.0)
        self.assertTrue(math.isinf(metrics.profit_factor))
        self.assertEqual(profit_factor_text(metrics.profit_factor), "∞")
        self.assertEqual(profit_factor_text(None), "–")
        self.assertEqual(profit_factor_text(2.0), "2,00")

    def test_drawdown_ignores_new_peaks(self):
        metrics = compute_metrics([], [100.0, 110.0, 108.0, 115.0, 112.0], 100.0, 0.0)
        self.assertAlmostEqual(metrics.max_drawdown_eur, 3.0)  # 115 -> 112, nicht 110 -> 108
        self.assertAlmostEqual(metrics.max_drawdown_pct, 3.0 / 115.0 * 100.0)


class ReportTests(unittest.TestCase):
    def make_report_candles(self, n=200):
        closes = [100.0] * 10 + [105.0] * 10 + [100.0] * 120 + [100.0] * 10 + [105.0] * 10 + [100.0] * (n - 160)
        return make_candles(closes[:n], START)

    def test_split_and_walk_forward_periods(self):
        candles = make_candles(wave_closes(), START)
        factory, _ = make_factory({})
        report = run_backtest(candles, base_config(), SYM, TF, strategy_factory=factory, folds=DEFAULT_FOLDS)
        n = len(candles)
        self.assertEqual(report.candle_count, n)
        self.assertEqual(report.train.candle_count, int(round(n * 0.7)))
        self.assertEqual(report.test.candle_count, n - int(round(n * 0.7)))
        self.assertEqual(report.train.start_ms, candles[0].time)
        self.assertEqual(report.test.start_ms, candles[report.train.candle_count].time)
        self.assertEqual(report.train.end_ms, report.test.start_ms)
        self.assertEqual(report.end_ms, candles[-1].time + STEP)
        self.assertEqual(report.variants_tested, 1)
        self.assertEqual(report.segments_tested, 2 + DEFAULT_FOLDS - 1)
        self.assertEqual(len(report.walk_forward), DEFAULT_FOLDS - 1)
        starts = [w.start_ms for w in report.walk_forward]
        self.assertEqual(starts, sorted(starts))
        for a, b in zip(report.walk_forward, report.walk_forward[1:]):
            self.assertLessEqual(a.end_ms, b.start_ms)
        for seg in [report.train, report.test, *report.walk_forward]:
            self.assertEqual(len(seg.equity), seg.candle_count)
            self.assertEqual(len(seg.buy_hold), seg.candle_count)
            self.assertEqual(seg.metrics.trades, len(seg.trades))
            self.assertAlmostEqual(seg.metrics.net_eur, sum(t.pnl for t in seg.trades))
        # Aufsteigende Zeit in der Kapitalkurve, keine doppelten Kerzen
        times = [t for t, _ in report.test.equity]
        self.assertEqual(times, sorted(set(times)))

    def test_warning_when_test_is_much_worse_than_training(self):
        candles = self.make_report_candles(200)
        # Nur im Training wird gehandelt (Kauf bei 5, Verkauf bei 12 mit Kursanstieg 100 -> 105)
        factory, _ = make_factory({5: "buy", 12: "sell"})
        cfg = base_config(starting_balance=10.0, stake_eur=5.0, stop_loss_pct=10.0, take_profit_pct=10.0)
        report = run_backtest(candles, cfg, SYM, TF, strategy_factory=factory, folds=4)
        self.assertEqual(report.train.metrics.trades, 1)
        self.assertGreater(report.train.metrics.net_pct, 0.1)
        self.assertEqual(report.test.metrics.trades, 0)
        self.assertTrue(any("Testabschnitt ist deutlich schlechter" in w for w in report.warnings), report.warnings)
        self.assertIn("Überanpassung", overfit_warning(report.train.metrics, report.test.metrics))

    def test_no_warning_when_test_is_similar(self):
        candles = self.make_report_candles(200)
        # Gleicher Trade im Training (Kauf 5 / Verkauf 12) und im Test (Kauf 145 / Verkauf 152)
        factory, _ = make_factory({5: "buy", 12: "sell", 145: "buy", 152: "sell"})
        cfg = base_config(starting_balance=10.0, stake_eur=5.0, stop_loss_pct=10.0, take_profit_pct=10.0)
        report = run_backtest(candles, cfg, SYM, TF, strategy_factory=factory, folds=4)
        self.assertEqual(report.train.metrics.trades, 1)
        self.assertEqual(report.test.metrics.trades, 1)
        self.assertGreater(report.test.metrics.net_pct, 0.1)
        self.assertFalse(any("Testabschnitt ist deutlich schlechter" in w for w in report.warnings), report.warnings)

    def test_overfit_warning_rules(self):
        base = compute_metrics([], [100.0], 100.0, 0.0)
        from dataclasses import replace

        train = replace(base, trades=5, net_pct=1.0)
        self.assertIn("deutlich schlechter", overfit_warning(train, replace(base, trades=5, net_pct=-0.5)))
        self.assertIn("deutlich schlechter", overfit_warning(train, replace(base, trades=5, net_pct=0.3)))
        self.assertIn("deutlich schlechter", overfit_warning(train, replace(base, trades=5, net_pct=-0.2)))
        self.assertEqual(overfit_warning(train, replace(base, trades=5, net_pct=0.9)), "")
        self.assertEqual(overfit_warning(base, base), "")
        # Auch zwei Verluste: deutlich schlechterer Test wird gewarnt, ähnlicher Test nicht
        losing = replace(base, trades=5, net_pct=-0.2)
        self.assertIn("deutlich schlechter", overfit_warning(losing, replace(base, trades=5, net_pct=-1.0)))
        self.assertEqual(overfit_warning(losing, replace(base, trades=5, net_pct=-0.3)), "")

    def test_real_rule_strategy_full_run_consistent(self):
        candles = make_candles(wave_closes(), START)
        report = run_backtest(candles, base_config(), SYM, TF, slippage_pct=0.10, provider="Testbörse", folds=4)
        self.assertEqual(report.strategy_name, EmaCrossRsiStrategy.name)
        self.assertEqual(report.provider, "Testbörse")
        self.assertGreater(report.train.metrics.trades + report.test.metrics.trades, 0)
        for seg in [report.train, report.test, *report.walk_forward]:
            self.assertAlmostEqual(seg.metrics.net_eur, sum(t.pnl for t in seg.trades if not t.is_open))
            self.assertAlmostEqual(seg.metrics.fees_eur, sum(t.total_fees for t in seg.trades))
            self.assertAlmostEqual(seg.metrics.end_balance, seg.starting_balance + seg.metrics.net_eur)
            self.assertGreaterEqual(seg.metrics.max_drawdown_eur, 0.0)
            for t in seg.trades:
                self.assertEqual(t.exit_reason in ("signal", "stop_loss", "take_profit", "ende"), True)

    def test_too_few_candles_raises(self):
        with self.assertRaises(BacktestError):
            run_backtest(flat(30), base_config(), SYM, TF, strategy_factory=make_factory({})[0])

    def test_cancel_stops_run(self):
        cancel = threading.Event()
        factory, _ = make_factory({}, on_call=lambda calls: cancel.set() if calls >= 3 else None)
        candles = make_candles(wave_closes(), START)
        with self.assertRaises(BacktestCancelled):
            run_backtest(candles, base_config(), SYM, TF, strategy_factory=factory, cancel=cancel)

    def test_progress_is_reported_monotonically(self):
        fractions: list[float] = []
        candles = make_candles(wave_closes(), START)
        factory, _ = make_factory({})
        run_backtest(
            candles, base_config(), SYM, TF, strategy_factory=factory, folds=2,
            progress=lambda frac, text: fractions.append(frac),
        )
        self.assertGreater(len(fractions), 2)
        self.assertEqual(fractions, sorted(fractions))
        self.assertGreaterEqual(fractions[0], 0.0)
        self.assertAlmostEqual(fractions[-1], 1.0, places=6)


class LmStudioBacktestTests(unittest.TestCase):
    def make_lm_factory(self, client):
        created = []

        def factory(config):
            strategy = LmStudioStrategy(config, client=client)
            created.append(strategy)
            return strategy

        return factory, created

    def test_ai_checks_are_limited_across_the_whole_backtest(self):
        candles = make_candles(wave_closes(), START)
        cfg = AppConfig(strategy_mode="lmstudio", lm_min_confidence=0.6)
        client = FakeClient(replies=[ok_json("HOLD", 0.2, "Abwarten.")] * 100)
        factory, _ = self.make_lm_factory(client)
        report = run_backtest(candles, cfg, SYM, TF, strategy_factory=factory, folds=4, ai_check_limit=6)
        self.assertEqual(client.calls, 6)
        self.assertEqual(report.ai_checks_total, 6)
        self.assertEqual(report.ai_check_limit, 6)
        self.assertEqual(report.segments_tested, 5)
        per_segment = [report.train.ai_checks, report.test.ai_checks] + [w.ai_checks for w in report.walk_forward]
        self.assertEqual(sum(per_segment), 6)
        self.assertTrue(all(c >= 1 for c in per_segment), per_segment)
        self.assertTrue(any("Lokale KI" in w for w in report.warnings))
        self.assertEqual(report.train.metrics.trades, 0)

    def test_ai_limit_smaller_than_segment_count(self):
        candles = make_candles(wave_closes(), START)
        cfg = AppConfig(strategy_mode="lmstudio", lm_min_confidence=0.6)
        client = FakeClient(replies=[ok_json("HOLD", 0.2, "Abwarten.")] * 100)
        factory, _ = self.make_lm_factory(client)
        report = run_backtest(candles, cfg, SYM, TF, strategy_factory=factory, folds=0, ai_check_limit=3)
        self.assertEqual(client.calls, 3)
        self.assertEqual(report.ai_checks_total, 3)
        self.assertEqual(report.train.ai_checks, 2)
        self.assertEqual(report.test.ai_checks, 1)

    def test_lm_buy_answer_trades_through_risk_rules(self):
        candles = flat(200)
        cfg = AppConfig(strategy_mode="lmstudio", lm_min_confidence=0.6, max_daily_loss_eur=50.0)
        client = FakeClient(replies=[ok_json("BUY", 0.9, "Kurs steigt.")] * 100)
        factory, _ = self.make_lm_factory(client)
        report = run_backtest(candles, cfg, SYM, TF, strategy_factory=factory, folds=0, ai_check_limit=4)
        self.assertEqual(client.calls, 4)
        self.assertEqual(report.train.metrics.trades, 1, "KI-Kauf wird wie ein Signal ausgeführt")
        self.assertEqual(report.test.metrics.trades, 1)
        for seg in (report.train, report.test):
            trade = seg.trades[0]
            self.assertEqual(trade.exit_reason, "ende")
            self.assertGreater(trade.entry_fee, 0.0)
            buys = [s for s in seg.signals if s.action == "buy"]
            self.assertTrue(buys[0].executed)
            if len(buys) > 1:
                self.assertIn("Nachkaufen", buys[1].note, "Risiko-Regeln gelten auch für die KI")

    def test_lm_low_confidence_is_hold(self):
        candles = make_candles(wave_closes(), START)
        cfg = AppConfig(strategy_mode="lmstudio", lm_min_confidence=0.6)
        client = FakeClient(replies=[ok_json("BUY", 0.4, "Unsicher.")] * 100)
        factory, _ = self.make_lm_factory(client)
        report = run_backtest(candles, cfg, SYM, TF, strategy_factory=factory, folds=0, ai_check_limit=2)
        self.assertEqual(client.calls, 2)
        self.assertEqual(report.train.metrics.trades, 0)
        self.assertEqual(report.test.metrics.trades, 0)


class HistoryFetchTests(unittest.TestCase):
    def test_client_falls_back_to_next_provider(self):
        marks = START + 70 * STEP

        class Failing(MarketDataProvider):
            key = "fail"
            label = "Kaputt"

            def fetch(self, symbol, timeframe, limit=300):
                return []

            def fetch_range(self, symbol, timeframe, start_ms, end_ms, progress=None, cancel=None):
                raise MarketDataError("Börse nicht erreichbar")

        class Good(MarketDataProvider):
            key = "good"
            label = "Gut"

            def fetch(self, symbol, timeframe, limit=300):
                return flat(5)

            def fetch_range(self, symbol, timeframe, start_ms, end_ms, progress=None, cancel=None):
                if progress:
                    progress(0.5)
                    progress(1.0)
                return make_candles([100.0 + i for i in range(10)], start_ms, STEP)

        client = MarketDataClient([Failing(), Good()])
        fractions = []
        candles, label = client.fetch_history(SYM, TF, START, marks, progress=fractions.append)
        self.assertEqual(label, "Gut")
        self.assertEqual(len(candles), 10)
        self.assertEqual(candles[0].time, START)
        self.assertEqual(fractions, [0.5, 1.0])

        only_bad = MarketDataClient([Failing()])
        with self.assertRaises(MarketDataError) as ctx:
            only_bad.fetch_history(SYM, TF, START, marks)
        self.assertIn("Kaputt", str(ctx.exception))

    def test_provider_without_history_support_raises(self):
        class Old(MarketDataProvider):
            key = "old"
            label = "Alt"

            def fetch(self, symbol, timeframe, limit=300):
                return flat(3)

        with self.assertRaises(MarketDataError):
            Old().fetch_range(SYM, TF, START, START + 10 * STEP)

    def test_okx_pagination_sorted_unique_and_closed_only(self):
        import candlepilot.market_data as md

        n = 250
        dataset = [Candle(START + i * STEP, 100.0 + i, 101.0 + i, 99.0 + i, 100.5 + i, 5.0) for i in range(n)]
        http_calls = [0]

        def fake_http(url, timeout):
            http_calls[0] += 1
            after = None
            if "after=" in url:
                after = int(url.split("after=")[1].split("&")[0])
            pool = [c for c in dataset if after is None or c.time < after]
            pool = pool[-100:]
            # OKX liefert neueste zuerst und alles als Strings
            rows = [
                [str(c.time), str(c.open), str(c.high), str(c.low), str(c.close), str(c.volume), "0", "0", "1"]
                for c in reversed(pool)
            ]
            return {"code": "0", "msg": "", "data": rows}

        original = md._http_get_json
        md._http_get_json = fake_http
        try:
            end = START + n * STEP
            provider = OkxProvider(timeout=2.0)
            fractions = []
            candles = provider.fetch_range(SYM, TF, START, end, progress=fractions.append)
            self.assertEqual(len(candles), n)
            self.assertEqual([c.time for c in candles], sorted(c.time for c in candles))
            self.assertEqual(len({c.time for c in candles}), n)
            self.assertEqual(candles[0].close, dataset[0].close)
            self.assertEqual(candles[-1].close, dataset[-1].close)
            self.assertTrue(all(c.time + STEP <= end for c in candles))
            self.assertTrue(fractions)
            self.assertTrue(all(0.0 <= f <= 1.0 for f in fractions))

            # Endzeit mitten in der letzten Kerze: die noch laufende Kerze fehlt
            partial = provider.fetch_range(SYM, TF, START, end - 1)
            self.assertEqual(len(partial), n - 1)
            self.assertEqual(partial[-1].time, dataset[-2].time)

            # Abbruch: keine weitere Seite wird geladen
            calls_before = http_calls[0]
            cancel = threading.Event()
            cancel.set()
            self.assertEqual(provider.fetch_range(SYM, TF, START, end, cancel=cancel), [])
            self.assertEqual(http_calls[0], calls_before)
        finally:
            md._http_get_json = original

    def test_okx_real_provider_uses_history_endpoint(self):
        # Ohne Netz: prüfen, dass die URL-Struktur stimmt (Fake ersetzt den HTTP-Aufruf)
        import candlepilot.market_data as md

        urls = []

        def fake_http(url, timeout):
            urls.append(url)
            return {"code": "0", "msg": "", "data": []}

        original = md._http_get_json
        md._http_get_json = fake_http
        try:
            OkxProvider(timeout=1.0).fetch_range(SYM, TF, START, START + 10 * STEP)
        finally:
            md._http_get_json = original
        self.assertEqual(len(urls), 1)
        self.assertIn("/api/v5/market/history-candles", urls[0])
        self.assertIn("instId=BTC-USDT", urls[0])
        self.assertIn("bar=1m", urls[0])


if __name__ == "__main__":
    unittest.main()
