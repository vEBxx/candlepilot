"""Tests für den Börsen-Client gegen lokale Fake-Börsen (kein echtes Netzwerk, keine echten Schlüssel).

Geprüft: Signatur/Header, Order senden, Teilausführung, Fehler, Zeitüberschreitung,
Verbindungsfehler, Kontostand, und dass Schlüssel/Secret nie in Meldungen oder Ausgaben auftauchen.
"""

import base64
import hashlib
import hmac
import json
import socket
import sys
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from candlepilot.exchange import (
    BinanceExchange,
    ExchangeError,
    Fill,
    OkxExchange,
    make_exchange,
)

API_KEY = "fake-api-key-1234567890abcdef"
API_SECRET = "fake-secret-0987654321fedcba"
PASSPHRASE = "fake-passphrase-4711"


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    """Test-Server, der abgebrochene Client-Verbindungen still hinnimmt.

    Auf Windows meldet der Server beim Schließen eines Verbindungs-Sockets
    ConnectionAbortedError [WinError 10053]. Das ist im Test kein Fehler.
    """

    daemon_threads = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
            return
        super().handle_error(request, client_address)


# ---------------------------------------------------------------------------- Fake Binance
class FakeBinanceServer:
    def __init__(self):
        self.api_key = API_KEY
        self.api_secret = API_SECRET
        self.mode = "fill"  # fill | partial | error | slow
        self.delay = 1.2
        self.orders: list[dict] = []
        self.account_requests = 0
        self.btc_free = 0.01
        self.signature_errors = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _send(self, status: int, payload: dict):
                body = json.dumps(payload).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (ConnectionError, OSError):
                    pass

            def _verify(self, query: str) -> bool:
                if self.headers.get("X-MBX-APIKEY") != outer.api_key:
                    self._send(401, {"code": -2015, "msg": "Invalid API-key, IP, or permissions for action."})
                    return False
                pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
                sig = ""
                rest = []
                for k, v in pairs:
                    if k == "signature":
                        sig = v
                    else:
                        rest.append((k, v))
                expected = hmac.new(
                    outer.api_secret.encode(), urllib.parse.urlencode(rest).encode(), hashlib.sha256
                ).hexdigest()
                if not hmac.compare_digest(sig, expected):
                    outer.signature_errors += 1
                    self._send(401, {"code": -1022, "msg": "Signature for this request is not valid."})
                    return False
                return True

            def do_GET(self):
                parts = urllib.parse.urlsplit(self.path)
                if parts.path != "/api/v3/account":
                    self._send(404, {"code": -1, "msg": "not found"})
                    return
                if not self._verify(parts.query):
                    return
                outer.account_requests += 1
                self._send(200, {"balances": [
                    {"asset": "BTC", "free": str(outer.btc_free), "locked": "0"},
                    {"asset": "USDT", "free": "50.0", "locked": "0"},
                ]})

            def do_POST(self):
                parts = urllib.parse.urlsplit(self.path)
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length:
                    self.rfile.read(length)
                if parts.path != "/api/v3/order":
                    self._send(404, {"code": -1, "msg": "not found"})
                    return
                if not self._verify(parts.query):
                    return
                params = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
                outer.orders.append(params)
                if outer.mode == "slow":
                    time.sleep(outer.delay)
                if outer.mode == "error":
                    self._send(400, {"code": -2010, "msg": "Account has insufficient balance for requested action."})
                    return
                side = params.get("side", "BUY")
                if side == "BUY":
                    full_qty = 0.01
                    full_quote = float(params.get("quoteOrderQty", "1"))
                else:
                    full_qty = float(params.get("quantity", "0.01"))
                    full_quote = full_qty * 101.0
                partial = outer.mode == "partial"
                qty = full_qty / 2 if partial else full_qty
                quote = full_quote / 2 if partial else full_quote
                fills = (
                    [{"price": str(quote / qty), "qty": str(qty), "commission": "0.00001", "commissionAsset": "BTC"}]
                    if side == "BUY"
                    else [{"price": "101.0", "qty": str(qty), "commission": "0.00101", "commissionAsset": "USDT"}]
                )
                self._send(200, {
                    "symbol": params.get("symbol", "BTCUSDT"),
                    "orderId": 4711,
                    "status": "PARTIALLY_FILLED" if partial else "FILLED",
                    "executedQty": str(qty),
                    "cummulativeQuoteQty": str(quote),
                    "fills": fills,
                })

        self.server = QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


# ---------------------------------------------------------------------------- Fake OKX
class FakeOkxServer:
    def __init__(self):
        self.api_key = API_KEY
        self.api_secret = API_SECRET
        self.passphrase = PASSPHRASE
        self.mode = "fill"  # fill | partial | error
        self.order_bodies: list[dict] = []
        self.signature_errors = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _send(self, status: int, payload: dict):
                body = json.dumps(payload).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (ConnectionError, OSError):
                    pass

            def _verify(self, method: str, path: str, body: str) -> bool:
                if self.headers.get("OK-ACCESS-KEY") != outer.api_key:
                    self._send(401, {"code": "50111", "msg": "Invalid OK-ACCESS-KEY"})
                    return False
                if self.headers.get("OK-ACCESS-PASSPHRASE") != outer.passphrase:
                    self._send(401, {"code": "50105", "msg": "Passphrase incorrect"})
                    return False
                ts = self.headers.get("OK-ACCESS-TIMESTAMP", "")
                sign = self.headers.get("OK-ACCESS-SIGN", "")
                message = ts + method + path + body
                expected = base64.b64encode(
                    hmac.new(outer.api_secret.encode(), message.encode(), hashlib.sha256).digest()
                ).decode()
                if not hmac.compare_digest(sign, expected):
                    outer.signature_errors += 1
                    self._send(401, {"code": "50113", "msg": "Invalid Sign"})
                    return False
                return True

            def do_POST(self):
                parts = urllib.parse.urlsplit(self.path)
                length = int(self.headers.get("Content-Length", "0") or 0)
                body = self.rfile.read(length).decode("utf-8") if length else ""
                if not self._verify("POST", parts.path, body):
                    return
                if parts.path != "/api/v5/trade/order":
                    self._send(404, {"code": "404", "msg": "not found"})
                    return
                payload = json.loads(body)
                outer.order_bodies.append(payload)
                if outer.mode == "error":
                    self._send(200, {"code": "1", "msg": "Order failed", "data": [{"sCode": "51008", "sMsg": "Order failed. Insufficient balance"}]})
                    return
                self._send(200, {"code": "0", "msg": "", "data": [{"ordId": "OK1", "sCode": "0", "sMsg": ""}]})

            def do_GET(self):
                parts = urllib.parse.urlsplit(self.path)
                if not self._verify("GET", parts.path + ("?" + parts.query if parts.query else ""), ""):
                    return
                if parts.path == "/api/v5/trade/order":
                    self._send(200, {"code": "0", "data": [{
                        "ordId": "OK1",
                        "state": "partially_filled" if outer.mode == "partial" else "filled",
                        "accFillSz": "0.01",
                        "avgPx": "100.5",
                        "fee": "-0.01",
                        "feeCcy": "USDT",
                    }]})
                elif parts.path == "/api/v5/account/balance":
                    self._send(200, {"code": "0", "data": [{"details": [
                        {"ccy": "BTC", "availBal": "0.0123", "eq": "0.0123"},
                        {"ccy": "USDT", "availBal": "50", "eq": "50"},
                    ]}]})
                else:
                    self._send(404, {"code": "404", "msg": "not found"})

        self.server = QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


# ---------------------------------------------------------------------------- Tests
class BinanceClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = FakeBinanceServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.fake.stop()

    def setUp(self):
        self.fake.mode = "fill"
        self.fake.orders.clear()
        self.fake.btc_free = 0.01
        self.fake.signature_errors = 0
        self.client = BinanceExchange(API_KEY, API_SECRET, base_url=self.fake.base_url, timeout=3.0)

    def assert_no_secrets(self, text: str):
        self.assertNotIn(API_KEY, text)
        self.assertNotIn(API_SECRET, text)

    def test_buy_fill(self):
        fill = self.client.market_buy("BTC/USDT", 1.0)
        self.assertIsInstance(fill, Fill)
        self.assertEqual(fill.order_id, "4711")
        self.assertAlmostEqual(fill.filled_qty, 0.01)
        self.assertAlmostEqual(fill.quote_amount, 1.0)
        self.assertAlmostEqual(fill.avg_price, 100.0)
        self.assertEqual(fill.fee_quote, 0.0)  # Gebühr in BTC abgerechnet
        self.assertFalse(fill.partial)
        order = self.fake.orders[0]
        self.assertEqual(order["symbol"], "BTCUSDT")
        self.assertEqual(order["side"], "BUY")
        self.assertEqual(order["type"], "MARKET")
        self.assertEqual(order["quoteOrderQty"], "1")
        self.assertIn("timestamp", order)
        self.assertEqual(self.fake.signature_errors, 0)

    def test_sell_fill_with_quote_fee(self):
        fill = self.client.market_sell("BTC/USDT", 0.02)
        self.assertAlmostEqual(fill.filled_qty, 0.02)
        self.assertAlmostEqual(fill.quote_amount, 0.02 * 101.0)
        self.assertAlmostEqual(fill.avg_price, 101.0)
        self.assertAlmostEqual(fill.fee_quote, 0.00101)
        order = self.fake.orders[0]
        self.assertEqual(order["side"], "SELL")
        self.assertEqual(order["quantity"], "0.02")

    def test_partial_fill(self):
        self.fake.mode = "partial"
        fill = self.client.market_buy("BTC/USDT", 1.0)
        self.assertTrue(fill.partial)
        self.assertAlmostEqual(fill.filled_qty, 0.005)
        self.assertAlmostEqual(fill.quote_amount, 0.5)
        self.assertEqual(fill.status, "PARTIALLY_FILLED")

    def test_exchange_error_is_clear_and_has_no_keys(self):
        self.fake.mode = "error"
        with self.assertRaises(ExchangeError) as ctx:
            self.client.market_buy("BTC/USDT", 1.0)
        err = ctx.exception
        self.assertEqual(err.kind, "rejected")
        self.assertIn("Account has insufficient balance", err.message)
        self.assertIn("HTTP 400", err.message)
        self.assert_no_secrets(err.message)
        self.assert_no_secrets(str(err))
        self.assert_no_secrets(repr(self.client))

    def test_wrong_secret_is_rejected_and_key_not_leaked(self):
        bad = BinanceExchange(API_KEY, "wrong-secret-xyz", base_url=self.fake.base_url, timeout=3.0)
        with self.assertRaises(ExchangeError) as ctx:
            bad.market_buy("BTC/USDT", 1.0)
        self.assertIn("Signature", ctx.exception.message)
        self.assertNotIn(API_KEY, ctx.exception.message)
        self.assertNotIn("wrong-secret-xyz", ctx.exception.message)
        wrong_key = BinanceExchange("wrong-key-abc", API_SECRET, base_url=self.fake.base_url, timeout=3.0)
        with self.assertRaises(ExchangeError) as ctx2:
            wrong_key.market_sell("BTC/USDT", 0.01)
        self.assertIn("Invalid API-key", ctx2.exception.message)
        self.assertNotIn("wrong-key-abc", ctx2.exception.message)

    def test_timeout_is_reported(self):
        self.fake.mode = "slow"
        self.fake.delay = 1.0
        client = BinanceExchange(API_KEY, API_SECRET, base_url=self.fake.base_url, timeout=0.35)
        start = time.monotonic()
        with self.assertRaises(ExchangeError) as ctx:
            client.market_buy("BTC/USDT", 1.0)
        self.assertEqual(ctx.exception.kind, "timeout")
        self.assertIn("nicht erreichbar oder Zeitüberschreitung", ctx.exception.message)
        self.assertLess(time.monotonic() - start, 0.95)
        self.assert_no_secrets(ctx.exception.message)

    def test_connection_error_is_reported(self):
        port = free_port()
        client = BinanceExchange(API_KEY, API_SECRET, base_url=f"http://127.0.0.1:{port}", timeout=1.0)
        with self.assertRaises(ExchangeError) as ctx:
            client.market_buy("BTC/USDT", 1.0)
        # Windows liefert bei geschlossenem Port teils TimeoutError statt ConnectionRefused.
        self.assertIn(ctx.exception.kind, ("connection", "timeout"))
        self.assertIn("nicht erreichbar oder Zeitüberschreitung", ctx.exception.message)
        self.assert_no_secrets(ctx.exception.message)

    def test_base_balance(self):
        self.assertEqual(self.client.base_balance("BTC/USDT"), 0.01)
        self.assertGreaterEqual(self.fake.account_requests, 1)
        self.fake.btc_free = 0.0
        self.assertEqual(self.client.base_balance("BTC/USDT"), 0.0)


class OkxClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = FakeOkxServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.fake.stop()

    def setUp(self):
        self.fake.mode = "fill"
        self.fake.order_bodies.clear()
        self.fake.signature_errors = 0
        self.client = OkxExchange(API_KEY, API_SECRET, PASSPHRASE, base_url=self.fake.base_url, timeout=3.0)

    def assert_no_secrets(self, text: str):
        self.assertNotIn(API_KEY, text)
        self.assertNotIn(API_SECRET, text)
        self.assertNotIn(PASSPHRASE, text)

    def test_buy_fill_and_order_body(self):
        fill = self.client.market_buy("BTC/USDT", 1.0)
        self.assertEqual(fill.order_id, "OK1")
        self.assertAlmostEqual(fill.filled_qty, 0.01)
        self.assertAlmostEqual(fill.avg_price, 100.5)
        self.assertAlmostEqual(fill.quote_amount, 1.005)
        self.assertAlmostEqual(fill.fee_quote, 0.01)
        self.assertFalse(fill.partial)
        body = self.fake.order_bodies[0]
        self.assertEqual(body["instId"], "BTC-USDT")
        self.assertEqual(body["tdMode"], "cash")
        self.assertEqual(body["side"], "buy")
        self.assertEqual(body["ordType"], "market")
        self.assertEqual(body["sz"], "1")  # Market-Buy: sz ist der Quote-Betrag
        self.assertEqual(self.fake.signature_errors, 0)

    def test_sell_partial_fill(self):
        self.fake.mode = "partial"
        fill = self.client.market_sell("BTC/USDT", 0.02)
        self.assertEqual(fill.partial, True)
        self.assertEqual(self.fake.order_bodies[0]["side"], "sell")
        self.assertEqual(self.fake.order_bodies[0]["sz"], "0.02")

    def test_error_message_without_secrets(self):
        self.fake.mode = "error"
        with self.assertRaises(ExchangeError) as ctx:
            self.client.market_buy("BTC/USDT", 1.0)
        self.assertEqual(ctx.exception.kind, "rejected")
        self.assertIn("Insufficient balance", ctx.exception.message)
        self.assert_no_secrets(ctx.exception.message)
        self.assert_no_secrets(repr(self.client))

    def test_wrong_passphrase_rejected(self):
        bad = OkxExchange(API_KEY, API_SECRET, "wrong-pass", base_url=self.fake.base_url, timeout=3.0)
        with self.assertRaises(ExchangeError) as ctx:
            bad.market_buy("BTC/USDT", 1.0)
        self.assertIn("Passphrase", ctx.exception.message)
        self.assertNotIn("wrong-pass", ctx.exception.message)

    def test_base_balance(self):
        self.assertAlmostEqual(self.client.base_balance("BTC/USDT"), 0.0123)


class FactoryTests(unittest.TestCase):
    def test_factory(self):
        self.assertIsInstance(make_exchange("binance", API_KEY, API_SECRET), BinanceExchange)
        self.assertIsInstance(make_exchange("okx", API_KEY, API_SECRET, PASSPHRASE), OkxExchange)
        with self.assertRaises(ValueError):
            make_exchange("bitfinex", API_KEY, API_SECRET)
        with self.assertRaises(ValueError):
            make_exchange("binance", "", API_SECRET)


if __name__ == "__main__":
    unittest.main()
