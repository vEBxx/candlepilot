import unittest
from unittest.mock import patch

from candlepilot.market_data import (
    BinanceProvider,
    BybitProvider,
    MarketDataClient,
    MarketDataError,
    OkxProvider,
    _build_candles,
)


class BuildCandlesTests(unittest.TestCase):
    def test_sorts_dedupes_and_filters(self):
        rows = [
            (2000, "2", "3", "1", "2.5", "10"),
            (1000, "1", "2", "0.5", "1.5", "5"),
            (2000, "2", "3.5", "1", "2.7", "11"),   # doppelt -> letzter gewinnt
            (3000, "x", "3", "1", "2", "1"),        # ungültig -> Fehler
        ]
        with self.assertRaises(MarketDataError):
            _build_candles(rows)
        candles = _build_candles(rows[:3])
        self.assertEqual([c.time for c in candles], [1000, 2000])
        self.assertEqual(candles[0].close, 1.5)
        self.assertEqual(candles[1].close, 2.7)
        self.assertEqual(candles[0].volume, 5.0)

    def test_skips_invalid_prices(self):
        rows = [
            (1000, "1", "2", "0.5", "1.5", "5"),
            (2000, "0", "2", "0.5", "1.5", "5"),      # Preis 0 -> übersprungen
            (3000, "1", "0.1", "2", "1.5", "5"),      # high < low -> übersprungen
        ]
        self.assertEqual([c.time for c in _build_candles(rows)], [1000])


class ProviderParsingTests(unittest.TestCase):
    BINANCE = [
        [1700000000000, "100.0", "101.0", "99.0", "100.5", "12.5", 1700000059999, "0", 10, "0", "0", "0"],
        [1700000060000, "100.5", "102.0", "100.0", "101.5", "8.0", 1700000119999, "0", 5, "0", "0", "0"],
    ]
    OKX = {
        "code": "0",
        "msg": "",
        "data": [
            ["1700000060000", "100.5", "102.0", "100.0", "101.5", "8.0", "0", "0", "0"],  # neueste zuerst
            ["1700000000000", "100.0", "101.0", "99.0", "100.5", "12.5", "0", "0", "1"],
        ],
    }
    BYBIT = {
        "retCode": 0,
        "retMsg": "OK",
        "result": {
            "category": "spot",
            "symbol": "BTCUSDT",
            "list": [
                ["1700000060000", "100.5", "102.0", "100.0", "101.5", "8.0", "810.0"],  # neueste zuerst
                ["1700000000000", "100.0", "101.0", "99.0", "100.5", "12.5", "1250.0"],
            ],
        },
    }

    def test_binance_parsing_and_url(self):
        with patch("candlepilot.market_data._http_get_json", return_value=self.BINANCE) as mock:
            candles = BinanceProvider().fetch("BTC/USDT", "1m", 300)
            url = mock.call_args[0][0]
        self.assertIn("api.binance.com/api/v3/klines", url)
        self.assertIn("symbol=BTCUSDT", url)
        self.assertIn("interval=1m", url)
        self.assertEqual([c.time for c in candles], [1700000000000, 1700000060000])
        self.assertEqual(candles[-1].close, 101.5)
        self.assertEqual(candles[0].high, 101.0)

    def test_binance_error_message(self):
        with patch("candlepilot.market_data._http_get_json", return_value={"code": 0, "msg": "Service unavailable"}):
            with self.assertRaises(MarketDataError):
                BinanceProvider().fetch("BTC/USDT", "1m", 10)

    def test_okx_parsing_is_ascending(self):
        with patch("candlepilot.market_data._http_get_json", return_value=self.OKX) as mock:
            candles = OkxProvider().fetch("ETH/USDT", "5m", 300)
            url = mock.call_args[0][0]
        self.assertIn("instId=ETH-USDT", url)
        self.assertIn("bar=5m", url)
        self.assertEqual([c.time for c in candles], [1700000000000, 1700000060000])
        self.assertEqual(candles[0].open, 100.0)
        self.assertEqual(candles[-1].close, 101.5)

    def test_okx_error_code(self):
        with patch("candlepilot.market_data._http_get_json", return_value={"code": "51001", "msg": "bad instId"}):
            with self.assertRaises(MarketDataError):
                OkxProvider().fetch("XYZ/USDT", "1m", 10)

    def test_bybit_parsing_is_ascending(self):
        with patch("candlepilot.market_data._http_get_json", return_value=self.BYBIT) as mock:
            candles = BybitProvider().fetch("SOL/USDT", "5m", 300)
            url = mock.call_args[0][0]
        self.assertIn("category=spot", url)
        self.assertIn("symbol=SOLUSDT", url)
        self.assertIn("interval=5", url)
        self.assertEqual([c.time for c in candles], [1700000000000, 1700000060000])
        self.assertEqual(candles[-1].close, 101.5)

    def test_bybit_error(self):
        with patch("candlepilot.market_data._http_get_json", return_value={"retCode": 10001, "retMsg": "blocked"}):
            with self.assertRaises(MarketDataError):
                BybitProvider().fetch("BTC/USDT", "1m", 10)

    def test_unsupported_timeframe(self):
        with self.assertRaises(MarketDataError):
            BybitProvider().fetch("BTC/USDT", "15m", 10)


class FakeProvider:
    def __init__(self, label, fail=False):
        self.label = label
        self.fail = fail
        self.calls = 0

    def fetch(self, symbol, timeframe, limit=300):
        self.calls += 1
        if self.fail:
            raise MarketDataError("kaputt")
        return [
            __import__("candlepilot.models", fromlist=["Candle"]).Candle(1000, 1, 1, 1, 1),
            __import__("candlepilot.models", fromlist=["Candle"]).Candle(2000, 1, 1, 1, 1),
        ]


class MarketDataClientTests(unittest.TestCase):
    def test_fallback_to_next_provider(self):
        a, b = FakeProvider("A", fail=True), FakeProvider("B")
        client = MarketDataClient([a, b])
        candles, label = client.fetch("BTC/USDT", "1m")
        self.assertEqual(label, "B")
        self.assertEqual(len(candles), 2)
        self.assertEqual((a.calls, b.calls), (1, 1))
        # B bleibt bevorzugt
        _, label = client.fetch("BTC/USDT", "1m")
        self.assertEqual(label, "B")
        self.assertEqual((a.calls, b.calls), (1, 2))

    def test_all_fail_raises_with_details(self):
        client = MarketDataClient([FakeProvider("A", fail=True), FakeProvider("B", fail=True)])
        with self.assertRaises(MarketDataError) as ctx:
            client.fetch("BTC/USDT", "1m")
        self.assertIn("A", str(ctx.exception))
        self.assertIn("B", str(ctx.exception))

    def test_recovers_when_preferred_provider_fails(self):
        a, b = FakeProvider("A"), FakeProvider("B")
        client = MarketDataClient([a, b])
        self.assertEqual(client.fetch("BTC/USDT", "1m")[1], "A")
        a.fail = True
        self.assertEqual(client.fetch("BTC/USDT", "1m")[1], "B")
        a.fail = False
        self.assertEqual(client.fetch("BTC/USDT", "1m")[1], "B")


if __name__ == "__main__":
    unittest.main()
