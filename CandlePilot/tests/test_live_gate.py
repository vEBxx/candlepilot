"""Tests für das Live-Gate: sichere Schlüssel, Maskierung, Backtest-Signatur, Moduswechsel."""

import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from candlepilot.audit import AuditLog
from candlepilot.backtest import backtest_signature, evaluate_backtest_pass
from candlepilot.config import AppConfig
from candlepilot.engine import build_engine
from candlepilot.exchange import ExchangeError
from candlepilot.live import (
    activate_live,
    deactivate_live,
    evaluate_live_gate,
    restore_live_on_startup,
    validate_risk_limits,
)
from candlepilot.models import Trade
from candlepilot.secrets import (
    EncryptedFileStore,
    SecretInfo,
    WindowsDpapiStore,
    default_store,
    mask_secret,
)
from candlepilot.storage import Storage

KEY = "test-api-key-1234567890abcd"
SECRET = "test-secret-value-0987654321wxyz"
PASSPHRASE = "test-passphrase-4711"


class DummyExchange:
    label = "Fake-Börse"

    def __init__(self, balance=0.0, error=None):
        self.balance = balance
        self.error = error
        self.balance_calls = 0

    def base_balance(self, symbol):
        self.balance_calls += 1
        if self.error is not None:
            raise self.error
        return self.balance

    def market_buy(self, symbol, quote):
        raise AssertionError("Im Gate-Test darf keine Kauforder gesendet werden")

    def market_sell(self, symbol, qty):
        raise AssertionError("Im Gate-Test darf keine Verkaufsorder gesendet werden")


class TempCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.store = EncryptedFileStore(self.tmp)
        self.audit = AuditLog(self.tmp / "audit.jsonl")

    def tearDown(self):
        self._tmp.cleanup()

    def ready_config(self, exchange="binance"):
        cfg = AppConfig(symbol="BTC/USDT", timeframe="1m", live_exchange=exchange, risk_limits_confirmed=True)
        if exchange == "okx":
            self.store.set_keys("okx", KEY, SECRET, PASSPHRASE)
        else:
            self.store.set_keys(exchange, KEY, SECRET)
        cfg.backtest_pass_signature = backtest_signature(cfg)
        cfg.backtest_pass_time = int(time.time() * 1000)
        cfg.backtest_pass_summary = "Test +0,50 % gegen Buy and Hold -1,00 %"
        return cfg


# ---------------------------------------------------------------------------- Maskierung/Speicher
class SecretStoreTests(TempCase):
    def test_mask_hides_everything_but_last_four(self):
        masked = mask_secret(KEY)
        self.assertTrue(masked.endswith(KEY[-4:]))
        self.assertNotIn(KEY[:6], masked)
        self.assertEqual(len(masked), len(KEY))
        self.assertEqual(mask_secret(""), "")
        self.assertEqual(mask_secret("abcd"), "••••")
        self.assertEqual(mask_secret("abcde"), "•bcde")

    def test_store_encrypts_and_never_writes_plaintext(self):
        self.store.set_keys("binance", KEY, SECRET)
        self.assertEqual(self.store.get_keys("binance"), (KEY, SECRET, ""))
        self.assertTrue(self.store.has_keys("binance"))
        for path in self.tmp.iterdir():
            raw = path.read_bytes()
            self.assertNotIn(KEY.encode(), raw, path.name)
            self.assertNotIn(SECRET.encode(), raw, path.name)

    def test_describe_is_masked(self):
        self.store.set_keys("binance", KEY, SECRET)
        info = self.store.describe("binance")
        self.assertIsInstance(info, SecretInfo)
        self.assertTrue(info.configured)
        self.assertTrue(info.key_masked.endswith(KEY[-4:]))
        self.assertNotIn(KEY[:8], info.key_masked)
        self.assertTrue(info.secret_masked.endswith(SECRET[-4:]))
        self.assertNotIn(SECRET[:8], info.secret_masked)

    def test_delete_and_unknown_exchange(self):
        self.store.set_keys("binance", KEY, SECRET)
        self.store.delete_keys("binance")
        self.assertFalse(self.store.has_keys("binance"))
        self.assertFalse(self.store.describe("binance").configured)
        self.assertFalse(self.store.describe("bitfinex").configured)
        self.assertFalse(self.store.describe("").configured)

    def test_okx_needs_passphrase(self):
        with self.assertRaises(ValueError):
            self.store.set_keys("okx", KEY, SECRET)
        self.store.set_keys("okx", KEY, SECRET, PASSPHRASE)
        self.assertEqual(self.store.get_keys("okx"), (KEY, SECRET, PASSPHRASE))
        info = self.store.describe("okx")
        self.assertTrue(info.configured)
        self.assertTrue(info.passphrase_masked.endswith(PASSPHRASE[-4:]))
        self.assertNotIn(PASSPHRASE[:8], info.passphrase_masked)

    def test_tampered_file_reads_as_empty(self):
        self.store.set_keys("binance", KEY, SECRET)
        path = self.tmp / "secrets.dat"
        data = path.read_bytes()
        path.write_bytes(data[:-8] + b"00000000")
        self.assertFalse(self.store.has_keys("binance"))
        self.assertFalse(self.store.describe("binance").configured)

    def test_default_store_matches_platform(self):
        store = default_store(self.tmp / "sub")
        if sys.platform == "win32":
            self.assertIsInstance(store, WindowsDpapiStore)
        else:
            self.assertIsInstance(store, EncryptedFileStore)


# ---------------------------------------------------------------------------- Backtest-Signatur/Prüfung
class BacktestPassTests(unittest.TestCase):
    @staticmethod
    def report(net_eur=0.05, net_pct=0.05, buy_hold_pct=-1.0, trades=5, warnings=None):
        metrics = SimpleNamespace(trades=trades, net_eur=net_eur, net_pct=net_pct, buy_hold_pct=buy_hold_pct)
        return SimpleNamespace(test=SimpleNamespace(metrics=metrics), warnings=list(warnings or []))

    def test_passing_report(self):
        check = evaluate_backtest_pass(self.report())
        self.assertTrue(check.passed)
        self.assertEqual(check.reasons, ())

    def test_lm_note_is_not_a_warning(self):
        check = evaluate_backtest_pass(self.report(warnings=["Lokale KI: höchstens 30 Prüfungen …"]))
        self.assertTrue(check.passed)

    def test_negative_test_fails(self):
        check = evaluate_backtest_pass(self.report(net_eur=-0.02, net_pct=-0.02, buy_hold_pct=-0.5))
        self.assertFalse(check.passed)
        self.assertTrue(any("nicht positiv" in r for r in check.reasons))

    def test_worse_than_buy_and_hold_fails(self):
        check = evaluate_backtest_pass(self.report(net_pct=0.2, buy_hold_pct=1.5))
        self.assertFalse(check.passed)
        self.assertTrue(any("Buy and Hold" in r for r in check.reasons))

    def test_no_trades_fails(self):
        check = evaluate_backtest_pass(self.report(net_eur=0.0, net_pct=0.0, trades=0))
        self.assertFalse(check.passed)
        self.assertTrue(any("keine Trades" in r for r in check.reasons))

    def test_any_real_warning_fails(self):
        check = evaluate_backtest_pass(self.report(warnings=["Einfach halten (Buy and Hold) war im Testabschnitt besser …"]))
        self.assertFalse(check.passed)
        self.assertTrue(any(r.startswith("Warnhinweis:") for r in check.reasons))

    def test_signature_changes_with_settings(self):
        cfg = AppConfig()
        base = backtest_signature(cfg)
        self.assertEqual(base, backtest_signature(AppConfig()))
        cfg.stake_eur = 2.0
        self.assertNotEqual(base, backtest_signature(cfg))
        cfg2 = AppConfig()
        cfg2.strategy_mode = "lmstudio"
        self.assertNotEqual(base, backtest_signature(cfg2))
        cfg3 = AppConfig()
        cfg3.symbol = "ETH/USDT"
        self.assertNotEqual(base, backtest_signature(cfg3))
        cfg4 = AppConfig()
        cfg4.take_profit_pct = 1.5
        self.assertNotEqual(base, backtest_signature(cfg4))
        # Backtest-only fields (Slippage) ändern die Signatur nicht
        cfg5 = AppConfig()
        self.assertEqual(base, backtest_signature(cfg5))


# ---------------------------------------------------------------------------- Gate
class LiveGateTests(TempCase):
    def test_locked_by_default_and_lists_everything(self):
        cfg = AppConfig()
        gate = evaluate_live_gate(cfg, self.store)
        self.assertFalse(gate.ok)
        missing = {item.key for item in gate.missing}
        self.assertEqual(missing, {"keys", "backtest", "limits", "confirm"})
        self.assertNotIn("position", missing)
        for item in gate.missing:
            self.assertTrue(item.detail.strip())
        backtest = next(i for i in gate.items if i.key == "backtest")
        self.assertIn("Backtest", backtest.detail)
        keys = next(i for i in gate.items if i.key == "keys")
        self.assertIn("Schlüssel", keys.detail)

    def test_all_conditions_confirmed_opens_gate(self):
        cfg = self.ready_config("binance")
        gate = evaluate_live_gate(cfg, self.store, confirmed=True)
        self.assertTrue(gate.ok, gate.missing)
        self.assertEqual(gate.missing, ())
        # ohne Bestätigung bleibt es gesperrt
        gate2 = evaluate_live_gate(cfg, self.store, confirmed=False)
        self.assertFalse(gate2.ok)
        self.assertEqual({i.key for i in gate2.missing}, {"confirm"})

    def test_okx_gate_and_masked_details(self):
        cfg = self.ready_config("okx")
        gate = evaluate_live_gate(cfg, self.store, confirmed=True)
        self.assertTrue(gate.ok, gate.missing)
        keys_item = next(i for i in gate.items if i.key == "keys")
        self.assertIn("OKX Spot", keys_item.detail)
        self.assertIn(KEY[-4:], keys_item.detail)
        for text in (keys_item.detail,):
            self.assertNotIn(KEY[:8], text)
            self.assertNotIn(SECRET[:8], text)
            self.assertNotIn(PASSPHRASE[:8], text)

    def test_missing_key_shows_which_exchange(self):
        cfg = AppConfig(live_exchange="binance")
        gate = evaluate_live_gate(cfg, self.store)
        keys_item = next(i for i in gate.items if i.key == "keys")
        self.assertFalse(keys_item.ok)
        self.assertIn("Binance Spot", keys_item.detail)
        cfg2 = AppConfig(live_exchange="")
        gate2 = evaluate_live_gate(cfg2, self.store)
        keys2 = next(i for i in gate2.items if i.key == "keys")
        self.assertIn("Keine Börse", keys2.detail)

    def test_changed_settings_invalidate_backtest(self):
        cfg = self.ready_config("binance")
        cfg.stake_eur = 2.5
        gate = evaluate_live_gate(cfg, self.store, confirmed=True)
        self.assertFalse(gate.ok)
        item = next(i for i in gate.items if i.key == "backtest")
        self.assertFalse(item.ok)
        self.assertIn("geändert", item.detail)

    def test_limits_must_be_confirmed_and_valid(self):
        cfg = self.ready_config("binance")
        cfg.risk_limits_confirmed = False
        gate = evaluate_live_gate(cfg, self.store, confirmed=True)
        self.assertFalse(gate.ok)
        item = next(i for i in gate.items if i.key == "limits")
        self.assertFalse(item.ok)
        self.assertIn("Haken", item.detail)
        cfg.risk_limits_confirmed = True
        cfg.stop_loss_pct = 0.0
        gate2 = evaluate_live_gate(cfg, self.store, confirmed=True)
        self.assertFalse(gate2.ok)
        self.assertIn("Stop-Loss", next(i for i in gate2.items if i.key == "limits").detail)

    def test_validate_risk_limits(self):
        ok, text = validate_risk_limits(AppConfig())
        self.assertTrue(ok)
        self.assertIn("Einsatz 1.00 €", text)
        bad = AppConfig(stake_eur=0.0, max_trades_per_day=0)
        ok2, text2 = validate_risk_limits(bad)
        self.assertFalse(ok2)
        self.assertIn("Einsatz", text2)
        self.assertIn("Tageslimit", text2)

    def test_open_paper_position_blocks_gate(self):
        cfg = self.ready_config("binance")
        gate = evaluate_live_gate(cfg, self.store, confirmed=True, open_paper_position=True)
        self.assertFalse(gate.ok)
        self.assertEqual({i.key for i in gate.missing}, {"position"})


# ---------------------------------------------------------------------------- Moduswechsel
class ModeSwitchTests(TempCase):
    def setUp(self):
        super().setUp()
        self.storage = Storage(self.tmp / "data")

    def make_engine(self, cfg):
        engine = build_engine(cfg, self.storage)
        engine.audit = self.audit
        return engine

    def test_activate_live_happy_path_and_audit(self):
        cfg = self.ready_config("binance")
        engine = self.make_engine(cfg)
        fake = DummyExchange(balance=0.0)
        ok, msg = activate_live(cfg, self.store, engine, self.audit, confirmed=True, now_ms=1000, exchange_factory=lambda *a, **k: fake)
        self.assertTrue(ok, msg)
        self.assertEqual(cfg.trading_mode, "live")
        self.assertEqual(engine.mode, "live")
        self.assertIs(engine.exchange, fake)
        self.assertFalse(engine.live_needs_reconcile)
        self.assertEqual(fake.balance_calls, 1)
        entries = self.audit.read(10)
        self.assertEqual(entries[0]["event"], "mode_change")
        self.assertEqual(entries[0]["mode"], "live")
        self.assertEqual(entries[0]["result"], "ok")
        # Schlüssel tauchen nirgends im Audit auf
        raw = (self.tmp / "audit.jsonl").read_text(encoding="utf-8")
        for secret in (KEY, SECRET, PASSPHRASE):
            self.assertNotIn(secret, raw)

    def test_activate_without_confirmation_is_denied(self):
        cfg = self.ready_config("binance")
        engine = self.make_engine(cfg)
        ok, msg = activate_live(cfg, self.store, engine, self.audit, confirmed=False, now_ms=1000, exchange_factory=lambda *a, **k: DummyExchange())
        self.assertFalse(ok)
        self.assertIn("LIVE", msg)
        self.assertEqual(engine.mode, "test")
        self.assertIsNone(engine.exchange)
        self.assertEqual(cfg.trading_mode, "test")
        entry = self.audit.read(1)[0]
        self.assertEqual((entry["event"], entry["result"]), ("mode_change", "denied"))
        self.assertIn("Bestätigung", entry["reason"])

    def test_activate_with_missing_conditions_names_them(self):
        cfg = AppConfig()  # nichts vorbereitet
        engine = self.make_engine(cfg)
        ok, msg = activate_live(cfg, self.store, engine, self.audit, confirmed=True, now_ms=1000, exchange_factory=lambda *a, **k: DummyExchange())
        self.assertFalse(ok)
        self.assertIn("Börsenschlüssel", msg)
        self.assertIn("Bestandener Backtest", msg)
        self.assertIn("Risiko-Limits", msg)
        self.assertEqual(engine.mode, "test")

    def test_activate_aborts_when_reconcile_fails(self):
        cfg = self.ready_config("binance")
        engine = self.make_engine(cfg)
        fake = DummyExchange(error=ExchangeError("Börse nicht erreichbar", "connection"))
        ok, msg = activate_live(cfg, self.store, engine, self.audit, confirmed=True, now_ms=1000, exchange_factory=lambda *a, **k: fake)
        self.assertFalse(ok)
        self.assertIn("Abgleich", msg)
        self.assertEqual(engine.mode, "test")
        self.assertIsNone(engine.exchange)
        self.assertEqual(cfg.trading_mode, "test")
        self.assertFalse(engine.live_needs_reconcile)
        entry = self.audit.read(1)[0]
        self.assertEqual((entry["event"], entry["result"]), ("mode_change", "error"))

    def test_deactivate_refused_with_open_position(self):
        cfg = self.ready_config("binance")
        engine = self.make_engine(cfg)
        activate_live(cfg, self.store, engine, self.audit, confirmed=True, now_ms=1000, exchange_factory=lambda *a, **k: DummyExchange())
        engine.open_trade = Trade(
            id=1, symbol="BTC/USDT", timeframe="1m", stake_eur=1.0, quantity=0.01, entry_time=1000,
            entry_price=100.0, entry_fee=0.0, stop_price=99.4, take_price=101.0,
        )
        ok, msg = deactivate_live(cfg, engine, self.audit)
        self.assertFalse(ok)
        self.assertIn("Position", msg)
        self.assertEqual(engine.mode, "live")
        self.assertEqual(cfg.trading_mode, "live")
        engine.open_trade = None
        ok2, msg2 = deactivate_live(cfg, engine, self.audit)
        self.assertTrue(ok2)
        self.assertEqual(engine.mode, "test")
        self.assertIsNone(engine.exchange)
        self.assertEqual(cfg.trading_mode, "test")
        self.assertEqual(self.audit.read(1)[0]["mode"], "test")
        self.assertEqual(self.audit.read(1)[0]["result"], "ok")

    def test_restore_on_startup_reactivates_and_reconciles_later(self):
        cfg = self.ready_config("binance")
        engine = self.make_engine(cfg)
        cfg.trading_mode = "live"  # so, als wäre Live vor dem Neustart aktiv gewesen
        fake = DummyExchange(balance=0.0)
        ok, msg = restore_live_on_startup(cfg, self.store, engine, self.audit, now_ms=1000, exchange_factory=lambda *a, **k: fake)
        self.assertTrue(ok, msg)
        self.assertEqual(engine.mode, "live")
        self.assertEqual(cfg.trading_mode, "live")
        self.assertTrue(engine.live_needs_reconcile)
        self.assertEqual(fake.balance_calls, 0)  # Abgleich kommt mit den ersten Kursdaten
        from tests.helpers import make_candles, ms

        engine.on_candles("BTC/USDT", "1m", make_candles([100.0] * 5, ms(2026, 6, 15, 10, 0, 0)), now_ms=2000)
        self.assertEqual(fake.balance_calls, 1)
        self.assertFalse(engine.live_needs_reconcile)
        self.assertEqual(engine.last_live_error, "")

    def test_restore_on_startup_falls_back_when_gate_fails(self):
        cfg = self.ready_config("binance")
        cfg.stake_eur = 3.0  # Einstellungen geändert → Backtest-Signatur passt nicht mehr
        cfg.trading_mode = "live"
        engine = self.make_engine(cfg)
        ok, msg = restore_live_on_startup(cfg, self.store, engine, self.audit, now_ms=1000, exchange_factory=lambda *a, **k: DummyExchange())
        self.assertFalse(ok)
        self.assertIn("Testmodus", msg)
        self.assertEqual(cfg.trading_mode, "test")
        self.assertEqual(engine.mode, "test")
        self.assertIsNone(engine.exchange)

    def test_activate_without_keys_never_builds_exchange(self):
        cfg = self.ready_config("binance")
        self.store.delete_keys("binance")
        engine = self.make_engine(cfg)

        def factory(*args, **kwargs):
            raise AssertionError("Ohne Schlüssel darf kein Börsen-Client gebaut werden")

        ok, msg = activate_live(cfg, self.store, engine, self.audit, confirmed=True, now_ms=1000, exchange_factory=factory)
        self.assertFalse(ok)
        self.assertIn("Schlüssel", msg)
        self.assertEqual(engine.mode, "test")


if __name__ == "__main__":
    unittest.main()
