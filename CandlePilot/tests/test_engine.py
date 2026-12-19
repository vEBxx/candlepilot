import tempfile
import unittest
from pathlib import Path

from candlepilot.account import PaperAccount
from candlepilot.config import AppConfig
from candlepilot.engine import TradingEngine, build_engine
from candlepilot.models import Candle, Signal
from candlepilot.risk import RiskManager
from candlepilot.stats import overall_stats
from candlepilot.storage import Storage
from candlepilot.strategy import Strategy, create_strategy
from tests.helpers import STEP_MS, make_candles, ms, wave_closes

SYM = "BTC/USDT"
TF = "1m"
START = ms(2026, 6, 15, 10, 0, 0)
NOW = START + 30 * STEP_MS


class ScriptedStrategy(Strategy):
    """Liefert vorgegebene Signale, damit die Engine deterministisch testbar ist."""

    name = "Test"

    def __init__(self):
        self.queue: list[Signal | None] = []
        self.calls = 0

    def on_candles(self, candles):
        self.calls += 1
        return self.queue.pop(0) if self.queue else None


def buy_signal():
    return Signal("buy", 0, 0.0, "Testsignal Kauf")


def sell_signal():
    return Signal("sell", 0, 0.0, "Testsignal Verkauf")


class EngineTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def make_engine(self, storage=None, **overrides):
        self.cfg = AppConfig(**overrides)
        self.account = PaperAccount(self.cfg.starting_balance, self.cfg.fee_rate_pct, self.cfg.spread_pct)
        self.strategy = ScriptedStrategy()
        self.risk = RiskManager(self.cfg)
        self.engine = TradingEngine(self.cfg, self.account, self.strategy, self.risk, storage)
        self.candles = make_candles([100.0] * 10, START)
        self.now = NOW
        self.engine.on_candles(SYM, TF, self.candles, now_ms=self.now)
        return self.engine

    def tick(self, close, new_now=None):
        """Hängt eine neue Kerze an (die vorherige wird damit abgeschlossen) und verarbeitet sie."""
        last = self.candles[-1]
        self.candles.append(Candle(last.time + STEP_MS, last.close, max(last.close, close), min(last.close, close), close, 1.0))
        self.now = new_now if new_now is not None else self.now + STEP_MS
        return self.engine.on_candles(SYM, TF, self.candles, now_ms=self.now)


class EngineTests(EngineTestBase):
    def test_empty_input(self):
        eng = self.make_engine()
        self.assertEqual(eng.on_candles(SYM, TF, [], now_ms=NOW), [])

    def test_first_fetch_only_sets_marker(self):
        cfg = AppConfig()
        account = PaperAccount(cfg.starting_balance, cfg.fee_rate_pct, cfg.spread_pct)
        strategy = ScriptedStrategy()
        eng = TradingEngine(cfg, account, strategy, RiskManager(cfg), None)
        strategy.queue.append(buy_signal())
        eng.on_candles(SYM, TF, eng2_candles(20), now_ms=NOW)
        self.assertEqual(strategy.calls, 0)
        self.assertEqual(eng.trades, [])
        self.assertEqual(eng.signals, [])
        self.assertIn(TF, eng.last_closed)
        self.assertAlmostEqual(account.cash, 100.0)
        # erst die nächste neue Kerze wird ausgewertet
        candles = eng2_candles(21)
        eng.on_candles(SYM, TF, candles, now_ms=NOW + STEP_MS)
        self.assertEqual(strategy.calls, 1)
        self.assertEqual(len(eng.trades), 1)

    def test_buy_signal_opens_position_at_ask(self):
        eng = self.make_engine()
        self.strategy.queue.append(buy_signal())
        events = self.tick(100.0)
        self.assertEqual(len(eng.trades), 1)
        trade = eng.open_trade
        self.assertIsNotNone(trade)
        self.assertIs(trade, eng.trades[0])
        self.assertAlmostEqual(trade.entry_price, 100.025)
        self.assertAlmostEqual(trade.entry_fee, 0.001)
        self.assertAlmostEqual(eng.account.cash, 100.0 - 1.001)
        self.assertAlmostEqual(trade.stop_price, 100.025 * 0.994)
        self.assertAlmostEqual(trade.take_price, 100.025 * 1.01)
        self.assertEqual(len(eng.signals), 1)
        sig = eng.signals[0]
        self.assertTrue(sig.executed)
        self.assertEqual(sig.symbol, SYM)
        self.assertEqual(sig.timeframe, TF)
        self.assertEqual(sig.note, "Ausgeführt")
        self.assertEqual(len(events), 1)
        self.assertIsInstance(events[0], Signal)

    def test_same_candle_is_not_evaluated_twice(self):
        eng = self.make_engine()
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        self.assertEqual(self.strategy.calls, 1)
        eng.on_candles(SYM, TF, self.candles, now_ms=self.now + 1000)
        eng.on_candles(SYM, TF, self.candles, now_ms=self.now + 2000)
        self.assertEqual(self.strategy.calls, 1)
        self.assertEqual(len(eng.trades), 1)

    def test_stop_loss_closes_at_bid(self):
        eng = self.make_engine()
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        trade = eng.open_trade
        events = self.tick(99.3)  # Bid 99.275 < Stop 99.425
        self.assertIsNone(eng.open_trade)
        self.assertEqual(trade.exit_reason, "stop_loss")
        self.assertAlmostEqual(trade.exit_price, 99.3 * (1 - 0.00025))
        self.assertLess(trade.pnl, 0)
        self.assertAlmostEqual(eng.account.cash, 100.0 + trade.pnl)
        self.assertIn(trade, events)
        # Verlust ca. 0,75 % (Kurs fiel bis unter den Stop) + Gebühren
        self.assertAlmostEqual(trade.pnl, -0.0095, delta=0.0006)

    def test_take_profit_closes_at_bid(self):
        eng = self.make_engine()
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        trade = eng.open_trade
        self.tick(101.2)  # Bid 101.1747 > Take 101.025
        self.assertIsNone(eng.open_trade)
        self.assertEqual(trade.exit_reason, "take_profit")
        self.assertGreater(trade.pnl, 0)
        self.assertAlmostEqual(eng.account.cash, 100.0 + trade.pnl)

    def test_price_between_stop_and_take_keeps_position_open(self):
        eng = self.make_engine()
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        self.tick(100.2)
        self.tick(99.7)
        self.assertIsNotNone(eng.open_trade)
        self.assertEqual(len(eng.trades), 1)

    def test_sell_signal_closes_position(self):
        eng = self.make_engine()
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        self.strategy.queue.append(sell_signal())
        self.tick(100.4)
        self.assertIsNone(eng.open_trade)
        trade = eng.trades[0]
        self.assertEqual(trade.exit_reason, "signal")
        self.assertAlmostEqual(trade.exit_price, 100.4 * (1 - 0.00025))
        sell = [s for s in eng.signals if s.action == "sell"][0]
        self.assertTrue(sell.executed)
        self.assertEqual(sell.note, "Position geschlossen")

    def test_sell_signal_without_position_is_only_marked(self):
        eng = self.make_engine()
        self.strategy.queue.append(sell_signal())
        self.tick(100.0)
        self.assertEqual(eng.trades, [])
        self.assertEqual(len(eng.signals), 1)
        self.assertFalse(eng.signals[0].executed)
        self.assertIn("Keine offene Position", eng.signals[0].note)
        self.assertAlmostEqual(eng.account.cash, 100.0)

    def test_no_rebuy_while_position_open(self):
        eng = self.make_engine()
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        self.strategy.queue.append(buy_signal())
        self.tick(100.1)
        self.assertEqual(len(eng.trades), 1)
        second = [s for s in eng.signals if s.action == "buy"][1]
        self.assertFalse(second.executed)
        self.assertIn("Nachkaufen", second.note)
        self.assertAlmostEqual(eng.account.cash, 98.999)

    def test_daily_loss_limit_blocks_next_entry(self):
        eng = self.make_engine(max_daily_loss_eur=0.005)
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        self.tick(99.3)  # Stop-Loss, Verlust ca. 0.008 € > Grenze
        self.assertIsNone(eng.open_trade)
        self.strategy.queue.append(buy_signal())
        self.tick(99.4)
        self.assertEqual(len(eng.trades), 1)
        blocked = eng.signals[-1]
        self.assertFalse(blocked.executed)
        self.assertIn("Tagesverlust", blocked.note)
        state, text = eng.status(self.now)
        self.assertEqual(state, "paused")
        self.assertIn("Tagesverlust", text)

    def test_hour_limit_blocks_next_entry(self):
        eng = self.make_engine(max_trades_per_hour=1)
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        self.strategy.queue.append(sell_signal())
        self.tick(100.5)
        self.assertEqual(eng.trades[0].exit_reason, "signal")
        self.strategy.queue.append(buy_signal())
        self.tick(100.6)
        self.assertEqual(len(eng.trades), 1)
        self.assertFalse(eng.signals[-1].executed)
        self.assertIn("Stunden-Limit", eng.signals[-1].note)
        self.assertEqual(eng.status(self.now)[0], "paused")

    def test_day_limit_blocks_next_entry(self):
        eng = self.make_engine(max_trades_per_day=1, max_trades_per_hour=50)
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        self.strategy.queue.append(sell_signal())
        self.tick(100.5)
        # später am selben Tag
        later = self.now + 3 * 3_600_000
        self.strategy.queue.append(buy_signal())
        self.tick(100.6, new_now=later)
        self.assertEqual(len(eng.trades), 1)
        self.assertFalse(eng.signals[-1].executed)
        self.assertIn("Tages-Limit", eng.signals[-1].note)

    def test_insufficient_cash_blocks_entry(self):
        eng = self.make_engine(starting_balance=0.5)
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        self.assertEqual(eng.trades, [])
        self.assertFalse(eng.signals[0].executed)
        self.assertIn("Guthaben", eng.signals[0].note)

    def test_equity_invariant(self):
        eng = self.make_engine()
        self.assertAlmostEqual(eng.equity(), 100.0)
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        self.tick(100.6)
        realized = sum(t.pnl for t in eng.closed_trades)
        self.assertAlmostEqual(eng.equity(), 100.0 + realized + eng.unrealized_pnl())
        trade = eng.open_trade
        self.assertAlmostEqual(eng.equity(), eng.account.cash + trade.quantity * eng.account.bid(eng.last_price))

    def test_emergency_stop_closes_position_and_halts(self):
        eng = self.make_engine()
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        self.tick(100.2)
        trade = eng.open_trade
        closed = eng.emergency_stop(now_ms=self.now + 1000)
        self.assertIs(closed, trade)
        self.assertTrue(eng.halted)
        self.assertIsNone(eng.open_trade)
        self.assertEqual(trade.exit_reason, "not_aus")
        self.assertAlmostEqual(trade.exit_price, 100.2 * (1 - 0.00025))
        self.assertAlmostEqual(eng.account.cash, 100.0 + trade.pnl)
        state, text = eng.status(self.now)
        self.assertEqual(state, "halted")
        self.assertIn("NOT-AUS", text)

        # Nach Not-Aus: keine Auswertung, keine neuen Signale, kein Trade
        calls_before = self.strategy.calls
        signals_before = len(eng.signals)
        cash_before = eng.account.cash
        self.strategy.queue.append(buy_signal())
        self.tick(100.4)
        self.strategy.queue.append(sell_signal())
        self.tick(100.5)
        self.assertEqual(self.strategy.calls, calls_before)
        self.assertEqual(len(eng.signals), signals_before)
        self.assertEqual(len(eng.trades), 1)
        self.assertAlmostEqual(eng.account.cash, cash_before)
        self.assertIsNone(eng.open_trade)
        # Kurs wird trotzdem weiter aktualisiert (Chart bleibt live)
        self.assertEqual(eng.last_price, 100.5)

    def test_emergency_stop_without_position(self):
        eng = self.make_engine()
        self.assertIsNone(eng.emergency_stop(now_ms=self.now))
        self.assertTrue(eng.halted)
        self.assertAlmostEqual(eng.account.cash, 100.0)

    def test_emergency_stop_before_any_price(self):
        cfg = AppConfig()
        acc = PaperAccount(cfg.starting_balance, cfg.fee_rate_pct, cfg.spread_pct)
        strat = ScriptedStrategy()
        eng = TradingEngine(cfg, acc, strat, RiskManager(cfg), None)
        trade = eng.open_position(SYM, TF, 100.0, NOW)
        closed = eng.emergency_stop(now_ms=NOW + 1000)
        self.assertIs(closed, trade)
        self.assertEqual(trade.exit_reason, "not_aus")
        self.assertAlmostEqual(acc.cash, 100.0 + trade.pnl)

    def test_reset_emergency_resumes_trading(self):
        eng = self.make_engine()
        eng.emergency_stop(now_ms=self.now)
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        self.assertEqual(eng.trades, [])
        eng.reset_emergency()
        self.assertFalse(eng.halted)
        self.assertEqual(eng.status(self.now)[0], "active")
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        self.assertEqual(len(eng.trades), 1)
        self.assertIsNotNone(eng.open_trade)

    def test_force_close_for_symbol_switch(self):
        eng = self.make_engine()
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        self.tick(100.3)
        trade = eng.force_close_position(self.now, "symbol_change")
        self.assertIsNotNone(trade)
        self.assertIsNone(eng.open_trade)
        self.assertEqual(trade.exit_reason, "symbol_change")

    def test_reset_account(self):
        eng = self.make_engine()
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        with self.assertRaises(RuntimeError):
            eng.reset_account()
        self.tick(101.2)  # Take-Profit
        self.assertGreater(len(eng.trades), 0)
        eng.reset_account()
        self.assertEqual(eng.trades, [])
        self.assertEqual(eng.signals, [])
        self.assertEqual(eng.next_trade_id, 1)
        self.assertAlmostEqual(eng.account.cash, 100.0)
        self.assertIsNone(eng.open_trade)
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        self.assertEqual(eng.trades[0].id, 1)


class EnginePersistenceTests(EngineTestBase):
    def test_closed_trades_and_cash_are_restored(self):
        storage = Storage(Path(self.tmp.name))
        eng = self.make_engine(storage=storage)
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        self.tick(101.2)
        trade = eng.trades[0]
        self.assertEqual(trade.exit_reason, "take_profit")
        cash_after = eng.account.cash

        cfg = AppConfig()
        restored = build_engine(cfg, storage)
        self.assertEqual(len(restored.trades), 1)
        self.assertIsNone(restored.open_trade)
        self.assertAlmostEqual(restored.account.cash, cash_after)
        self.assertAlmostEqual(restored.trades[0].pnl, trade.pnl)
        self.assertAlmostEqual(restored.equity(), cash_after)
        self.assertEqual(restored.next_trade_id, 2)
        self.assertEqual(len(restored.signals), 1)
        self.assertTrue(restored.signals[0].executed)

    def test_open_position_survives_restart_and_stops_out(self):
        storage = Storage(Path(self.tmp.name))
        eng = self.make_engine(storage=storage)
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        trade = eng.open_trade

        restored = build_engine(AppConfig(), storage)
        self.assertIsNotNone(restored.open_trade)
        self.assertEqual(restored.open_trade.id, trade.id)
        self.assertAlmostEqual(restored.open_trade.entry_price, trade.entry_price)
        self.assertAlmostEqual(restored.open_trade.quantity, trade.quantity)
        self.assertAlmostEqual(restored.account.cash, eng.account.cash)
        self.assertIsNone(restored.last_price)

        # Nach Neustart greift der Stop-Loss weiterhin
        candles = make_candles([100.0, 100.0, 99.0], START + 100 * STEP_MS)
        restored.on_candles(SYM, TF, candles, now_ms=START + 103 * STEP_MS)
        self.assertIsNone(restored.open_trade)
        self.assertEqual(restored.trades[0].exit_reason, "stop_loss")
        self.assertAlmostEqual(restored.account.cash, 100.0 + restored.trades[0].pnl)

    def test_halted_state_and_counter_survive_restart(self):
        storage = Storage(Path(self.tmp.name))
        eng = self.make_engine(storage=storage)
        self.strategy.queue.append(buy_signal())
        self.tick(100.0)
        eng.emergency_stop(now_ms=self.now)
        restored = build_engine(AppConfig(), storage)
        self.assertTrue(restored.halted)
        self.assertEqual(len(restored.trades), 1)
        self.assertEqual(restored.trades[0].exit_reason, "not_aus")
        self.assertAlmostEqual(restored.account.cash, eng.account.cash)
        self.assertGreaterEqual(restored.next_trade_id, 2)
        self.assertEqual(restored.status(self.now)[0], "halted")
        restored.reset_emergency()
        again = build_engine(AppConfig(), storage)
        self.assertFalse(again.halted)

    def test_corrupt_files_do_not_crash_startup(self):
        storage = Storage(Path(self.tmp.name))
        storage.trades_path.write_text("{kaputt", encoding="utf-8")
        storage.state_path.write_text("[1,2,3]", encoding="utf-8")
        eng = build_engine(AppConfig(), storage)
        self.assertEqual(eng.trades, [])
        self.assertAlmostEqual(eng.account.cash, 100.0)
        self.assertFalse(eng.halted)

    def test_missing_trades_but_existing_state_is_consistent(self):
        storage = Storage(Path(self.tmp.name))
        storage.save_state({"halted": True, "next_trade_id": 7, "signals": []})
        eng = build_engine(AppConfig(), storage)
        self.assertTrue(eng.halted)
        self.assertEqual(eng.next_trade_id, 7)
        self.assertAlmostEqual(eng.account.cash, 100.0)


class EngineIntegrationTests(EngineTestBase):
    def test_real_strategy_on_wave_series(self):
        storage = Storage(Path(self.tmp.name))
        cfg = AppConfig(strategy_mode="rules", ai_veto=False)  # Standard ist Trend/DCA (braucht 201 Kerzen)
        account = PaperAccount(cfg.starting_balance, cfg.fee_rate_pct, cfg.spread_pct)
        eng = TradingEngine(cfg, account, create_strategy(cfg), RiskManager(cfg), storage)
        candles = make_candles(wave_closes(), START)
        max_open = 0
        for i in range(5, len(candles) - 1):
            prefix = candles[: i + 1]
            eng.on_candles(SYM, TF, prefix, now_ms=START + (i + 1) * STEP_MS)
            max_open = max(max_open, 1 if eng.open_trade is not None else 0)

        closed = eng.closed_trades
        self.assertGreaterEqual(len(closed), 1, "Die Wellenreihe soll mindestens einen Trade erzeugen")
        self.assertLessEqual(max_open, 1)
        self.assertGreaterEqual(len(eng.signals), 1)
        for trade in eng.trades:
            self.assertGreater(trade.entry_fee, 0)
            self.assertRegex(trade.exit_reason, "^(signal|stop_loss|take_profit|manual|not_aus|symbol_change)$")
            self.assertGreater(trade.total_fees, trade.entry_fee)
        bought_without_filter = [s for s in eng.signals if s.action == "buy" and "Nicht ausgeführt" not in s.note]
        self.assertGreaterEqual(len(bought_without_filter), len(closed))
        self.assertLessEqual(len([s for s in eng.signals if s.action == "buy" and s.executed]), len(closed) + (1 if eng.open_trade else 0))

        o = overall_stats(eng.trades)
        self.assertEqual(o.count, len(closed))
        self.assertAlmostEqual(o.net, sum(t.pnl for t in closed))
        self.assertAlmostEqual(eng.account.cash, 100.0 + o.net - (eng.open_trade.cost if eng.open_trade else 0.0))

        # Neustart: Protokoll und Kontostand bleiben identisch
        restored = build_engine(AppConfig(), storage)
        self.assertAlmostEqual(restored.account.cash, eng.account.cash)
        self.assertEqual(len(restored.trades), len(eng.trades))
        self.assertAlmostEqual(overall_stats(restored.trades).net, o.net)


def eng2_candles(n):
    return make_candles([100.0] * n, START)


if __name__ == "__main__":
    unittest.main()
