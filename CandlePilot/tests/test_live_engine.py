"""Tests für den Live-Order-Weg der Engine mit einer Fake-Börse (ohne Netzwerk).

Geprüft: Order senden, Risiko-Ablehnung, Fehler, Zeitüberschreitung, Teilausführung,
Stop-Loss/Take-Profit im Live-Modus, Not-Aus, Abgleich/Wiederanlauf mit offener Position,
kein Doppelkauf, Audit-Log (KI-Entscheidung, Risiko-Ablehnung, Order, Moduswechsel).
"""

import tempfile
import unittest
from pathlib import Path

from candlepilot.account import PaperAccount
from candlepilot.audit import AuditLog
from candlepilot.config import AppConfig
from candlepilot.engine import TradingEngine
from candlepilot.exchange import ExchangeError, Fill
from candlepilot.lmstudio import LmStudioStrategy
from candlepilot.models import Signal
from candlepilot.risk import RiskManager
from candlepilot.storage import Storage
from candlepilot.strategy import Strategy
from tests.helpers import make_candles, ms
from tests.test_lmstudio import FakeClient, ok_json

SYM = "BTC/USDT"
TF = "1m"
START = ms(2026, 6, 15, 10, 0, 0)
NOW = ms(2026, 6, 15, 10, 5, 0)


class FakeExchange:
    """Fake-Börse auf Client-Ebene. Zeichnet alle Aufrufe auf, kein Netzwerk."""

    label = "Fake-Börse"

    def __init__(self):
        self.buy_calls: list[tuple[str, float]] = []
        self.sell_calls: list[tuple[str, float]] = []
        self.balance_calls = 0
        self.buy_error: Exception | None = None
        self.sell_error: Exception | None = None
        self.balance_error: Exception | None = None
        self.buy_fill: Fill | None = None
        self.sell_fill: Fill | None = None
        self.balance = 0.0

    def market_buy(self, symbol, quote_amount):
        self.buy_calls.append((symbol, quote_amount))
        if self.buy_error is not None:
            raise self.buy_error
        if self.buy_fill is not None:
            return self.buy_fill
        price = 100.0
        return Fill(order_id="B1", filled_qty=quote_amount / price, avg_price=price, quote_amount=quote_amount, status="FILLED")

    def market_sell(self, symbol, base_qty):
        self.sell_calls.append((symbol, base_qty))
        if self.sell_error is not None:
            raise self.sell_error
        if self.sell_fill is not None:
            return self.sell_fill
        price = 101.0
        return Fill(order_id="S1", filled_qty=base_qty, avg_price=price, quote_amount=base_qty * price, status="FILLED")

    def base_balance(self, symbol):
        self.balance_calls += 1
        if self.balance_error is not None:
            raise self.balance_error
        return self.balance


class ScriptedStrategy(Strategy):
    name = "Testplan"

    def __init__(self, actions):
        self.actions = list(actions)
        self.calls = 0
        self.results: list[Signal] = []

    def on_candles(self, candles):
        self.calls += 1
        if not self.actions:
            return None
        action = self.actions.pop(0)
        if action is None:
            return None
        return Signal(action, candles[-1].time, candles[-1].close, f"Test {action}")

    def note_signal_result(self, signal):
        self.results.append(signal)


def live_config(**overrides):
    values = dict(
        symbol=SYM, timeframe=TF, starting_balance=100.0, stake_eur=1.0,
        fee_rate_pct=0.10, spread_pct=0.05, stop_loss_pct=0.6, take_profit_pct=1.0,
        max_daily_loss_eur=3.0, max_trades_per_hour=5, max_trades_per_day=20,
    )
    values.update(overrides)
    return AppConfig(**values)


class LiveEngineCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.storage = Storage(self.tmp / "data")
        self.audit = AuditLog(self.tmp / "audit.jsonl")

    def tearDown(self):
        self._tmp.cleanup()

    def make_engine(self, actions=(), exchange=None, config=None, strategy=None):
        cfg = config or live_config()
        self.cfg = cfg
        exch = exchange if exchange is not None else FakeExchange()
        strat = strategy or ScriptedStrategy(actions)
        account = PaperAccount(cfg.starting_balance, cfg.fee_rate_pct, cfg.spread_pct)
        engine = TradingEngine(cfg, account, strat, RiskManager(cfg), self.storage)
        engine.audit = self.audit
        engine.exchange = exch
        engine.mode = "live"
        engine.live_needs_reconcile = False
        self.strategy = strat
        return engine, exch

    def signal(self, engine, action, price=100.0, now=NOW):
        candles = make_candles([price] * 3, START)
        engine.last_price = price
        engine.last_symbol = SYM
        engine.last_timeframe = TF
        signal = Signal(action, candles[-1].time, price, f"Test {action}", SYM, TF)
        return engine._handle_signal(signal, now)

    def open_live_trade(self, engine, exch, qty=0.01, price=100.0):
        signal = self.signal(engine, "buy", price)
        self.assertTrue(signal.executed, signal.note)
        return engine.open_trade

    def events(self, event=None):
        return [e for e in self.audit.read(200) if event is None or e["event"] == event]


# ---------------------------------------------------------------------------- Kauf/Verkauf
class LiveOrderTests(LiveEngineCase):
    def test_live_buy_sends_order_and_records_real_fill(self):
        engine, exch = self.make_engine(["buy"])
        fill = Fill(order_id="B7", filled_qty=0.0105, avg_price=95.238, quote_amount=1.0, fee_quote=0.0)
        exch.buy_fill = fill
        candles = make_candles([100.0] * 4, START)
        signal = engine._evaluate(SYM, TF, candles, NOW)
        self.assertEqual(exch.buy_calls, [(SYM, 1.0)])
        self.assertTrue(signal.executed)
        self.assertIn("B7", signal.note)
        trade = engine.open_trade
        self.assertIsNotNone(trade)
        self.assertAlmostEqual(trade.quantity, 0.0105)
        self.assertAlmostEqual(trade.entry_price, 95.238)
        self.assertAlmostEqual(trade.stake_eur, 1.0)
        self.assertAlmostEqual(trade.stop_price, 95.238 * (1 - 0.006))
        self.assertAlmostEqual(trade.take_price, 95.238 * (1 + 0.01))
        self.assertAlmostEqual(engine.account.cash, 100.0 - 0.0105 * 95.238)
        kinds = [(e["event"], e["result"]) for e in self.events()]
        self.assertIn(("ai_decision", "signal"), kinds)
        self.assertIn(("order", "ok"), kinds)
        order = [e for e in self.events("order") if e["result"] == "ok"][0]
        self.assertEqual(order["mode"], "live")
        self.assertIn("B7", order["reason"])

    def test_risk_reject_sends_no_order(self):
        engine, exch = self.make_engine(["buy"])
        engine.halted = True
        candles = make_candles([100.0] * 4, START)
        signal = engine._evaluate(SYM, TF, candles, NOW)
        self.assertFalse(signal.executed)
        self.assertEqual(exch.buy_calls, [])
        self.assertIsNone(engine.open_trade)
        rejects = self.events("risk_reject")
        self.assertEqual(len(rejects), 1)
        self.assertEqual(rejects[0]["result"], "blocked")
        self.assertIn("Not-Aus", rejects[0]["reason"])
        self.assertEqual(exch.sell_calls, [])

    def test_buy_error_no_trade_clear_message_and_no_retry(self):
        engine, exch = self.make_engine(["buy", "buy"])
        exch.buy_error = ExchangeError("Börse lehnt die Anfrage ab: Account has insufficient balance (Code -2010)", "rejected")
        candles = make_candles([100.0] * 4, START)
        signal = engine._evaluate(SYM, TF, candles, NOW)
        self.assertFalse(signal.executed)
        self.assertIn("Börsenfehler", signal.note)
        self.assertIn("insufficient balance", signal.note)
        self.assertIn("insufficient balance", engine.last_live_error)
        self.assertIsNone(engine.open_trade)
        self.assertEqual(len(engine.trades), 0)
        self.assertEqual(len(exch.buy_calls), 1)
        order = self.events("order")[0]
        self.assertEqual(order["result"], "error")
        self.assertIn("Kauf", order["reason"])
        # erneutes Verarbeiten derselben Kerze löst keine neue Order aus
        engine.on_candles(SYM, TF, [*candles, candles[-1]], NOW + 1000)
        self.assertEqual(len(exch.buy_calls), 1)

    def test_buy_timeout_keeps_position_consistent_then_reconcile_adopts(self):
        engine, exch = self.make_engine(["buy"])
        exch.buy_error = ExchangeError("Zeitüberschreitung bei der Börsen-Anfrage", "timeout")
        signal = self.signal(engine, "buy", 100.0)
        self.assertFalse(signal.executed)
        self.assertIn("Zeitüberschreitung", signal.note)
        self.assertIsNone(engine.open_trade)
        self.assertEqual(len(exch.buy_calls), 1)
        # Die Börse hat die Order trotzdem ausgeführt: Abgleich übernimmt die Position, ohne neu zu kaufen
        exch.buy_error = None
        exch.balance = 0.01
        ok, msg = engine.reconcile_live(NOW + 5000)
        self.assertTrue(ok, msg)
        self.assertIsNotNone(engine.open_trade)
        self.assertAlmostEqual(engine.open_trade.quantity, 0.01)
        self.assertEqual(len(exch.buy_calls), 1)
        self.assertIn("übernommen", msg)
        self.assertIn("nicht doppelt", msg.lower())

    def test_partial_fill_buy_uses_only_filled_amount(self):
        engine, exch = self.make_engine(["buy"])
        exch.buy_fill = Fill(order_id="B2", filled_qty=0.005, avg_price=100.0, quote_amount=0.5, status="PARTIALLY_FILLED", partial=True)
        signal = self.signal(engine, "buy", 100.0)
        self.assertTrue(signal.executed)
        self.assertIn("Teilausführung", signal.note)
        trade = engine.open_trade
        self.assertAlmostEqual(trade.quantity, 0.005)
        self.assertAlmostEqual(trade.stake_eur, 0.5)
        self.assertEqual(len(exch.buy_calls), 1)
        # neues Kaufsignal: Risiko lehnt ab (Position offen), keine zweite Order
        second = self.signal(engine, "buy", 100.0, NOW + 1000)
        self.assertFalse(second.executed)
        self.assertEqual(len(exch.buy_calls), 1)

    def test_live_sell_on_signal(self):
        engine, exch = self.make_engine(["buy", "sell"])
        engine._evaluate(SYM, TF, make_candles([100.0] * 3, START), NOW)
        trade = engine.open_trade
        qty = trade.quantity
        exch.sell_fill = Fill(order_id="S9", filled_qty=qty, avg_price=101.0, quote_amount=qty * 101.0, fee_quote=0.001)
        signal = engine._evaluate(SYM, TF, make_candles([100.0] * 3, START), NOW + 60_000)
        self.assertTrue(signal.executed)
        self.assertIn("S9", signal.note)
        self.assertEqual(exch.sell_calls, [(SYM, qty)])
        self.assertIsNone(engine.open_trade)
        self.assertAlmostEqual(trade.exit_price, 101.0)
        self.assertAlmostEqual(trade.exit_reason, "signal")
        expected_pnl = qty * 101.0 - 0.001 - qty * 100.0
        self.assertAlmostEqual(trade.pnl, expected_pnl)
        orders = [e for e in self.events("order") if "Verkaufsorder" in e["reason"]]
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]["result"], "ok")
        self.assertIn("S9", orders[0]["reason"])

    def test_live_sell_error_keeps_position_and_does_not_retry(self):
        engine, exch = self.make_engine(["buy", "sell"])
        engine._evaluate(SYM, TF, make_candles([100.0] * 3, START), NOW)
        trade = engine.open_trade
        qty = trade.quantity
        exch.sell_error = ExchangeError("Börse nicht erreichbar (Verbindung fehlgeschlagen)", "connection")
        signal = engine._evaluate(SYM, TF, make_candles([100.0] * 3, START), NOW + 60_000)
        self.assertFalse(signal.executed)
        self.assertIn("Börsenfehler", signal.note)
        self.assertIs(engine.open_trade, trade)
        self.assertAlmostEqual(engine.open_trade.quantity, qty)
        self.assertIsNone(trade.exit_time)
        self.assertIn("nicht erreichbar", engine.last_live_error)
        self.assertEqual(len(exch.sell_calls), 1)
        self.assertEqual(self.events("order")[0]["result"], "error")


# ---------------------------------------------------------------------------- Stop/Take/Not-Aus
class LiveProtectiveExitTests(LiveEngineCase):
    def test_stop_loss_sends_real_sell(self):
        engine, exch = self.make_engine()
        trade = self.open_live_trade(engine, exch, price=100.0)
        stop_price = trade.stop_price
        engine.last_closed = {}
        candles = make_candles([100.0] * 42 + [stop_price - 0.5], START)
        events = engine.on_candles(SYM, TF, candles, NOW)
        self.assertEqual(len(exch.sell_calls), 1)
        self.assertIsNone(engine.open_trade)
        self.assertEqual(trade.exit_reason, "stop_loss")
        self.assertTrue(any(getattr(e, "id", None) == trade.id for e in events))

    def test_take_profit_sends_real_sell(self):
        engine, exch = self.make_engine()
        trade = self.open_live_trade(engine, exch, price=100.0)
        take_price = trade.take_price
        candles = make_candles([100.0] * 42 + [take_price + 0.5], START)
        engine.on_candles(SYM, TF, candles, NOW)
        self.assertEqual(len(exch.sell_calls), 1)
        self.assertIsNone(engine.open_trade)
        self.assertEqual(trade.exit_reason, "take_profit")

    def test_stop_loss_sell_error_keeps_position_and_blocks_blind_retry(self):
        engine, exch = self.make_engine()
        trade = self.open_live_trade(engine, exch, price=100.0)
        exch.sell_error = ExchangeError("Zeitüberschreitung bei der Börsen-Anfrage", "timeout")
        stop_price = trade.stop_price
        candles = make_candles([100.0] * 42 + [stop_price - 0.5], START)
        engine.on_candles(SYM, TF, candles, NOW)
        self.assertEqual(len(exch.sell_calls), 1)
        self.assertIs(engine.open_trade, trade)
        self.assertTrue(engine._live_exit_blocked)
        self.assertIn("Zeitüberschreitung", engine.last_live_error)
        # nächste Kerze weiter unter dem Stop: KEIN blinder Retry
        engine.on_candles(SYM, TF, make_candles([stop_price - 1.0], START + 60_000), NOW + 60_000)
        self.assertEqual(len(exch.sell_calls), 1)
        self.assertIs(engine.open_trade, trade)
        # manuelles Schließen versucht es wieder und klappt, wenn die Börse antwortet
        exch.sell_error = None
        closed = engine.force_close_position(NOW + 120_000, reason="manual")
        self.assertIs(closed, trade)
        self.assertIsNone(engine.open_trade)
        self.assertEqual(len(exch.sell_calls), 2)
        self.assertFalse(engine._live_exit_blocked)
        self.assertEqual(engine.last_live_error, "")

    def test_emergency_stop_works_without_strategy_and_sells_live(self):
        engine, exch = self.make_engine()
        self.open_live_trade(engine, exch, price=100.0)
        calls_before = self.strategy.calls
        closed = engine.emergency_stop(NOW + 1000)
        self.assertIsNotNone(closed)
        self.assertTrue(engine.halted)
        self.assertEqual(len(exch.sell_calls), 1)
        self.assertIsNone(engine.open_trade)
        self.assertEqual(closed.exit_reason, "not_aus")
        self.assertEqual(self.strategy.calls, calls_before)  # Not-Aus fragt die Strategie nicht
        events = {e["event"] for e in self.events()}
        self.assertIn("not_aus", events)
        self.assertIn("order", events)

    def test_emergency_stop_failure_keeps_position_open_and_halted(self):
        engine, exch = self.make_engine()
        trade = self.open_live_trade(engine, exch, price=100.0)
        exch.sell_error = ExchangeError("Börse lehnt die Anfrage ab: Market is closed", "rejected")
        closed = engine.emergency_stop(NOW + 1000)
        self.assertIsNone(closed)
        self.assertTrue(engine.halted)
        self.assertIs(engine.open_trade, trade)
        self.assertIn("Market is closed", engine.last_live_error)
        self.assertEqual(len(exch.sell_calls), 1)
        engine.reset_emergency()
        self.assertFalse(engine.halted)
        self.assertFalse(engine._live_exit_blocked)
        self.assertIs(engine.open_trade, trade)


# ---------------------------------------------------------------------------- Abgleich/Wiederanlauf
class LiveReconcileTests(LiveEngineCase):
    def open_trade_on_disk(self, engine, exch, price=100.0):
        qty = 0.01
        exch.balance_error = None
        trade = self.open_live_trade(engine, exch, price=price)
        return trade

    def test_reconcile_confirms_open_position(self):
        engine, exch = self.make_engine()
        trade = self.open_trade_on_disk(engine, exch)
        exch.balance = trade.quantity
        engine.live_needs_reconcile = True
        ok, msg = engine.reconcile_live(NOW + 1000)
        self.assertTrue(ok)
        self.assertIn("bestätigt", msg)
        self.assertIs(engine.open_trade, trade)
        self.assertFalse(engine.live_needs_reconcile)
        rec = self.events("reconcile")
        self.assertEqual(rec[0]["result"], "ok")
        self.assertIn("bestätigt", rec[0]["reason"])

    def test_reconcile_closes_externally_sold_position(self):
        engine, exch = self.make_engine()
        trade = self.open_trade_on_disk(engine, exch)
        cash_before = engine.account.cash
        exch.balance = 0.0
        engine.last_price = 100.0
        ok, msg = engine.reconcile_live(NOW + 1000)
        self.assertTrue(ok)
        self.assertIsNone(engine.open_trade)
        self.assertFalse(trade.is_open)
        self.assertEqual(trade.exit_reason, "exchange_sync")
        self.assertAlmostEqual(trade.pnl, trade.quantity * 100.0 - trade.cost)
        self.assertGreater(engine.account.cash, cash_before)
        self.assertIn("lokal geschlossen", msg)
        # kein Verkaufsversuch an die Börse (Bestand ist ja weg)
        self.assertEqual(exch.sell_calls, [])

    def test_reconcile_adopts_exchange_position_without_buying(self):
        engine, exch = self.make_engine()
        exch.balance = 0.02
        engine.last_price = 100.0
        engine.live_needs_reconcile = True
        ok, msg = engine.reconcile_live(NOW + 1000)
        self.assertTrue(ok)
        trade = engine.open_trade
        self.assertIsNotNone(trade)
        self.assertAlmostEqual(trade.quantity, 0.02)
        self.assertAlmostEqual(trade.entry_price, 100.0)
        self.assertAlmostEqual(trade.stop_price, 100.0 * (1 - 0.006))
        self.assertAlmostEqual(trade.take_price, 100.0 * 1.01)
        self.assertEqual(exch.buy_calls, [])
        rec = self.events("reconcile")[0]
        self.assertIn("übernommen", rec["reason"])
        # Ein neues Kaufsignal darf nicht doppelt kaufen
        signal = self.signal(engine, "buy", 100.0)
        self.assertFalse(signal.executed)
        self.assertEqual(exch.buy_calls, [])
        self.assertIn("Position", signal.note)

    def test_reconcile_failure_blocks_trading_until_ok(self):
        engine, exch = self.make_engine(["buy"])
        exch.balance_error = ExchangeError("Börse nicht erreichbar (Verbindung fehlgeschlagen)", "connection")
        engine.live_needs_reconcile = True
        candles = make_candles([100.0] * 5, START)
        engine.on_candles(SYM, TF, candles, NOW)
        self.assertEqual(exch.buy_calls, [])
        self.assertEqual(self.strategy.calls, 0)
        self.assertIn("Abgleich", engine.last_live_error)
        self.assertTrue(engine.live_needs_reconcile)
        # Börse ist wieder da: nächster Durchlauf gleicht ab und handelt normal weiter
        exch.balance_error = None
        engine.on_candles(SYM, TF, candles, NOW + 1000)
        self.assertFalse(engine.live_needs_reconcile)
        self.assertEqual(engine.last_live_error, "")
        self.assertEqual(exch.buy_calls, [])

    def test_restart_with_open_position_restores_and_does_not_buy_twice(self):
        cfg = live_config()
        engine, exch = self.make_engine(exchange=FakeExchange(), config=cfg)
        trade = self.open_trade_on_disk(engine, exch)
        qty = trade.quantity
        # Neustart: neuer Prozess, gleicher Datenordner
        cfg2 = live_config()
        exch2 = FakeExchange()
        exch2.balance = qty
        strategy2 = ScriptedStrategy(["buy"])
        account2 = PaperAccount(cfg2.starting_balance, cfg2.fee_rate_pct, cfg2.spread_pct)
        engine2 = TradingEngine(cfg2, account2, strategy2, RiskManager(cfg2), self.storage)
        engine2.audit = self.audit
        engine2.load()
        self.assertIsNotNone(engine2.open_trade)
        self.assertAlmostEqual(engine2.open_trade.quantity, qty)
        engine2.exchange = exch2
        engine2.mode = "live"
        engine2.live_needs_reconcile = True
        engine2.last_price = 100.0
        ok, msg = engine2.reconcile_live(NOW + 5000)
        self.assertTrue(ok, msg)
        self.assertEqual(exch2.buy_calls, [])
        self.assertEqual(len([t for t in engine2.trades if t.is_open]), 1)
        # Kaufsignal nach dem Neustart: abgelehnt, weil die Position schon offen ist
        candles = make_candles([100.0] * 5, START)
        engine2.last_symbol = SYM
        engine2.last_timeframe = TF
        engine2._evaluate(SYM, TF, candles, NOW + 6000)
        self.assertEqual(exch2.buy_calls, [])
        self.assertIsNotNone(engine2.open_trade)
        self.assertAlmostEqual(engine2.open_trade.quantity, qty)


# ---------------------------------------------------------------------------- KI + Audit
class LiveAuditTests(LiveEngineCase):
    def test_lm_decision_is_audited_and_buy_goes_through_risk(self):
        cfg = live_config(strategy_mode="lmstudio")
        client = FakeClient([ok_json("BUY", 0.9, "Kurs steigt über die Linie.")])
        strategy = LmStudioStrategy(cfg, client)
        engine, exch = self.make_engine(config=cfg, strategy=strategy)
        closes = [100.0 + i * 0.01 for i in range(80)]
        candles = make_candles(closes, START)
        now = START + 80 * 60_000
        engine.on_candles(SYM, TF, candles, now)       # erster Abruf: nur Ausgangspunkt
        more = make_candles(closes + [closes[-1]], START)
        engine.on_candles(SYM, TF, more, now + 60_000)  # neue abgeschlossene Kerze → KI-Anfrage
        self.assertTrue(strategy.wait_idle(5.0))
        events = engine.poll_strategy(now + 61_000)
        self.assertEqual(exch.buy_calls, [(SYM, 1.0)])
        self.assertIsNotNone(engine.open_trade)
        self.assertTrue(any(isinstance(e, Signal) and e.executed for e in events))
        decisions = self.events("ai_decision")
        self.assertTrue(any(d["result"] == "signal" and "Kurs steigt" in d["reason"] for d in decisions))
        self.assertTrue(any(d["event"] == "order" and d["result"] == "ok" for d in self.events()))
        for entry in self.audit.read(100):
            self.assertIn(entry["mode"], ("live", "test"))
            self.assertTrue(entry["reason"])

    def test_paper_prices_are_not_used_for_live_buy(self):
        engine, exch = self.make_engine()
        fill = Fill(order_id="B5", filled_qty=0.02, avg_price=50.0, quote_amount=1.0)
        exch.buy_fill = fill
        engine.last_price = 100.0
        signal = self.signal(engine, "buy", 100.0)
        self.assertTrue(signal.executed)
        # Einstieg und Stop/Take richten sich nach dem echten Fill (50.0), nicht nach dem Papierkurs
        self.assertAlmostEqual(engine.open_trade.entry_price, 50.0)
        self.assertAlmostEqual(engine.open_trade.stop_price, 50.0 * (1 - 0.006))
        self.assertAlmostEqual(engine.open_trade.quantity, 0.02)


if __name__ == "__main__":
    unittest.main()
