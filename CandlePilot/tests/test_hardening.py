"""Tests der Prüfrunde (Härtung): kaputte Dateien, ungültige Eingaben, LM-Adresse, Schlüssel, Engine-Schutz.

Deckt die in der Prüfrunde gefundenen und behobenen Fehler ab:
- kaputte/unsinnige config.json (negativer Einsatz, NaN, falsche Typen, kaputte Anbieterliste …) wird repariert,
- ungültige LM-Studio-Adresse wird abgelehnt bzw. sicher behandelt,
- ungültige Zeichen/zu lange Werte bei Börsenschlüsseln werden abgelehnt,
- die Engine stürzt bei ungültigem Einsatz nicht ab und lehnt den Kauf mit klarer Meldung ab,
- Papierkonto zurücksetzen ist im Live-Modus gesperrt,
- Audit-Protokoll überspringt kaputte Zeilen und maskiert verdächtige Detail-Felder.
"""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from candlepilot.account import PaperAccount
from candlepilot.audit import AuditLog
from candlepilot.config import AppConfig
from candlepilot.engine import TradingEngine
from candlepilot.lmstudio import LM_STUDIO_HINT, LmStudioClient, LmStudioError
from candlepilot.models import Signal
from candlepilot.risk import RiskManager
from candlepilot.secrets import EncryptedFileStore, mask_secret
from candlepilot.storage import Storage
from candlepilot.strategy import Strategy
from candlepilot.util import lm_url_problem
from tests.helpers import make_candles, ms

SYM = "BTC/USDT"
TF = "1m"
START = ms(2026, 6, 15, 10, 0, 0)


class BuyStrategy(Strategy):
    name = "Testkauf"

    def on_candles(self, candles):
        return Signal("buy", candles[-1].time, candles[-1].close, "Test")


class ConfigRepairTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.path = self.tmp / "config.json"

    def tearDown(self):
        self._tmp.cleanup()

    def load_text(self, text: str) -> AppConfig:
        self.path.write_text(text, encoding="utf-8")
        return AppConfig.load(self.path)

    def test_broken_json_and_wrong_structure_fall_back_to_defaults(self):
        for text in ("{kaputt", "", "   ", "[]", "[1, 2]", '"nur ein Text"', "42", "null"):
            cfg = self.load_text(text)
            self.assertEqual(cfg.stake_eur, 1.00, text)
            self.assertEqual(cfg.symbol, "BTC/USDT", text)
            self.assertEqual(cfg.trading_mode, "test", text)
            self.assertFalse(cfg.risk_limits_confirmed, text)

    def test_missing_file_gives_defaults(self):
        cfg = AppConfig.load(self.tmp / "gibt-es-nicht.json")
        self.assertEqual(cfg.stake_eur, 1.00)
        self.assertEqual(cfg.max_trades_per_day, 20)

    def test_corrupt_values_are_repaired(self):
        raw = {
            "stake_eur": -5,
            "stop_loss_pct": 0,
            "take_profit_pct": 9999,
            "max_daily_loss_eur": -1,
            "max_trades_per_hour": 0,
            "max_trades_per_day": 100000,
            "starting_balance": 0,
            "fee_rate_pct": 99,
            "spread_pct": -3,
            "ema_fast": 50,
            "ema_slow": 10,
            "rsi_period": 0,
            "lm_timeout": "keine Zahl",
            "lm_min_confidence": 5,
            "poll_seconds": 0,
            "providers": ["binance", "quatsch", "binance"],
            "lm_base_url": "ht tp://kaputt",
            "lm_model": "  " + "x" * 500 + "  ",
            "trading_mode": "irgendwas",
            "live_exchange": "bitfinex",
            "backtest_pass_signature": "<script>alert(1)</script>",
            "backtest_pass_time": 123,
            "backtest_pass_summary": "irgendwas",
            "risk_limits_confirmed": "false",
        }
        cfg = self.load_text(json.dumps(raw))
        self.assertAlmostEqual(cfg.stake_eur, 0.10)
        self.assertAlmostEqual(cfg.stop_loss_pct, 0.05)
        self.assertAlmostEqual(cfg.take_profit_pct, 50.0)
        self.assertAlmostEqual(cfg.max_daily_loss_eur, 0.10)
        self.assertEqual(cfg.max_trades_per_hour, 1)
        self.assertEqual(cfg.max_trades_per_day, 200)
        self.assertAlmostEqual(cfg.starting_balance, 1.0)
        self.assertAlmostEqual(cfg.fee_rate_pct, 5.0)
        self.assertAlmostEqual(cfg.spread_pct, 0.0)
        self.assertLess(cfg.ema_fast, cfg.ema_slow)
        self.assertGreaterEqual(cfg.rsi_period, 2)
        self.assertAlmostEqual(cfg.lm_timeout, 20.0)
        self.assertAlmostEqual(cfg.lm_min_confidence, 0.99)
        self.assertAlmostEqual(cfg.poll_seconds, 0.5)
        self.assertEqual(cfg.providers, ["binance"])
        self.assertEqual(cfg.lm_base_url, "http://127.0.0.1:1234/v1")
        self.assertEqual(len(cfg.lm_model), 200)
        self.assertTrue(cfg.lm_model.startswith("x"))
        self.assertEqual(cfg.trading_mode, "test")
        self.assertEqual(cfg.live_exchange, "")
        self.assertEqual(cfg.backtest_pass_signature, "")
        self.assertEqual(cfg.backtest_pass_time, 0)
        self.assertEqual(cfg.backtest_pass_summary, "")
        self.assertFalse(cfg.risk_limits_confirmed)

    def test_nan_and_infinity_fall_back_to_defaults(self):
        cfg = self.load_text(
            '{"stake_eur": NaN, "starting_balance": Infinity, "fee_rate_pct": -Infinity, "lm_timeout": NaN}'
        )
        self.assertEqual(cfg.stake_eur, 1.00)
        self.assertEqual(cfg.starting_balance, 100.0)
        self.assertEqual(cfg.fee_rate_pct, 0.10)
        self.assertEqual(cfg.lm_timeout, 20.0)

    def test_valid_custom_values_survive(self):
        raw = {
            "symbol": "ETH/USDT",
            "timeframe": "5m",
            "starting_balance": 250.0,
            "stake_eur": 2.5,
            "stop_loss_pct": 1.2,
            "take_profit_pct": 2.0,
            "max_daily_loss_eur": 5.0,
            "max_trades_per_hour": 7,
            "max_trades_per_day": 30,
            "strategy_mode": "lmstudio",
            "lm_base_url": "http://localhost:1234/v1",
            "lm_model": "qwen-test",
            "lm_timeout": 45.0,
            "lm_min_confidence": 0.75,
            "providers": ["okx", "bybit"],
            "risk_limits_confirmed": True,
            "backtest_pass_signature": "0123456789abcdef0123",
            "backtest_pass_time": 1700000000000,
            "backtest_pass_summary": "Test +0,50 % gegen Buy and Hold -1,00 %",
            "live_exchange": "okx",
        }
        cfg = self.load_text(json.dumps(raw))
        self.assertEqual(cfg.symbol, "ETH/USDT")
        self.assertEqual(cfg.timeframe, "5m")
        self.assertAlmostEqual(cfg.starting_balance, 250.0)
        self.assertAlmostEqual(cfg.stake_eur, 2.5)
        self.assertEqual(cfg.max_trades_per_hour, 7)
        self.assertEqual(cfg.strategy_mode, "lmstudio")
        self.assertEqual(cfg.lm_base_url, "http://localhost:1234/v1")
        self.assertEqual(cfg.lm_model, "qwen-test")
        self.assertAlmostEqual(cfg.lm_timeout, 45.0)
        self.assertAlmostEqual(cfg.lm_min_confidence, 0.75)
        self.assertEqual(cfg.providers, ["okx", "bybit"])
        self.assertTrue(cfg.risk_limits_confirmed)
        self.assertEqual(cfg.backtest_pass_signature, "0123456789abcdef0123")
        self.assertEqual(cfg.backtest_pass_time, 1700000000000)
        self.assertEqual(cfg.live_exchange, "okx")

    def test_unknown_fields_are_ignored(self):
        cfg = self.load_text('{"unbekannt": {"tief": [1, 2, 3]}, "stake_eur": 3.0}')
        self.assertAlmostEqual(cfg.stake_eur, 3.0)

    def test_truncated_trades_and_state_files_do_not_crash(self):
        storage = Storage(self.tmp / "data")
        storage.trades_path.write_text('[{"id": "kaputt", "stake_eur": "abc"}', encoding="utf-8")
        storage.state_path.write_text("kein json {", encoding="utf-8")
        self.assertEqual(storage.load_trades(), [])
        self.assertEqual(storage.load_state(), {})
        # Falsch typisierte Einzel-Einträge werden übersprungen, gültige bleiben
        storage.trades_path.write_text(
            json.dumps([{"id": "x"}, {"id": 1, "symbol": "BTC/USDT", "timeframe": "1m", "stake_eur": 1.0,
                                     "quantity": 0.01, "entry_time": 1, "entry_price": 100.0, "entry_fee": 0.001,
                                     "stop_price": 99.0, "take_price": 101.0}]),
            encoding="utf-8",
        )
        trades = storage.load_trades()
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0].id, 1)


class LmUrlTests(unittest.TestCase):
    def test_valid_addresses(self):
        for url in (
            "http://127.0.0.1:1234/v1",
            "http://127.0.0.1:1234/v1/",
            "https://localhost:1234",
            "127.0.0.1:1234",
            "http://mein-pc:1234/v1",
            "",
        ):
            self.assertEqual(lm_url_problem(url if url else "http://127.0.0.1:1234/v1"), "", url)

    def test_invalid_addresses_get_a_clear_message(self):
        for url in (
            "",
            "   ",
            "http://",
            "ftp://localhost:1234",
            "ht tp://kaputt",
            "http://host:99999/v1",
            "http://host:abc/v1",
            "http://host\n/v1",
            "javascript:alert(1)",
            "http://" + "a" * 400 + "/v1",
        ):
            problem = lm_url_problem(url)
            self.assertTrue(problem, url)
            self.assertTrue(problem.endswith("."), problem)

    def test_client_reports_invalid_address_instead_of_crashing(self):
        client = LmStudioClient("ht tp://kaputt", "modell", timeout=1.0)
        result = client.check()
        self.assertFalse(result.ok)
        self.assertIn("ungültig", result.message)
        with self.assertRaises(LmStudioError) as ctx:
            client.chat([{"role": "user", "content": "hallo"}])
        self.assertIn("ungültig", ctx.exception.message)

    def test_client_reports_unreachable_server(self):
        # Port 1 ist praktisch nie offen → klare Verbindungsmeldung, kein Absturz
        client = LmStudioClient("http://127.0.0.1:1/v1", "", timeout=1.0)
        result = client.check()
        self.assertFalse(result.ok)
        self.assertEqual(
            result.message,
            "LM Studio ist nicht erreichbar oder Zeitüberschreitung (keine Antwort nach 1 s). "
            f"Läuft der Server und ist das Modell geladen? {LM_STUDIO_HINT}",
        )


class SecretValidationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.store = EncryptedFileStore(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def test_invalid_keys_are_rejected_with_clear_message(self):
        bad_values = (
            "key mit leerzeichen",
            "key\nX-Injected: 1",
            "schlüssel-mit-umlaut",
            "k" * 300,
            "key\tmit-tab",
        )
        for value in bad_values:
            with self.assertRaises(ValueError) as ctx:
                self.store.set_keys("binance", value, "gutes-secret-1234")
            self.assertTrue(str(ctx.exception))
            self.assertNotIn(value[:8] if len(value) > 8 else value, str(ctx.exception).replace("gesperrt", ""))
        with self.assertRaises(ValueError):
            self.store.set_keys("binance", "guter-key-1234", "s" * 300)
        with self.assertRaises(ValueError):
            self.store.set_keys("okx", "guter-key-1234", "gutes-secret-1234", "pass phrase mit leer")
        self.assertFalse(self.store.has_keys("binance"))

    def test_failed_save_keeps_previous_keys(self):
        self.store.set_keys("binance", "alter-key-1234", "altes-secret-5678")
        with self.assertRaises(ValueError):
            self.store.set_keys("binance", "neuer key mit leer", "neues-secret-9999")
        self.assertEqual(self.store.get_keys("binance"), ("alter-key-1234", "altes-secret-5678", ""))

    def test_unusual_but_valid_characters_are_accepted_and_masked(self):
        self.store.set_keys("binance", "abc-DEF_123.456~", "sec+ret/789=!?")
        self.assertEqual(self.store.get_keys("binance")[:2], ("abc-DEF_123.456~", "sec+ret/789=!?"))
        info = self.store.describe("binance")
        self.assertTrue(info.key_masked.endswith("456~"))
        self.assertEqual(len(info.key_masked), len("abc-DEF_123.456~"))
        long_mask = mask_secret("k" * 300)
        self.assertEqual(len(long_mask), 300)
        self.assertTrue(long_mask.endswith("kkkk"))
        self.assertEqual(long_mask[:-4], "•" * 296)

    def test_no_plaintext_keys_in_files_even_with_special_characters(self):
        self.store.set_keys("binance", "abc-DEF_123.456~", "sec+ret/789=!?")
        for path in self.tmp.iterdir():
            raw = path.read_bytes()
            self.assertNotIn(b"abc-DEF_123.456~", raw)
            self.assertNotIn(b"sec+ret/789=!?", raw)


class EngineRobustnessTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.storage = Storage(self.tmp / "data")
        self.audit = AuditLog(self.tmp / "audit.jsonl")

    def tearDown(self):
        self._tmp.cleanup()

    def make_engine(self, **overrides):
        values = dict(
            symbol=SYM, timeframe=TF, starting_balance=100.0, stake_eur=1.0,
            fee_rate_pct=0.10, spread_pct=0.05, stop_loss_pct=5.0, take_profit_pct=5.0,
            max_daily_loss_eur=50.0, max_trades_per_hour=50, max_trades_per_day=50,
        )
        values.update(overrides)
        cfg = AppConfig(**values)
        account = PaperAccount(cfg.starting_balance, cfg.fee_rate_pct, cfg.spread_pct)
        engine = TradingEngine(cfg, account, BuyStrategy(), RiskManager(cfg), self.storage)
        engine.audit = self.audit
        return engine, cfg

    def test_invalid_stake_rejects_buy_instead_of_crashing(self):
        for bad_stake in (-1.0, 0.0):
            engine, _cfg = self.make_engine(stake_eur=bad_stake)
            candles = make_candles([100.0] * 4, START)
            signal = engine._evaluate(SYM, TF, candles, START)
            self.assertFalse(signal.executed)
            self.assertIn("Nicht ausgeführt", signal.note)
            self.assertIsNone(engine.open_trade)
            self.assertEqual(engine.trades, [])
            reject = [e for e in self.audit.read(20) if e["event"] == "risk_reject"]
            self.assertTrue(reject)
            self.assertEqual(reject[0]["result"], "blocked")
            self.storage.trades_path.unlink(missing_ok=True)

    def test_reset_account_is_blocked_in_live_mode(self):
        engine, cfg = self.make_engine()
        engine.mode = "live"
        engine.exchange = object()
        with self.assertRaises(RuntimeError):
            engine.reset_account()
        self.assertIsNotNone(engine.exchange)
        # Im Testmodus funktioniert das Zurücksetzen weiterhin
        engine.mode = "test"
        engine.exchange = None
        engine.reset_account()
        self.assertEqual(engine.account.cash, cfg.starting_balance)


class AuditHardeningTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_read_skips_corrupt_lines_and_returns_newest_first(self):
        log = AuditLog(self.tmp / "audit.jsonl")
        log.log("order", "test", "ok", "erster")
        with open(log.path, "a", encoding="utf-8") as fh:
            fh.write("kein json\n\n{\"time\": \"x\", kaputt\n")
        log.log("order", "live", "ok", "zweiter")
        entries = log.read(10)
        self.assertEqual([e["reason"] for e in entries], ["zweiter", "erster"])
        self.assertEqual(entries[0]["mode"], "live")

    def test_missing_audit_file_is_empty(self):
        log = AuditLog(self.tmp / "gibt-es-nicht.jsonl")
        self.assertEqual(log.read(10), [])
        self.assertEqual(log.size(), 0)

    def test_secret_detail_fields_are_masked(self):
        log = AuditLog(self.tmp / "audit.jsonl")
        log.log("order", "test", "ok", "Test", {"api_key": "GEHEIM-1234", "secret": "AUCH-GEHEIM", "note": "sichtbar"})
        raw = log.path.read_text(encoding="utf-8")
        self.assertNotIn("GEHEIM-1234", raw)
        self.assertNotIn("AUCH-GEHEIM", raw)
        entry = log.read(1)[0]
        self.assertEqual(entry["details"]["api_key"], "•••")
        self.assertEqual(entry["details"]["secret"], "•••")
        self.assertEqual(entry["details"]["note"], "sichtbar")


if __name__ == "__main__":
    unittest.main()
