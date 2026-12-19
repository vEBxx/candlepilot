"""Tests für das neue Trading-Gehirn: Strategien, Veto, Kosten, Mindestordergröße, Vergleich."""

from __future__ import annotations

import json
import socket
import tempfile
import threading
import unittest
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from candlepilot.account import PaperAccount
from candlepilot.audit import AuditLog
from candlepilot.backtest import run_backtest
from candlepilot.compare import COMPARE_COLUMNS, compare_strategies
from candlepilot.config import AppConfig
from candlepilot.costs import cost_info, cost_summary_lines
from candlepilot.engine import TradingEngine, build_engine
from candlepilot.exchange import BinanceExchange, Fill, OkxExchange
from candlepilot.filters import check_entry_filters, loss_streak
from candlepilot.indicators import atr, atr_pct
from candlepilot.live import activate_live, evaluate_live_gate, order_size_problem
from candlepilot.lmstudio import LmVeto
from candlepilot.models import Candle, Signal
from candlepilot.risk import RiskManager
from candlepilot.strategy import (
    DonchianBreakoutStrategy,
    Strategy,
    StrategyContext,
    TrendDcaStrategy,
    create_strategy,
)
from tests.helpers import make_candles, make_trade, ms

START = ms(2026, 6, 15, 10, 0, 0)

H4 = 14_400_000
SYM = "BTC/USDT"


def h4_candles(closes, start=None, range_pct=0.5):
    start = start if start is not None else ms(2025, 1, 1, 12, 0, 0)
    out = []
    prev = closes[0]
    for i, close in enumerate(closes):
        op = prev
        hi = max(op, close) * (1 + range_pct / 100.0)
        lo = min(op, close) * (1 - range_pct / 100.0)
        out.append(Candle(time=start + i * H4, open=op, high=hi, low=lo, close=close, volume=1.0))
        prev = close
    return out


def uptrend(n=240, start=100.0, step=1.0):
    return [start + i * step for i in range(n)]


def trend_cfg(**kw):
    base = dict(strategy_mode="trend_dca", ai_veto=False, trade_filters=False, timeframe="4h", stake_eur=10.0)
    base.update(kw)
    return AppConfig(**base)


class IndicatorTests(unittest.TestCase):
    def test_atr_simple_series(self):
        candles = h4_candles([100.0] * 20, range_pct=1.0)
        # jede Kerze: high=101, low=99, TR=2 → ATR=2
        values = atr(candles, 14)
        self.assertIsNone(values[10])
        self.assertAlmostEqual(values[14], 2.0, places=6)
        self.assertAlmostEqual(values[-1], 2.0, places=6)
        self.assertAlmostEqual(atr_pct(candles, 14), 2.0, places=6)

    def test_atr_too_few_candles(self):
        candles = h4_candles([100.0] * 5)
        self.assertTrue(all(v is None for v in atr(candles, 14)))
        self.assertIsNone(atr_pct(candles, 14))
        self.assertIsNone(atr_pct([], 14))


class TrendDcaTests(unittest.TestCase):
    def test_buys_above_ema200_with_wide_stop_and_no_take(self):
        candles = h4_candles(uptrend())
        strat = TrendDcaStrategy(trend_cfg())
        sig = strat.on_candles(candles)
        self.assertIsNotNone(sig)
        self.assertEqual(sig.action, "buy")
        self.assertEqual(sig.stop_pct, 8.0)
        self.assertEqual(sig.take_pct, 0.0)
        self.assertIn("EMA 200", sig.reason)

    def test_no_signal_below_ema200_and_sell_when_position_open(self):
        closes = uptrend(230) + [330.0 - i * 1.5 for i in range(1, 120)]
        candles = h4_candles(closes)
        strat = TrendDcaStrategy(trend_cfg())
        self.assertIsNone(strat.on_candles(candles))
        trade = make_trade(1, candles[5].time, None, None, SYM)
        strat.set_context(StrategyContext(position=trade))
        sig = strat.on_candles(candles)
        self.assertIsNotNone(sig)
        self.assertEqual(sig.action, "sell")
        self.assertIn("unter EMA 200", sig.reason)

    def test_holds_while_above_ema_and_waits_for_interval(self):
        closes = uptrend(260)
        candles = h4_candles(closes)
        strat = TrendDcaStrategy(trend_cfg())
        first = strat.on_candles(candles[:240])
        self.assertIsNotNone(first)
        self.assertEqual(first.action, "buy")
        first.executed = True
        first.symbol = SYM
        first.timeframe = "4h"
        strat.note_signal_result(first)
        # 4h später: Intervall 24h noch nicht erreicht → kein neuer Kauf
        self.assertIsNone(strat.on_candles(candles[:241]))
        # Position offen, Kurs über EMA 200 → halten (kein Signal)
        trade = make_trade(1, candles[239].time, None, None, SYM)
        strat.set_context(StrategyContext(position=trade))
        self.assertIsNone(strat.on_candles(candles[:241]))

    def test_needs_201_candles_and_explains_insufficient(self):
        candles = h4_candles(uptrend(150))
        strat = TrendDcaStrategy(trend_cfg())
        self.assertIsNone(strat.on_candles(candles))
        insight = strat.explain(candles)
        self.assertEqual(insight.stance, "insufficient")
        self.assertIn("150/201", insight.headline)
        self.assertEqual(strat.ai_veto, False)

    def test_filter_block_reports_reason(self):
        candles = h4_candles(uptrend(240))
        candles[-1] = replace(candles[-1], time=ms(2025, 1, 10, 3, 0, 0))
        cfg = trend_cfg(trade_filters=True)
        strat = TrendDcaStrategy(cfg)
        self.assertIsNone(strat.on_candles(candles))
        notes = strat.take_block_notes()
        self.assertEqual(len(notes), 1)
        self.assertIn("dünne Handelsstunden", notes[0])

    def test_chop_filter_blocks_flat_market(self):
        candles = h4_candles([100.0 + (i % 2) * 0.01 for i in range(240)], range_pct=0.01)
        cfg = trend_cfg(trade_filters=True, min_atr_pct=0.5, avoid_thin_hours=False, loss_streak_pause=0)
        cfg.spread_pct = 0.05
        strat = TrendDcaStrategy(cfg)
        self.assertIsNone(strat.on_candles(candles))
        self.assertIn("Chop", strat.take_block_notes()[0])

    def test_explain_buy_stance(self):
        strat = TrendDcaStrategy(trend_cfg())
        insight = strat.explain(h4_candles(uptrend(240)))
        self.assertEqual(insight.stance, "buy")
        self.assertIn("EMA 200", insight.headline)

    def test_spread_filter(self):
        cfg = trend_cfg(trade_filters=True, max_spread_pct=0.10, avoid_thin_hours=False, loss_streak_pause=0)
        cfg.spread_pct = 0.50
        reason = check_entry_filters(cfg, h4_candles(uptrend(240)), 0, check_trend=False)
        self.assertIn("Spread zu hoch", reason)


class DonchianTests(unittest.TestCase):
    def _cfg(self, **kw):
        base = dict(strategy_mode="donchian", ai_veto=False, trade_filters=False, timeframe="4h", stake_eur=10.0)
        base.update(kw)
        return AppConfig(**base)

    def test_breakout_buy_stop_is_2_5_atr_no_take(self):
        closes = [100.0 + (i % 2) * 0.2 for i in range(30)] + [108.0]
        candles = h4_candles(closes, range_pct=1.0)
        strat = DonchianBreakoutStrategy(self._cfg())
        sig = strat.on_candles(candles)
        self.assertIsNotNone(sig)
        self.assertEqual(sig.action, "buy")
        self.assertEqual(sig.take_pct, 0.0)
        atr_now = atr(candles, 14)[-1]
        expected = 2.5 * atr_now / candles[-1].close * 100.0
        self.assertAlmostEqual(sig.stop_pct, round(expected, 4), places=3)
        self.assertIn("Donchian-Ausbruch", sig.reason)

    def test_no_buy_without_breakout(self):
        candles = h4_candles([100.0 + (i % 3) * 0.1 for i in range(40)], range_pct=1.0)
        strat = DonchianBreakoutStrategy(self._cfg())
        self.assertIsNone(strat.on_candles(candles))

    def test_trailing_stop_exit(self):
        candles = h4_candles([100.0] * 30 + [110.0, 115.0, 112.0, 108.0, 100.0], range_pct=1.0)
        trade = make_trade(1, candles[30].time, None, None, SYM)
        strat = DonchianBreakoutStrategy(self._cfg())
        strat.set_context(StrategyContext(position=trade))
        sig = strat.on_candles(candles)
        self.assertIsNotNone(sig)
        self.assertEqual(sig.action, "sell")
        self.assertTrue("Trailing" in sig.reason or "Donchian-Ausstieg" in sig.reason)

    def test_ten_bar_low_exit(self):
        closes = [100.0] * 30 + [103.0, 90.0]
        candles = h4_candles(closes, range_pct=1.0)
        trade = make_trade(1, candles[29].time, None, None, SYM)
        # Trailing-Stop sehr weit weg, damit der 10-Kerzen-Tief-Ausstieg greift
        strat = DonchianBreakoutStrategy(self._cfg(), trail_atr=50.0)
        strat.set_context(StrategyContext(position=trade))
        sig = strat.on_candles(candles)
        self.assertIsNotNone(sig)
        self.assertEqual(sig.action, "sell")
        self.assertIn("Donchian-Ausstieg", sig.reason)

    def test_needs_enough_candles(self):
        strat = DonchianBreakoutStrategy(self._cfg())
        self.assertIsNone(strat.on_candles(h4_candles([100.0] * 10)))
        self.assertEqual(strat.explain(h4_candles([100.0] * 10)).stance, "insufficient")

    def test_filters_block_breakout_and_leave_note(self):
        closes = [100.0] * 30 + [108.0]
        candles = h4_candles(closes, range_pct=1.0)
        cfg = self._cfg(trade_filters=True, loss_streak_pause=2, min_atr_pct=0.0, avoid_thin_hours=False)
        cfg.spread_pct = 0.05
        strat = DonchianBreakoutStrategy(cfg)
        strat.set_context(StrategyContext(loss_streak=2))
        self.assertIsNone(strat.on_candles(candles))
        self.assertIn("Verlusten in Folge", strat.take_block_notes()[0])


class VetoAndEngineTests(unittest.TestCase):
    def _engine(self):
        cfg = AppConfig(strategy_mode="rules", ai_veto=False, stake_eur=10.0, starting_balance=100.0)
        account = PaperAccount(cfg.starting_balance, cfg.fee_rate_pct, cfg.spread_pct)
        return TradingEngine(cfg, account, create_strategy(cfg), RiskManager(cfg), None)

    def test_signal_overrides_stop_and_no_take_profit(self):
        eng = self._engine()
        trade = eng.open_position(SYM, "1m", 100.0, START, stop_loss_pct=8.0, take_profit_pct=0.0)
        self.assertAlmostEqual(trade.stop_price, trade.entry_price * 0.92, places=6)
        self.assertEqual(trade.take_price, 0.0)

    def test_no_take_profit_keeps_position_open_on_rally(self):
        eng = self._engine()
        eng.open_position(SYM, "1m", 100.0, START, stop_loss_pct=8.0, take_profit_pct=0.0)
        eng.last_symbol, eng.last_timeframe, eng.last_price = SYM, "1m", 150.0
        eng.on_candles(SYM, "1m", [Candle(START, 100, 150, 100, 150, 1.0)], now_ms=START + 1000)
        self.assertIsNotNone(eng.open_trade)

    def test_stop_override_triggers_stop_loss(self):
        eng = self._engine()
        trade = eng.open_position(SYM, "1m", 100.0, START, stop_loss_pct=8.0, take_profit_pct=0.0)
        eng.last_symbol, eng.last_timeframe = SYM, "1m"
        eng.last_price = trade.stop_price * 0.90
        eng.on_candles(SYM, "1m", [Candle(START, 100, 100, 50, 50, 1.0)], now_ms=START + 1000)
        self.assertIsNone(eng.open_trade)
        self.assertEqual(eng.closed_trades[-1].exit_reason, "stop_loss")

    def test_loss_streak_counts_and_resets(self):
        trades = [
            make_trade(1, START, START + 1, -1.0),
            make_trade(2, START + 2, START + 3, 2.0),
            make_trade(3, START + 4, START + 5, -1.0),
            make_trade(4, START + 6, START + 7, -1.0),
        ]
        self.assertEqual(loss_streak(trades), 2)
        self.assertEqual(loss_streak(trades[:1]), 1)
        self.assertEqual(loss_streak([]), 0)

    def test_engine_strategy_context_has_loss_streak(self):
        eng = self._engine()
        eng.trades = [make_trade(1, START, START + 1, -1.0), make_trade(2, START + 2, START + 3, -2.0)]
        ctx = eng.strategy_context(SYM, "4h", START + 10)
        self.assertEqual(ctx.loss_streak, 2)

    def test_veto_blocks_buy_with_reason_in_audit(self):
        class BuyOnce(Strategy):
            name = "Testkauf"

            def on_candles(self, candles):
                return Signal(action="buy", time=candles[-1].time, price=candles[-1].close, reason="Test")

        class FakeVeto:
            def review(self, signal, candles=None):
                return False, "Seitwärtsmarkt, Risiko zu hoch"

        cfg = AppConfig(strategy_mode="rules", ai_veto=True, stake_eur=10.0, starting_balance=100.0)
        account = PaperAccount(cfg.starting_balance, cfg.fee_rate_pct, cfg.spread_pct)
        eng = TradingEngine(cfg, account, BuyOnce(), RiskManager(cfg), None, veto=FakeVeto())
        with tempfile.TemporaryDirectory() as tmp:
            eng.audit = AuditLog(Path(tmp) / "audit.jsonl")
            candles = make_candles([100.0] * 100, START)
            eng.last_closed["1m"] = candles[-2].time
            signal = eng.evaluate_at(SYM, "1m", candles, 100.0, START + 100 * 60_000)
            self.assertIsNotNone(signal)
            self.assertFalse(signal.executed)
            self.assertTrue(signal.note.startswith("Kein Trade: KI-Veto – Seitwärtsmarkt"))
            self.assertEqual(eng.last_block_reason, signal.note)
            self.assertIsNone(eng.open_trade)
            self.assertTrue(any(e.get("event") == "risk_reject" and e.get("result") == "blocked" for e in eng.audit.read(20)))

    def test_veto_allows_buy_when_ok(self):
        class BuyOnce(Strategy):
            name = "Testkauf"

            def on_candles(self, candles):
                return Signal(action="buy", time=candles[-1].time, price=candles[-1].close, reason="Test")

        class OkVeto:
            def review(self, signal, candles=None):
                return True, "ok"

        cfg = AppConfig(strategy_mode="rules", ai_veto=True, stake_eur=10.0, starting_balance=100.0)
        account = PaperAccount(cfg.starting_balance, cfg.fee_rate_pct, cfg.spread_pct)
        eng = TradingEngine(cfg, account, BuyOnce(), RiskManager(cfg), None, veto=OkVeto())
        candles = make_candles([100.0] * 100, START)
        eng.last_closed["1m"] = candles[-2].time
        signal = eng.evaluate_at(SYM, "1m", candles, 100.0, START + 100 * 60_000)
        self.assertTrue(signal.executed)
        self.assertIsNotNone(eng.open_trade)

    def test_build_engine_sets_veto_only_for_rule_strategies(self):
        for mode, expected in (("trend_dca", True), ("donchian", True), ("rules", True), ("lmstudio", False)):
            eng = build_engine(AppConfig(strategy_mode=mode, ai_veto=True), None)
            self.assertEqual(eng.veto is not None, expected, mode)
        strat = create_strategy(AppConfig(strategy_mode="rules", ai_veto=False))
        self.assertFalse(getattr(strat, "ai_veto", False))

    def test_signal_roundtrip_with_overrides(self):
        sig = Signal(action="buy", time=START, price=100.0, reason="x", stop_pct=2.5, take_pct=0.0)
        restored = Signal.from_dict(sig.to_dict())
        self.assertEqual(restored.stop_pct, 2.5)
        self.assertEqual(restored.take_pct, 0.0)
        self.assertEqual(
            Signal.from_dict({"action": "buy", "time": 1, "price": 2, "reason": "x", "unbekannt": 9}).action, "buy"
        )


class FakeLmServer:
    def __init__(self):
        self.model = "model-a"
        self.reply = '{"allow": true, "reason": "Trend intakt"}'
        self.status = 200
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def _send(self, code, payload):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.endswith("/models"):
                    self._send(outer.status, {"data": [{"id": outer.model}]})
                else:
                    self._send(404, {})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0) or 0)
                self.rfile.read(length)
                if outer.status != 200:
                    self._send(outer.status, {"error": "kaputt"})
                    return
                self._send(200, {"choices": [{"message": {"content": outer.reply}}]})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class LmVetoTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeLmServer()
        self.addCleanup(self.fake.close)
        self.cfg = AppConfig(strategy_mode="rules", ai_veto=True, lm_base_url=self.fake.url, lm_timeout=2.0)
        self.veto = LmVeto(self.cfg)
        self.signal = Signal(action="buy", time=START, price=100.0, reason="Test")

    def test_allow_true_permits_trade(self):
        allowed, reason = self.veto.review(self.signal)
        self.assertTrue(allowed)
        self.assertEqual(reason, "Trend intakt")

    def test_allow_false_vetoes_with_reason(self):
        self.fake.reply = '{"allow": false, "reason": "Abwärtstrend, kein Kauf"}'
        allowed, reason = self.veto.review(self.signal)
        self.assertFalse(allowed)
        self.assertIn("Abwärtstrend", reason)

    def test_invalid_json_is_veto(self):
        self.fake.reply = "Ich glaube ja."
        allowed, reason = self.veto.review(self.signal)
        self.assertFalse(allowed)
        self.assertIn("ungültige KI-Antwort", reason)

    def test_allow_not_bool_is_veto(self):
        self.fake.reply = '{"allow": "ja", "reason": "x"}'
        allowed, reason = self.veto.review(self.signal)
        self.assertFalse(allowed)
        self.assertIn("ungültige KI-Antwort", reason)

    def test_server_unreachable_is_veto(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        free_port = sock.getsockname()[1]
        sock.close()
        cfg = AppConfig(
            strategy_mode="rules", ai_veto=True, lm_base_url=f"http://127.0.0.1:{free_port}/v1", lm_timeout=1.0
        )
        veto = LmVeto(cfg)
        allowed, reason = veto.review(self.signal)
        self.assertFalse(allowed)
        self.assertIn("ungültige KI-Antwort", reason)

    def test_model_change_is_veto(self):
        allowed, _ = self.veto.review(self.signal)
        self.assertTrue(allowed)
        self.fake.model = "model-b"
        allowed, reason = self.veto.review(self.signal)
        self.assertFalse(allowed)
        self.assertIn("Modellwechsel", reason)
        allowed, _ = self.veto.review(self.signal)
        self.assertFalse(allowed)


class CostTests(unittest.TestCase):
    def test_default_cost_ratio_matches_research(self):
        cfg = AppConfig(timeframe="1m")
        info = cost_info(cfg)
        self.assertAlmostEqual(info.roundtrip_pct, 0.25, places=6)  # 2×0,10 + 0,05
        self.assertAlmostEqual(info.cost_share_of_stop_pct, 0.25 / 0.60 * 100.0, places=4)
        self.assertAlmostEqual(info.breakeven_win_rate_pct, (0.60 + 0.25) / 1.60 * 100.0, places=4)
        self.assertGreaterEqual(len(info.warnings), 2)
        self.assertTrue(any("Stop-Loss-Risikos" in w for w in info.warnings))
        self.assertTrue(any("Gewinnschwelle" in w for w in info.warnings))

    def test_cost_with_slippage_and_sane_settings_without_warning(self):
        cfg = AppConfig(
            timeframe="4h", fee_rate_pct=0.10, spread_pct=0.05, stop_loss_pct=5.0, take_profit_pct=5.0,
            max_trades_per_hour=2,
        )
        info = cost_info(cfg, slippage_pct=0.10)
        self.assertAlmostEqual(info.roundtrip_pct, 0.45, places=6)  # 2×0,10 + 0,05 + 2×0,10
        self.assertAlmostEqual(info.cost_share_of_stop_pct, 9.0, places=4)
        self.assertEqual(info.warnings, ())

    def test_cost_summary_lines(self):
        lines = cost_summary_lines(AppConfig(timeframe="1m"))
        self.assertTrue(any("Hin-und-Rück" in line for line in lines))
        self.assertTrue(any("Gewinnschwelle" in line for line in lines))

    def test_high_trade_frequency_warns(self):
        cfg = AppConfig(timeframe="4h", max_trades_per_hour=12, stop_loss_pct=5.0, take_profit_pct=5.0)
        info = cost_info(cfg)
        self.assertTrue(any("Trades pro Stunde" in w for w in info.warnings))

    def test_backtest_report_contains_cost_ratio(self):
        candles = h4_candles(uptrend(400) + [400.0 - i * 0.5 for i in range(1, 150)], range_pct=1.0)
        cfg = trend_cfg(trade_filters=False)
        report = run_backtest(candles, cfg, SYM, "4h", slippage_pct=0.10, folds=1)
        self.assertAlmostEqual(report.cost_roundtrip_pct, 0.45, places=6)
        self.assertGreater(report.cost_share_stop_pct, 0)
        self.assertIsInstance(report.cost_warnings, tuple)


class MinOrderTests(unittest.TestCase):
    def test_order_size_problem_below_min_notional_suggests_minimum(self):
        cfg = AppConfig(stake_eur=1.0)
        ok, problem = order_size_problem(cfg, {"min_notional": 5.0, "min_qty": 0.0})
        self.assertFalse(ok)
        self.assertIn("Mindestordergröße", problem)
        self.assertIn("mindestens 5.00 €", problem)

    def test_order_size_problem_min_qty(self):
        cfg = AppConfig(stake_eur=10.0)
        ok, problem = order_size_problem(cfg, {"min_notional": 5.0, "min_qty": 0.001}, price=100_000.0)
        self.assertFalse(ok)
        self.assertIn("Mindestmenge", problem)
        self.assertIn("100.00 €", problem)
        ok2, problem2 = order_size_problem(cfg, {"min_notional": 5.0, "min_qty": 0.0001}, price=100_000.0)
        self.assertTrue(ok2)
        self.assertEqual(problem2, "")

    def test_gate_shows_size_item_when_exchange_info_given(self):
        from candlepilot.secrets import EncryptedFileStore

        with tempfile.TemporaryDirectory() as tmp:
            store = EncryptedFileStore(Path(tmp))
            cfg = AppConfig(stake_eur=1.0, live_exchange="binance")
            gate = evaluate_live_gate(cfg, store, exchange_info={"min_notional": 5.0})
            size_items = [item for item in gate.items if item.key == "size"]
            self.assertEqual(len(size_items), 1)
            self.assertFalse(size_items[0].ok)
            self.assertIn("mindestens 5.00 €", size_items[0].detail)
            self.assertFalse(gate.ok)
            cfg_big = replace(cfg, stake_eur=10.0)
            gate2 = evaluate_live_gate(cfg_big, store, exchange_info={"min_notional": 5.0})
            size2 = [item for item in gate2.items if item.key == "size"][0]
            self.assertTrue(size2.ok)


class FakeSizeExchange:
    """Fake-Börse mit Mindestordergröße; zeichnet jede Order auf."""

    name = "binance"
    label = "Fake Binance"
    key = "binance"

    def __init__(self, info=None):
        self.info = info or {"min_notional": 5.0, "min_qty": 0.001, "qty_step": 0.0001}
        self.buy_calls = []
        self.price = 6000.0

    def min_order_info(self, symbol):
        return dict(self.info)

    def market_buy(self, symbol, quote_amount):
        self.buy_calls.append((symbol, quote_amount))
        qty = quote_amount / self.price
        return Fill(order_id="1", filled_qty=qty, avg_price=self.price, quote_amount=quote_amount, fee_quote=0.01)

    def market_sell(self, symbol, base_qty):
        return Fill(order_id="2", filled_qty=base_qty, avg_price=self.price, quote_amount=base_qty * self.price)

    def base_balance(self, symbol):
        return 0.0


class EngineMinOrderTests(unittest.TestCase):
    def _engine(self, stake, exchange, tmp):
        cfg = AppConfig(
            strategy_mode="rules", ai_veto=False, stake_eur=stake, starting_balance=100.0, live_exchange="binance"
        )
        account = PaperAccount(cfg.starting_balance, cfg.fee_rate_pct, cfg.spread_pct)
        eng = TradingEngine(cfg, account, create_strategy(cfg), RiskManager(cfg), None)
        eng.audit = AuditLog(Path(tmp) / "audit.jsonl")
        eng.mode = "live"
        eng.exchange = exchange
        eng.last_symbol, eng.last_timeframe, eng.last_price = SYM, "4h", exchange.price
        return eng

    def test_too_small_stake_never_sends_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            ex = FakeSizeExchange()
            eng = self._engine(1.0, ex, tmp)
            sig = Signal(action="buy", time=START, price=ex.price, reason="Test", symbol=SYM, timeframe="4h")
            sig = eng._handle_signal(sig, START)
            self.assertFalse(sig.executed)
            self.assertEqual(ex.buy_calls, [])
            self.assertTrue(sig.note.startswith("Kein Trade:"))
            self.assertIn("Mindestordergröße", sig.note)
            entries = eng.audit.read(10)
            self.assertTrue(any(e.get("event") == "risk_reject" for e in entries))

    def test_min_qty_blocks_and_no_order_sent(self):
        with tempfile.TemporaryDirectory() as tmp:
            ex = FakeSizeExchange(info={"min_notional": 5.0, "min_qty": 0.01, "qty_step": 0.001})
            ex.price = 60_000.0
            eng = self._engine(10.0, ex, tmp)  # 10/60000 = 0,000167 < 0,01
            sig = Signal(action="buy", time=START, price=ex.price, reason="Test", symbol=SYM, timeframe="4h")
            sig = eng._handle_signal(sig, START)
            self.assertFalse(sig.executed)
            self.assertEqual(ex.buy_calls, [])
            self.assertIn("Mindestmenge", sig.note)

    def test_valid_stake_sends_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            ex = FakeSizeExchange()
            eng = self._engine(10.0, ex, tmp)  # 10/6000 = 0,00167 ≥ 0,001
            sig = Signal(action="buy", time=START, price=ex.price, reason="Test", symbol=SYM, timeframe="4h")
            sig = eng._handle_signal(sig, START)
            self.assertTrue(sig.executed)
            self.assertEqual(len(ex.buy_calls), 1)
            self.assertIsNotNone(eng.open_trade)

    def test_activate_live_blocks_small_stake_with_fake_exchange(self):
        from candlepilot.backtest import backtest_signature
        from candlepilot.secrets import EncryptedFileStore

        with tempfile.TemporaryDirectory() as tmp:
            store = EncryptedFileStore(Path(tmp) / "sec")
            store.set_keys("binance", "KEY1234567890", "SECRET1234567890")
            cfg = AppConfig(
                stake_eur=1.0, live_exchange="binance", risk_limits_confirmed=True,
                strategy_mode="rules", ai_veto=False,
            )
            cfg = replace(cfg, backtest_pass_signature=backtest_signature(cfg), backtest_pass_time=START)
            ex = FakeSizeExchange()
            eng = build_engine(replace(cfg), None)
            ok, msg = activate_live(
                cfg, store, eng, None, confirmed=True, now_ms=START,
                exchange_factory=lambda *a, **k: ex,
            )
            self.assertFalse(ok)
            self.assertIn("Mindestordergröße", msg)
            self.assertEqual(ex.buy_calls, [])
            self.assertEqual(eng.mode, "test")

    def test_min_order_info_parsing_binance_and_okx_with_fake_server(self):
        payloads = {
            "/api/v3/exchangeInfo": {
                "symbols": [{"filters": [
                    {"filterType": "LOT_SIZE", "minQty": "0.00010000", "stepSize": "0.00001000"},
                    {"filterType": "NOTIONAL", "minNotional": "5.00000000"},
                    {"filterType": "MIN_NOTIONAL", "minNotional": "6.00000000"},
                ]}]
            },
            "/api/v5/public/instruments": {
                "code": "0", "data": [{"minSz": "0.00001", "lotSz": "0.00001"}]
            },
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                path = self.path.split("?")[0]
                data = payloads.get(path, {})
                body = json.dumps(data).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        binance = BinanceExchange("k", "s", base_url=base, timeout=2.0)
        info = binance.min_order_info("BTC/USDT")
        self.assertAlmostEqual(info["min_notional"], 6.0, places=6)
        self.assertAlmostEqual(info["min_qty"], 0.0001, places=8)
        self.assertAlmostEqual(info["qty_step"], 0.00001, places=8)
        okx = OkxExchange("k", "s", "p", base_url=base, timeout=2.0)
        oinfo = okx.min_order_info("BTC/USDT")
        self.assertAlmostEqual(oinfo["min_qty"], 0.00001, places=8)
        self.assertAlmostEqual(oinfo["qty_step"], 0.00001, places=8)
        self.assertAlmostEqual(oinfo["min_notional"], 5.0, places=6)


class StrategyComparisonTests(unittest.TestCase):
    def _series(self):
        closes = []
        for wave in range(6):
            base = 100.0 + wave * 12.0
            closes += [base + i * 0.8 for i in range(40)]
            closes += [base + 32.0 - i * 0.7 for i in range(25)]
        return h4_candles(closes, range_pct=1.0)

    def _cfg(self):
        return AppConfig(
            stake_eur=10.0, starting_balance=100.0, fee_rate_pct=0.10, spread_pct=0.05,
            stop_loss_pct=2.5, take_profit_pct=5.0, max_trades_per_hour=50, max_trades_per_day=50,
            ai_veto=False, trade_filters=True, avoid_thin_hours=False, min_atr_pct=0.05,
            loss_streak_pause=0, timeframe="4h", strategy_mode="trend_dca",
        )

    def test_comparison_table_has_all_variants_and_columns(self):
        candles = self._series()
        rows = compare_strategies(candles, self._cfg(), SYM, "4h", slippage_pct=0.10, folds=1)
        self.assertEqual(len(rows), 4)
        self.assertEqual([r["modus"] for r in rows], ["trend_dca", "donchian", "rules", "rules_veto"])
        for row in rows:
            for col in COMPARE_COLUMNS:
                self.assertIn(col, row)
            self.assertIsInstance(row["test_trades"], int)
            self.assertIsInstance(row["warnungen"], list)
        veto_row = [r for r in rows if r["modus"] == "rules_veto"][0]
        self.assertEqual(veto_row["test_trades"], 0)
        self.assertGreater(rows[0]["test_trades"], 0)
        json.dumps(rows)

    def test_invalid_config_values_are_sanitized(self):
        cfg = AppConfig()
        cfg.apply_dict({
            "strategy_mode": "kaputt",
            "loss_streak_pause": -5,
            "max_spread_pct": 999,
            "min_atr_pct": -3,
            "ai_veto": "ja",
        })
        cfg._sanitize()
        self.assertEqual(cfg.strategy_mode, "trend_dca")
        self.assertEqual(cfg.loss_streak_pause, 0)
        self.assertLessEqual(cfg.max_spread_pct, 5.0)
        self.assertEqual(cfg.min_atr_pct, 0.0)
        self.assertTrue(cfg.ai_veto)
        cfg2 = AppConfig()
        cfg2.apply_dict({"strategy_mode": "donchian", "ai_veto": False, "avoid_thin_hours": False})
        self.assertEqual(cfg2.strategy_mode, "donchian")
        self.assertFalse(cfg2.ai_veto)
        self.assertFalse(cfg2.avoid_thin_hours)

    def test_new_timeframes_supported(self):
        from candlepilot.market_data import TIMEFRAME_MS, TIMEFRAME_SECONDS

        self.assertEqual(TIMEFRAME_MS["1h"], 3_600_000)
        self.assertEqual(TIMEFRAME_MS["4h"], 14_400_000)
        self.assertEqual(TIMEFRAME_SECONDS["4h"], 14_400)
        cfg = AppConfig(timeframe="1h")
        cfg._sanitize()
        self.assertEqual(cfg.timeframe, "1h")


if __name__ == "__main__":
    unittest.main()
