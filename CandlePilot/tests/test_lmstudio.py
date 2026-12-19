"""Tests für die lokale KI-Strategie (LM Studio): Parser, Kontext, Client, Leitplanken, Engine.

Alle Netzwerk-Tests laufen gegen einen lokalen Fake-Server auf 127.0.0.1 (kein echtes LM Studio nötig).
"""

import json
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from candlepilot.account import PaperAccount
from candlepilot.config import AppConfig
from candlepilot.engine import TradingEngine, build_engine
from candlepilot.indicators import ema, rsi
from candlepilot.lmstudio import (
    DEFAULT_BASE_URL,
    LM_STUDIO_HINT,
    LmStudioClient,
    LmStudioError,
    LmStudioStrategy,
    InvalidAiResponse,
    build_market_context,
    build_messages,
    normalize_base_url,
    parse_decision,
)
from candlepilot.models import Candle, Signal, Trade
from candlepilot.risk import RiskManager
from candlepilot.storage import Storage
from candlepilot.strategy import EmaCrossRsiStrategy, StrategyContext, create_strategy
from tests.helpers import STEP_MS, make_candles, ms, wave_closes

SYM = "BTC/USDT"
TF = "1m"
START = ms(2026, 6, 15, 10, 0, 0)


def unreachable_message(timeout: float) -> str:
    """Einheitlicher Text für Timeout und Verbindungsfehler – auf Linux und Windows gleich."""
    return (
        f"LM Studio ist nicht erreichbar oder Zeitüberschreitung (keine Antwort nach {timeout:g} s). "
        f"Läuft der Server und ist das Modell geladen? {LM_STUDIO_HINT}"
    )


# ---------------------------------------------------------------------------- Fake-Server
class FakeLmServer:
    """Kleiner lokaler HTTP-Server, der LM Studio nachahmt (``/v1/models`` und ``/v1/chat/completions``)."""

    def __init__(self):
        self.models = ["qwen-test"]
        self.chat_script: list[dict] = []   # je Aufruf: {"status": 200, "content": "...", "delay": 0, "raw": "..."}
        self.models_status = 200
        self.chat_requests: list[dict] = []
        self.model_requests = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # Ruhe im Test
                pass

            def _send(self, status: int, body: bytes, content_type: str = "application/json"):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.rstrip("/").endswith("/v1/models") or self.path.rstrip("/").endswith("/models"):
                    outer.model_requests += 1
                    if outer.models_status != 200:
                        self._send(outer.models_status, b'{"error": "kaputt"}')
                        return
                    payload = {"object": "list", "data": [{"id": m, "object": "model"} for m in outer.models]}
                    self._send(200, json.dumps(payload).encode("utf-8"))
                else:
                    self._send(404, b'{"error": "not found"}')

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length).decode("utf-8")
                outer.chat_requests.append(json.loads(raw_body))
                step = outer.chat_script.pop(0) if outer.chat_script else {"status": 200, "content": "{}"}
                delay = float(step.get("delay", 0.0))
                if delay:
                    time.sleep(delay)
                if "raw" in step:
                    body = str(step["raw"]).encode("utf-8")
                elif "body" in step:
                    body = json.dumps(step["body"]).encode("utf-8")
                else:
                    content = step.get("content", "")
                    body = json.dumps({"choices": [{"message": {"role": "assistant", "content": content}}]}).encode("utf-8")
                try:
                    self._send(int(step.get("status", 200)), body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class FakeClient:
    """Ersetzt den HTTP-Client in Strategie-Tests (deterministisch, ohne Netzwerk)."""

    def __init__(self, replies=None, error=None, model="test-modell", timeout=5.0, base_url="http://127.0.0.1:1234/v1"):
        self.replies = list(replies or [])
        self.error = error
        self.model = model
        self.timeout = timeout
        self.base_url = base_url
        self.calls = 0
        self.messages: list[list[dict]] = []

    def chat(self, messages, **kwargs):
        self.calls += 1
        self.messages.append(messages)
        if self.error is not None:
            raise self.error
        if self.replies:
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        raise LmStudioError("Fake-Client hat keine Antwort mehr.", kind="connection")


def ok_json(action="BUY", confidence=0.8, reason="Der Kurs steigt, daher Kauf."):
    return json.dumps({"action": action, "confidence": confidence, "reason": reason}, ensure_ascii=False)


# ---------------------------------------------------------------------------- Parser
class ParseDecisionTests(unittest.TestCase):
    def test_valid_buy(self):
        d = parse_decision(ok_json("BUY", 0.82, "Kurs steigt über die Linie."))
        self.assertEqual(d.action, "buy")
        self.assertAlmostEqual(d.confidence, 0.82)
        self.assertEqual(d.reason, "Kurs steigt über die Linie.")

    def test_valid_sell_and_hold(self):
        self.assertEqual(parse_decision(ok_json("SELL", 0.7, "Trend dreht.")).action, "sell")
        self.assertEqual(parse_decision(ok_json("HOLD", 0.2, "Unklar.")).action, "hold")

    def test_lowercase_action_and_float_confidence(self):
        d = parse_decision('{"action": "buy", "confidence": 0.5, "reason": "Test"}')
        self.assertEqual((d.action, d.confidence), ("buy", 0.5))

    def test_code_fence_and_extra_text_are_accepted(self):
        text = 'Hier ist meine Antwort:\n```json\n{"action": "HOLD", "confidence": 0.3, "reason": "Abwarten."}\n```\nDanke.'
        d = parse_decision(text)
        self.assertEqual(d.action, "hold")

    def test_confidence_boundaries(self):
        self.assertEqual(parse_decision(ok_json("HOLD", 0)).confidence, 0.0)
        self.assertEqual(parse_decision(ok_json("HOLD", 1)).confidence, 1.0)

    def test_invalid_json_raises(self):
        for text in ("", "   ", "HOLD", "{action: BUY}", '{"action": "BUY",', "Das Wetter ist schön."):
            with self.assertRaises(InvalidAiResponse):
                parse_decision(text)

    def test_missing_or_wrong_fields_raise(self):
        bad = [
            '{"confidence": 0.8, "reason": "x"}',
            '{"action": "KAUFEN", "confidence": 0.8, "reason": "x"}',
            '{"action": 1, "confidence": 0.8, "reason": "x"}',
            '{"action": "BUY", "reason": "x"}',
            '{"action": "BUY", "confidence": "hoch", "reason": "x"}',
            '{"action": "BUY", "confidence": true, "reason": "x"}',
            '{"action": "BUY", "confidence": 1.5, "reason": "x"}',
            '{"action": "BUY", "confidence": -0.1, "reason": "x"}',
            '{"action": "BUY", "confidence": 0.8}',
            '{"action": "BUY", "confidence": 0.8, "reason": "   "}',
            '{"action": "BUY", "confidence": 0.8, "reason": 5}',
            '["BUY", 0.8, "x"]',
        ]
        for text in bad:
            with self.assertRaises(InvalidAiResponse, msg=text):
                parse_decision(text)

    def test_long_reason_is_cut(self):
        d = parse_decision(ok_json("HOLD", 0.1, "sehr lang " * 100))
        self.assertLessEqual(len(d.reason), 400)


# ---------------------------------------------------------------------------- URL + Kontext
class ClientHelpersTests(unittest.TestCase):
    def test_normalize_base_url(self):
        self.assertEqual(normalize_base_url(""), DEFAULT_BASE_URL)
        self.assertEqual(normalize_base_url("http://127.0.0.1:1234/v1/"), "http://127.0.0.1:1234/v1")
        self.assertEqual(normalize_base_url("127.0.0.1:1234"), "http://127.0.0.1:1234/v1")
        self.assertEqual(normalize_base_url("http://localhost:1234"), "http://localhost:1234/v1")
        self.assertEqual(normalize_base_url("http://localhost:1234/v1"), "http://localhost:1234/v1")


class MarketContextTests(unittest.TestCase):
    def setUp(self):
        self.cfg = AppConfig()
        self.candles = make_candles(wave_closes(), START)

    def test_context_contains_only_closed_candles_and_indicators(self):
        closed = self.candles[:80]  # letzte Kerze gilt als abgeschlossen
        ctx = StrategyContext(symbol=SYM, timeframe=TF, last_price=closed[-1].close)
        text = build_market_context(closed, SYM, TF, self.cfg, context=ctx, candles_in_prompt=8)
        self.assertIn("Symbol: BTC/USDT", text)
        self.assertIn("1 Minute (1m)", text)
        self.assertIn("80 abgeschlossene Kerzen", text)
        self.assertIn("RSI 14:", text)
        self.assertIn("MACD (12, 26, 9):", text)
        self.assertIn("EMA 9:", text)
        self.assertIn("Abstand EMA 9 zu EMA 21:", text)
        closes = [c.close for c in closed]
        fmt = lambda v: f"{v:.2f}".rstrip("0").rstrip(".")
        self.assertIn(f"RSI 14: {fmt(rsi(closes, 14)[-1])}", text)
        self.assertIn(f"EMA 9: {fmt(ema(closes, 9)[-1])}", text)
        # Nur die letzten 8 Kerzen, und die neueste gelieferte Kerze ist enthalten
        self.assertEqual(len([l for l in text.splitlines() if l.startswith("  ")]), 8)
        # Zukunftsdaten gibt es nicht: der Kontext enthält nur Werte aus den gelieferten Kerzen
        self.assertNotIn("999", text)

    def test_context_with_position_and_risk(self):
        closed = self.candles[:80]
        trade = Trade(
            id=1, symbol=SYM, timeframe=TF, stake_eur=1.0, quantity=0.01, entry_time=START,
            entry_price=100.0, entry_fee=0.001, stop_price=99.4, take_price=101.0,
        )
        ctx = StrategyContext(
            symbol=SYM, timeframe=TF, position=trade, halted=False, pause_reason="",
            trades_today=3, trades_last_hour=1, daily_pnl=-0.02, last_price=100.5,
        )
        text = build_market_context(closed, SYM, TF, self.cfg, context=ctx)
        self.assertIn("Offene Position: Long BTC/USDT", text)
        self.assertIn("Einstieg 100", text)
        self.assertIn("Stop-Loss 99.4", text)
        self.assertIn("Take-Profit 101", text)
        self.assertIn("Handel aktiv", text)
        self.assertIn("3 von 20 Trades heute", text)
        self.assertIn("1 von 5 in der letzten Stunde", text)
        self.assertIn("-0.02 €", text)

    def test_context_without_position_and_halted(self):
        closed = self.candles[:80]
        ctx = StrategyContext(symbol=SYM, timeframe=TF, halted=True)
        text = build_market_context(closed, SYM, TF, self.cfg, context=ctx)
        self.assertIn("Offene Position: Keine", text)
        self.assertIn("NOT-AUS aktiv", text)

    def test_messages_have_system_prompt_and_json_instruction(self):
        messages = build_messages(self.candles[:80], SYM, TF, self.cfg)
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        self.assertIn("JSON", messages[0]["content"])
        self.assertIn("BUY", messages[0]["content"])
        self.assertIn("HOLD", messages[0]["content"])
        self.assertIn("Antworte jetzt nur mit dem JSON-Objekt", messages[1]["content"])


# ---------------------------------------------------------------------------- Client gegen Fake-Server
class LmStudioClientTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeLmServer()
        self.addCleanup(self.server.close)

    def test_check_ok_with_configured_model(self):
        client = LmStudioClient(self.server.base_url, "qwen-test", 5.0)
        result = client.check()
        self.assertTrue(result.ok)
        self.assertEqual(result.model, "qwen-test")
        self.assertIn("qwen-test", result.message)

    def test_check_ok_with_empty_model_uses_first_loaded(self):
        self.server.models = ["erstes-modell", "zweites-modell"]
        client = LmStudioClient(self.server.base_url, "", 5.0)
        result = client.check()
        self.assertTrue(result.ok)
        self.assertEqual(result.model, "erstes-modell")
        self.assertIn("erstes-modell", result.message)

    def test_check_reports_missing_model(self):
        client = LmStudioClient(self.server.base_url, "gibts-nicht", 5.0)
        result = client.check()
        self.assertFalse(result.ok)
        self.assertIn("gibts-nicht", result.message)
        self.assertIn("qwen-test", result.message)

    def test_check_reports_no_model_loaded(self):
        self.server.models = []
        result = LmStudioClient(self.server.base_url, "", 5.0).check()
        self.assertFalse(result.ok)
        self.assertIn("kein Modell geladen", result.message)

    def test_check_reports_http_error(self):
        self.server.models_status = 500
        result = LmStudioClient(self.server.base_url, "", 5.0).check()
        self.assertFalse(result.ok)
        self.assertIn("HTTP-Fehler 500", result.message)

    def test_check_reports_connection_refused(self):
        client = LmStudioClient(f"http://127.0.0.1:{free_port()}/v1", "", 2.0)
        result = client.check()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, unreachable_message(2.0))

    def test_chat_returns_content_and_sends_model(self):
        self.server.chat_script = [{"content": ok_json("BUY", 0.9, "Kauf.")}]
        self.server.models = ["qwen-test"]
        client = LmStudioClient(self.server.base_url, "qwen-test", 5.0)
        text = client.chat([{"role": "user", "content": "Hallo"}])
        self.assertEqual(json.loads(text)["action"], "BUY")
        self.assertEqual(self.server.chat_requests[0]["model"], "qwen-test")
        self.assertFalse(self.server.chat_requests[0]["stream"])

    def test_chat_uses_first_model_when_none_configured(self):
        self.server.models = ["geladenes-modell"]
        self.server.chat_script = [{"content": ok_json("HOLD", 0.1, "Nichts.")}]
        client = LmStudioClient(self.server.base_url, "", 5.0)
        client.chat([{"role": "user", "content": "Hallo"}])
        self.assertEqual(self.server.chat_requests[0]["model"], "geladenes-modell")

    def test_chat_http_error_raises_friendly(self):
        self.server.chat_script = [{"status": 404, "raw": '{"error": "model not found"}'}]
        client = LmStudioClient(self.server.base_url, "qwen-test", 5.0)
        with self.assertRaises(LmStudioError) as ctx:
            client.chat([{"role": "user", "content": "Hallo"}], temperature=0.0)
        self.assertIn("HTTP-Fehler 404", ctx.exception.message)

    def test_chat_timeout_raises_friendly(self):
        self.server.chat_script = [{"delay": 1.2, "content": ok_json()}]
        client = LmStudioClient(self.server.base_url, "qwen-test", 0.5)
        started = time.monotonic()
        with self.assertRaises(LmStudioError) as ctx:
            client.chat([{"role": "user", "content": "Hallo"}])
        self.assertEqual(ctx.exception.kind, "timeout")
        self.assertEqual(ctx.exception.message, unreachable_message(0.5))
        self.assertLess(time.monotonic() - started, 3.0)

    def test_chat_connection_error_raises_friendly(self):
        client = LmStudioClient(f"http://127.0.0.1:{free_port()}/v1", "qwen-test", 1.0)
        with self.assertRaises(LmStudioError) as ctx:
            client.chat([{"role": "user", "content": "Hallo"}])
        # Windows liefert bei geschlossenem Port teils TimeoutError statt ConnectionRefused.
        self.assertIn(ctx.exception.kind, ("connection", "timeout"))
        self.assertEqual(ctx.exception.message, unreachable_message(1.0))

    def test_chat_bad_json_and_bad_shape_raise(self):
        client = LmStudioClient(self.server.base_url, "qwen-test", 5.0)
        self.server.chat_script = [{"raw": "kein json"}]
        with self.assertRaises(LmStudioError) as ctx:
            client.chat([{"role": "user", "content": "Hallo"}])
        self.assertEqual(ctx.exception.kind, "bad_json")
        self.server.chat_script = [{"body": {"foo": "bar"}}]
        with self.assertRaises(LmStudioError) as ctx2:
            client.chat([{"role": "user", "content": "Hallo"}])
        self.assertEqual(ctx2.exception.kind, "bad_response")
        self.server.chat_script = [{"content": "  "}]
        with self.assertRaises(LmStudioError):
            client.chat([{"role": "user", "content": "Hallo"}])


# ---------------------------------------------------------------------------- Strategie (Leitplanken)
class LmStrategyTestBase(unittest.TestCase):
    def setUp(self):
        self.candles = make_candles(wave_closes(), START)
        self.closed = self.candles[:90]

    def make(self, replies=None, error=None, **cfg_overrides):
        cfg = AppConfig(strategy_mode="lmstudio", **cfg_overrides)
        client = FakeClient(replies=replies, error=error)
        strategy = LmStudioStrategy(cfg, client=client)
        return strategy, client, cfg

    def evaluate(self, strategy, candles=None, context=None):
        candles = candles or self.closed
        strategy.set_context(
            context or StrategyContext(symbol=SYM, timeframe=TF, last_price=candles[-1].close)
        )
        result = strategy.on_candles(candles)
        self.assertIsNone(result, "Die KI-Strategie liefert nie direkt ein Signal; sie arbeitet im Hintergrund")
        self.assertTrue(strategy.wait_idle(3.0), "Hintergrund-Anfrage muss rechtzeitig fertig werden")
        return strategy.take_pending()

    def insight(self, strategy, candles=None):
        return strategy.explain(candles or self.closed)


class LmStudioStrategyTests(LmStrategyTestBase):
    def test_factory_selects_strategy_by_mode(self):
        self.assertIsInstance(create_strategy(AppConfig(strategy_mode="lmstudio")), LmStudioStrategy)
        self.assertIsInstance(create_strategy(AppConfig(strategy_mode="rules")), EmaCrossRsiStrategy)
        # Standard nach ehrlichem Strategie-Vergleich: Trend/DCA (EMA-200-Filter); Donchian ist wählbar
        from candlepilot.strategy import DonchianBreakoutStrategy, TrendDcaStrategy

        self.assertIsInstance(create_strategy(AppConfig()), TrendDcaStrategy)
        self.assertIsInstance(create_strategy(AppConfig(strategy_mode="donchian")), DonchianBreakoutStrategy)

    def test_buy_with_high_confidence_gives_signal(self):
        strategy, client, _ = self.make([ok_json("BUY", 0.85, "Kurs steigt kräftig.")])
        pending = self.evaluate(strategy)
        self.assertEqual(len(pending), 1)
        sig = pending[0]
        self.assertEqual(sig.action, "buy")
        self.assertEqual((sig.symbol, sig.timeframe), (SYM, TF))
        self.assertEqual(sig.time, self.closed[-1].time)
        self.assertAlmostEqual(sig.price, self.closed[-1].close)
        self.assertIn("Kurs steigt kräftig.", sig.reason)
        self.assertIn("0.85", sig.reason)
        insight = self.insight(strategy)
        self.assertEqual(insight.stance, "buy")
        self.assertEqual(insight.action, "KAUF")
        self.assertAlmostEqual(insight.confidence, 0.85)
        self.assertIn("Kurs steigt kräftig.", " ".join(insight.reasons))
        self.assertEqual(client.calls, 1)
        # Zweite Abfrage für dieselbe Kerze startet keine neue Anfrage
        strategy.on_candles(self.closed)
        self.assertTrue(strategy.wait_idle(1.0))
        self.assertEqual(client.calls, 1)

    def test_sell_with_high_confidence_gives_sell_signal(self):
        strategy, _, _ = self.make([ok_json("SELL", 0.77, "Abwärtstrend.")])
        pending = self.evaluate(strategy)
        self.assertEqual([s.action for s in pending], ["sell"])
        self.assertEqual(self.insight(strategy).action, "VERKAUF")

    def test_hold_gives_no_signal(self):
        strategy, _, _ = self.make([ok_json("HOLD", 0.9, "Keine klare Lage.")])
        self.assertEqual(self.evaluate(strategy), [])
        insight = self.insight(strategy)
        self.assertEqual(insight.stance, "wait")
        self.assertEqual(insight.action, "HOLD")
        self.assertAlmostEqual(insight.confidence, 0.9)
        self.assertIn("Keine klare Lage.", " ".join(insight.reasons))
        self.assertIn("Kein Trade", insight.status)

    def test_low_confidence_is_hold(self):
        strategy, _, _ = self.make([ok_json("BUY", 0.59, "Vielleicht.")], lm_min_confidence=0.60)
        self.assertEqual(self.evaluate(strategy), [])
        insight = self.insight(strategy)
        self.assertEqual(insight.stance, "wait")
        self.assertEqual(insight.action, "KAUF")
        self.assertIn("zu wenig Konfidenz", insight.headline)
        self.assertIn("Abgelehnt: Konfidenz unter Schwelle", insight.status)
        self.assertTrue(any("unter der Schwelle 0.60" in r for r in insight.reasons))

    def test_threshold_is_configurable(self):
        strategy, _, cfg = self.make([ok_json("BUY", 0.55, "Leicht positiv.")], lm_min_confidence=0.50)
        self.assertEqual(len(self.evaluate(strategy)), 1)
        # dieselbe Antwort, höhere Schwelle -> HOLD
        cfg.lm_min_confidence = 0.70
        strategy2, _, _ = self.make([ok_json("BUY", 0.55, "Leicht positiv.")], lm_min_confidence=0.70)
        self.assertEqual(self.evaluate(strategy2), [])

    def test_invalid_json_retried_once_then_hold(self):
        strategy, client, _ = self.make(["kein json", "immer noch kein json"])
        self.assertEqual(self.evaluate(strategy), [])
        self.assertEqual(client.calls, 2, "Bei ungültiger Antwort genau einmal erneut versuchen")
        insight = self.insight(strategy)
        self.assertEqual(insight.stance, "error")
        self.assertEqual(insight.action, "HOLD")
        self.assertIn("ungültig", insight.headline.lower())
        self.assertIn("HOLD", insight.reasons[1])

    def test_invalid_json_retry_can_succeed(self):
        strategy, client, _ = self.make(["kaputt", ok_json("BUY", 0.8, "Zweiter Versuch klappt.")])
        pending = self.evaluate(strategy)
        self.assertEqual(client.calls, 2)
        self.assertEqual([s.action for s in pending], ["buy"])
        self.assertEqual(self.insight(strategy).stance, "buy")
        # Die Wiederholung weist das Modell auf das JSON-Format hin
        retry_messages = client.messages[1]
        self.assertEqual(len(retry_messages), len(client.messages[0]) + 2)
        self.assertIn("kein gültiges JSON", retry_messages[-1]["content"])

    def test_invalid_json_is_not_retried_more_than_once(self):
        strategy, client, _ = self.make(['{"action": "BUY", "confidence": 2, "reason": "x"}', "nein", "noch was"])
        self.assertEqual(self.evaluate(strategy), [])
        self.assertEqual(client.calls, 2)

    def test_timeout_is_hold(self):
        error = LmStudioError("Zeitüberschreitung nach 20 s.", kind="timeout")
        strategy, client, _ = self.make(error=error)
        self.assertEqual(self.evaluate(strategy), [])
        self.assertEqual(client.calls, 1, "Bei Zeitüberschreitung kein zweiter Versuch")
        insight = self.insight(strategy)
        self.assertEqual(insight.stance, "error")
        self.assertIn("Zeitüberschreitung", insight.headline)
        self.assertIn("Zeitüberschreitung", insight.status)

    def test_connection_error_is_hold(self):
        error = LmStudioError("LM Studio ist nicht erreichbar (http://127.0.0.1:1234/v1).", kind="connection")
        strategy, client, _ = self.make(error=error)
        self.assertEqual(self.evaluate(strategy), [])
        self.assertEqual(client.calls, 1)
        insight = self.insight(strategy)
        self.assertEqual(insight.stance, "error")
        self.assertIn("LM Studio nicht erreichbar", insight.headline)
        self.assertEqual(insight.status, "LM Studio nicht erreichbar")
        self.assertIn("LM Studio", insight.next_step)
        self.assertIn("Server", insight.next_step)

    def test_unexpected_exception_is_caught(self):
        strategy, _, _ = self.make(error=RuntimeError("Boom"))
        self.assertEqual(self.evaluate(strategy), [])
        insight = self.insight(strategy)
        self.assertEqual(insight.stance, "error")
        self.assertIn("HOLD", insight.headline)

    def test_too_few_candles_no_request(self):
        strategy, client, _ = self.make([ok_json("BUY", 0.9, "x")])
        pending = self.evaluate(strategy, candles=self.candles[:10])
        self.assertEqual(pending, [])
        self.assertEqual(client.calls, 0)
        insight = self.insight(strategy, candles=self.candles[:10])
        self.assertEqual(insight.stance, "insufficient")
        self.assertIn("mehr Kerzen", insight.headline)

    def test_request_runs_in_background_not_blocking_caller(self):
        class SlowClient(FakeClient):
            def chat(self, messages, **kwargs):
                time.sleep(0.3)
                return super().chat(messages, **kwargs)

        cfg = AppConfig(strategy_mode="lmstudio")
        slow = SlowClient(replies=[ok_json("BUY", 0.9, "Langsam.")])
        strategy = LmStudioStrategy(cfg, client=slow)
        strategy.set_context(StrategyContext(symbol=SYM, timeframe=TF))
        started = time.monotonic()
        result = strategy.on_candles(self.closed)
        elapsed = time.monotonic() - started
        self.assertIsNone(result)
        self.assertLess(elapsed, 0.15, "on_candles darf nicht auf die KI warten")
        self.assertIn("prüft", self.insight(strategy).headline)
        self.assertTrue(strategy.wait_idle(3.0))
        self.assertEqual(len(strategy.take_pending()), 1)

    def test_stale_result_for_old_candle_is_discarded(self):
        class SlowClient(FakeClient):
            def chat(self, messages, **kwargs):
                time.sleep(0.25)
                return super().chat(messages, **kwargs)

        cfg = AppConfig(strategy_mode="lmstudio")
        client = SlowClient(replies=[ok_json("BUY", 0.9, "Alt.")])
        strategy = LmStudioStrategy(cfg, client=client)
        strategy.set_context(StrategyContext(symbol=SYM, timeframe=TF))
        strategy.on_candles(self.closed[:90])
        # Neue Kerze trifft ein, während die alte Anfrage noch läuft
        newer = self.candles[:91]
        strategy.on_candles(newer)
        self.assertTrue(strategy.wait_idle(3.0))
        self.assertEqual(strategy.take_pending(), [], "Antwort zur alten Kerze darf nicht handeln")
        self.assertEqual(client.calls, 1)

    def test_prompt_uses_latest_closed_candle_only(self):
        strategy, client, _ = self.make([ok_json("HOLD", 0.2, "x")])
        self.evaluate(strategy)
        sent = client.messages[0][1]["content"]
        self.assertIn("90 abgeschlossene Kerzen", sent)
        self.assertIn(SYM, sent)

    def test_default_explain_before_first_evaluation(self):
        strategy, _, _ = self.make()
        insight = self.insight(strategy)
        self.assertEqual(insight.stance, "wait")
        self.assertIn("wartet", insight.headline)
        self.assertIn("Verbindung testen", insight.next_step)


# ---------------------------------------------------------------------------- Engine + KI
class EngineWithAiTests(unittest.TestCase):
    def setUp(self):
        self.candles = make_candles(wave_closes(), START)

    def make_engine(self, replies, **cfg_overrides):
        cfg = AppConfig(strategy_mode="lmstudio", **cfg_overrides)
        account = PaperAccount(cfg.starting_balance, cfg.fee_rate_pct, cfg.spread_pct)
        client = FakeClient(replies=replies)
        strategy = LmStudioStrategy(cfg, client=client)
        engine = TradingEngine(cfg, account, strategy, RiskManager(cfg), None)
        # Erster Abruf merkt sich nur den Ausgangspunkt, der zweite wertet die neue Kerze aus.
        engine.on_candles(SYM, TF, self.candles[:89], now_ms=START + 89 * STEP_MS)
        engine.on_candles(SYM, TF, self.candles[:90], now_ms=START + 90 * STEP_MS)
        return engine, strategy, client, cfg

    def finish(self, engine, strategy, now_ms=None):
        self.assertTrue(strategy.wait_idle(3.0))
        now = now_ms if now_ms is not None else START + 90 * STEP_MS
        return engine.poll_strategy(now_ms=now)

    def test_buy_signal_opens_paper_position_through_risk_checks(self):
        engine, strategy, client, _ = self.make_engine([ok_json("BUY", 0.85, "Kurs steigt.")])
        self.assertEqual(client.calls, 1)
        events = self.finish(engine, strategy)
        self.assertEqual(len(events), 1)
        trade = engine.open_trade
        self.assertIsNotNone(trade, "Die KI-Antwort muss wie ein Signal behandelt werden")
        self.assertEqual((trade.symbol, trade.timeframe), (SYM, TF))
        # Ausgeführt zum letzten Live-Kurs (Ask = Kurs + halber Spread), nicht zum Schlusskurs der alten Kerze
        self.assertAlmostEqual(trade.entry_price, self.candles[89].close * (1 + 0.00025), places=4)
        sig = engine.signals[-1]
        self.assertTrue(sig.executed)
        self.assertEqual(sig.note, "Ausgeführt")
        self.assertIn("Kurs steigt.", sig.reason)
        insight = strategy.explain(self.candles[:90])
        self.assertEqual(insight.stance, "buy")
        self.assertEqual(insight.status, "Ausgeführt")
        self.assertIn("Ausgeführt", insight.headline)
        # Kein zweites Ausführen beim nächsten Abholen
        self.assertEqual(engine.poll_strategy(now_ms=START + 91 * STEP_MS), [])
        self.assertEqual(len(engine.trades), 1)

    def test_sell_signal_closes_open_position(self):
        engine, strategy, _, _ = self.make_engine(
            [ok_json("BUY", 0.9, "Kauf."), ok_json("SELL", 0.8, "Verkauf.")]
        )
        self.finish(engine, strategy)
        self.assertIsNotNone(engine.open_trade)
        # Nächste Kerze, neues KI-Signal
        engine.on_candles(SYM, TF, self.candles[:91], now_ms=START + 91 * STEP_MS)
        self.finish(engine, strategy, now_ms=START + 91 * STEP_MS)
        self.assertIsNone(engine.open_trade)
        trade = engine.trades[0]
        self.assertEqual(trade.exit_reason, "signal")
        self.assertEqual(engine.signals[-1].note, "Position geschlossen")
        self.assertEqual(strategy.explain(self.candles[:91]).status, "Position geschlossen")

    def test_hold_does_not_trade(self):
        engine, strategy, _, _ = self.make_engine([ok_json("HOLD", 0.95, "Abwarten.")])
        self.assertEqual(self.finish(engine, strategy), [])
        self.assertEqual(engine.trades, [])
        self.assertEqual(engine.signals, [])
        insight = strategy.explain(self.candles[:90])
        self.assertEqual(insight.action, "HOLD")
        self.assertEqual(insight.status, "Kein Trade")

    def test_risk_rejects_when_position_already_open(self):
        engine, strategy, _, _ = self.make_engine([ok_json("BUY", 0.9, "Noch ein Kauf.")])
        engine.open_position(SYM, TF, 100.0, START + 1000)
        events = self.finish(engine, strategy)
        self.assertEqual(len(events), 1)
        self.assertEqual(len(engine.trades), 1, "Kein Nachkaufen")
        sig = engine.signals[-1]
        self.assertFalse(sig.executed)
        self.assertIn("Nicht ausgeführt", sig.note)
        self.assertIn("Nachkaufen", sig.note)
        insight = strategy.explain(self.candles[:90])
        self.assertEqual(insight.stance, "wait")
        self.assertEqual(insight.status, "Abgelehnt: Position bereits offen (kein Nachkaufen)")
        self.assertIn("abgelehnt", insight.headline)
        self.assertTrue(any("Abgelehnt: " in r for r in insight.reasons))

    def test_risk_rejects_daily_limit(self):
        engine, strategy, _, _ = self.make_engine(
            [ok_json("BUY", 0.9, "Kauf.")], max_trades_per_day=1, max_trades_per_hour=50
        )
        # Ein abgeschlossener Trade heute verbraucht das Tages-Limit
        trade = engine.open_position(SYM, TF, 100.0, START + 1000)
        engine.close_open_position(100.5, START + 2000, "manual")
        self.assertIsNotNone(trade.pnl)
        now = START + 90 * STEP_MS
        events = self.finish(engine, strategy, now_ms=now)
        self.assertEqual(len(events), 1)
        self.assertIsNone(engine.open_trade)
        sig = engine.signals[-1]
        self.assertFalse(sig.executed)
        self.assertIn("Tages-Limit", sig.note)
        insight = strategy.explain(self.candles[:90])
        self.assertEqual(insight.stance, "wait")
        self.assertIn("Abgelehnt: Tages-Limit erreicht", insight.status)

    def test_emergency_stop_blocks_ai_trade(self):
        engine, strategy, _, _ = self.make_engine([ok_json("BUY", 0.9, "Kauf.")])
        engine.emergency_stop(now_ms=START + 90 * STEP_MS)
        events = self.finish(engine, strategy)
        self.assertEqual(len(events), 1)
        self.assertIsNone(engine.open_trade)
        self.assertEqual(engine.trades, [])
        sig = engine.signals[-1]
        self.assertFalse(sig.executed)
        self.assertIn("Not-Aus", sig.note)
        insight = strategy.explain(self.candles[:90])
        self.assertEqual(insight.status, "Abgelehnt: Not-Aus aktiv")

    def test_lm_failure_does_not_trade(self):
        cfg = AppConfig(strategy_mode="lmstudio")
        account = PaperAccount(cfg.starting_balance, cfg.fee_rate_pct, cfg.spread_pct)
        strategy = LmStudioStrategy(cfg, client=FakeClient(error=LmStudioError("nicht erreichbar", kind="connection")))
        engine = TradingEngine(cfg, account, strategy, RiskManager(cfg), None)
        engine.on_candles(SYM, TF, self.candles[:89], now_ms=START + 89 * STEP_MS)
        engine.on_candles(SYM, TF, self.candles[:90], now_ms=START + 90 * STEP_MS)
        strategy.wait_idle(3.0)
        self.assertEqual(engine.poll_strategy(now_ms=START + 90 * STEP_MS), [])
        self.assertEqual(engine.trades, [])
        self.assertEqual(engine.signals, [])
        self.assertEqual(strategy.explain(self.candles[:90]).status, "LM Studio nicht erreichbar")

    def test_signal_for_other_symbol_is_discarded(self):
        engine, strategy, _, _ = self.make_engine([ok_json("BUY", 0.9, "Kauf.")])
        # Der Nutzer wechselt das Symbol, bevor die Antwort da ist
        engine.last_symbol = "ETH/USDT"
        self.assertEqual(self.finish(engine, strategy), [])
        self.assertEqual(engine.trades, [])

    def test_build_engine_uses_lmstudio_mode_and_persists(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        storage = Storage(Path(tmp.name))
        cfg = AppConfig(strategy_mode="lmstudio", lm_model="qwen-test", lm_min_confidence=0.7)
        cfg.save(storage.config_path)
        engine = build_engine(AppConfig.load(storage.config_path), storage)
        self.assertIsInstance(engine.strategy, LmStudioStrategy)
        self.assertEqual(engine.strategy.client.model, "qwen-test")
        self.assertAlmostEqual(engine.strategy.config.lm_min_confidence, 0.7)


class ConfigTests(unittest.TestCase):
    def test_lm_fields_saved_and_loaded(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "config.json"
        cfg = AppConfig(
            strategy_mode="lmstudio",
            lm_base_url="http://localhost:1234/v1",
            lm_model="llama-test",
            lm_timeout=45.0,
            lm_min_confidence=0.75,
        )
        cfg.save(path)
        loaded = AppConfig.load(path)
        self.assertEqual(loaded.strategy_mode, "lmstudio")
        self.assertEqual(loaded.lm_base_url, "http://localhost:1234/v1")
        self.assertEqual(loaded.lm_model, "llama-test")
        self.assertAlmostEqual(loaded.lm_timeout, 45.0)
        self.assertAlmostEqual(loaded.lm_min_confidence, 0.75)

    def test_invalid_values_fall_back_safely(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "config.json"
        path.write_text(
            json.dumps({"strategy_mode": "irgendwas", "lm_timeout": 9999, "lm_min_confidence": -3}),
            encoding="utf-8",
        )
        loaded = AppConfig.load(path)
        self.assertEqual(loaded.strategy_mode, "trend_dca")
        self.assertLessEqual(loaded.lm_timeout, 120.0)
        self.assertGreaterEqual(loaded.lm_min_confidence, 0.0)


if __name__ == "__main__":
    unittest.main()
