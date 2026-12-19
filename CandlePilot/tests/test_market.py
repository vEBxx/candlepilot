import unittest

from candlepilot.market import (
    DAY_MS,
    fmt_compact,
    market_sentiment,
    market_snapshot,
    window_label,
)
from candlepilot.models import Candle
from tests.helpers import make_candles

START = 1_700_000_000_000
MIN = 60_000


def candle(time_ms, open_, high, low, close, volume=1.0):
    return Candle(time_ms, open_, high, low, close, volume)


class MarketSnapshotTests(unittest.TestCase):
    def test_empty_returns_none(self):
        self.assertIsNone(market_snapshot([]))

    def test_single_candle(self):
        snap = market_snapshot([candle(START, 100.0, 105.0, 99.0, 102.0, 3.0)])
        self.assertIsNotNone(snap)
        self.assertAlmostEqual(snap.last_price, 102.0)
        self.assertAlmostEqual(snap.change_abs, 2.0)
        self.assertAlmostEqual(snap.change_pct, 2.0)
        self.assertAlmostEqual(snap.high, 105.0)
        self.assertAlmostEqual(snap.low, 99.0)
        self.assertAlmostEqual(snap.volume_base, 3.0)
        self.assertAlmostEqual(snap.volume_quote, 3.0 * (105.0 + 99.0 + 102.0) / 3.0)
        self.assertEqual(snap.window_ms, 0)
        self.assertFalse(snap.covers_24h)
        self.assertEqual(snap.sparkline, (102.0,))

    def test_window_limited_to_24h(self):
        # 10-Minuten-Kerzen über 30 Stunden; nur die letzten 24 h zählen
        count = 30 * 6 + 1  # 181 Kerzen von t=0 bis t=30h
        step = 10 * MIN
        candles = []
        for i in range(count):
            t = START + i * step
            price = 100.0 + i  # steigende Kurse
            candles.append(candle(t, price - 0.5, price + 2.0, price - 2.0, price, 2.0))
        snap = market_snapshot(candles)
        last_t = candles[-1].time
        self.assertEqual(snap.window_ms, DAY_MS)
        self.assertTrue(snap.covers_24h)
        self.assertEqual(snap.window_candles, 6 * 24 + 1)
        expected_first = next(c for c in candles if c.time >= last_t - DAY_MS)
        expected_change = snap.last_price - expected_first.open
        self.assertAlmostEqual(snap.change_abs, expected_change)
        self.assertAlmostEqual(snap.change_pct, expected_change / expected_first.open * 100.0)
        # Hoch/Tief nur aus dem 24h-Fenster (frühere Kerzen hatten niedrigere Tiefs)
        self.assertAlmostEqual(snap.high, candles[-1].high)
        self.assertAlmostEqual(snap.low, expected_first.low)
        self.assertAlmostEqual(snap.volume_base, 2.0 * snap.window_candles)

    def test_short_history_is_not_labelled_24h(self):
        candles = make_candles([100.0 + i * 0.05 for i in range(300)], START, MIN)
        snap = market_snapshot(candles)
        self.assertFalse(snap.covers_24h)
        self.assertEqual(snap.window_ms, 299 * MIN)
        self.assertEqual(snap.window_candles, 300)
        self.assertAlmostEqual(snap.last_price, candles[-1].close)
        self.assertAlmostEqual(snap.change_abs, candles[-1].close - candles[0].open)
        self.assertAlmostEqual(snap.high, max(c.high for c in candles))
        self.assertAlmostEqual(snap.low, min(c.low for c in candles))

    def test_five_minute_history_covers_24h(self):
        candles = make_candles([100.0] * 300, START, 5 * MIN)
        snap = market_snapshot(candles)
        self.assertTrue(snap.covers_24h)
        # Das Fenster wird auf 24 Stunden begrenzt: 288 Fünf-Minuten-Kerzen plus die letzte
        self.assertEqual(snap.window_ms, DAY_MS)
        self.assertEqual(snap.window_candles, 289)

    def test_sparkline_downsampling_keeps_shape(self):
        candles = make_candles([float(i) for i in range(1, 201)], START, MIN)
        snap = market_snapshot(candles, spark_points=48)
        self.assertEqual(len(snap.sparkline), 48)
        self.assertEqual(snap.sparkline[0], 1.0)
        self.assertEqual(snap.sparkline[-1], 200.0)
        self.assertEqual(list(snap.sparkline), sorted(snap.sparkline))

    def test_sparkline_short_series_kept_whole(self):
        candles = make_candles([1.0, 3.0, 2.0], START, MIN)
        snap = market_snapshot(candles, spark_points=48)
        self.assertEqual(snap.sparkline, (1.0, 3.0, 2.0))

    def test_falling_market_negative_change(self):
        candles = make_candles([100.0, 98.0, 95.0], START, MIN)
        snap = market_snapshot(candles)
        self.assertLess(snap.change_abs, 0)
        self.assertLess(snap.change_pct, 0)
        self.assertAlmostEqual(snap.change_pct, -5.0)


class WindowLabelTests(unittest.TestCase):
    def test_full_day(self):
        self.assertEqual(window_label(DAY_MS, True), "24h")

    def test_partial_hours(self):
        self.assertEqual(window_label(299 * MIN, False), "5,0h")
        self.assertEqual(window_label(int(17.9 * 3_600_000), False), "17,9h")
        self.assertEqual(window_label(30 * MIN, False), "30min")


class CompactNumberTests(unittest.TestCase):
    def test_units(self):
        self.assertEqual(fmt_compact(1234.5), "1.234,50")
        self.assertEqual(fmt_compact(12_345.0), "12,3 Tsd.")
        self.assertEqual(fmt_compact(1_234_567.0), "1,23 Mio.")
        self.assertEqual(fmt_compact(2_500_000_000.0), "2,50 Mrd.")


class SentimentTests(unittest.TestCase):
    def test_too_few_candles(self):
        candles = make_candles([100.0] * 10, START, MIN)
        s = market_sentiment(candles)
        self.assertFalse(s.available)
        self.assertEqual(s.score, 0.0)
        self.assertIsNone(s.rsi_value)
        self.assertEqual(s.label, "Zu wenig Daten")

    def test_flat_market_is_neutral(self):
        candles = make_candles([100.0] * 80, START, MIN)
        s = market_sentiment(candles)
        self.assertTrue(s.available)
        self.assertAlmostEqual(s.score, 0.0)
        self.assertEqual(s.label, "Neutral")
        self.assertEqual(s.trend, "seitwärts")
        self.assertAlmostEqual(s.rsi_value, 50.0)

    def test_rising_market_is_bullish(self):
        closes = [100.0 * (1.004 ** i) for i in range(80)]
        s = market_sentiment(make_candles(closes, START, MIN))
        self.assertTrue(s.available)
        self.assertGreater(s.score, 0.55)
        self.assertEqual(s.label, "Stark bullisch")
        self.assertEqual(s.trend, "aufwärts")
        self.assertGreater(s.ema_gap_pct, 0.0)
        self.assertGreater(s.rsi_value, 70.0)

    def test_falling_market_is_bearish(self):
        closes = [100.0 * (0.996 ** i) for i in range(80)]
        s = market_sentiment(make_candles(closes, START, MIN))
        self.assertTrue(s.available)
        self.assertLess(s.score, -0.55)
        self.assertEqual(s.label, "Stark bearish")
        self.assertEqual(s.trend, "abwärts")
        self.assertLess(s.ema_gap_pct, 0.0)

    def test_score_within_bounds_on_mixed_series(self):
        closes = [100.0 + (1.5 if i % 7 < 3 else -1.2) for i in range(120)]
        s = market_sentiment(make_candles(closes, START, MIN))
        self.assertTrue(s.available)
        self.assertGreaterEqual(s.score, -1.0)
        self.assertLessEqual(s.score, 1.0)
        self.assertIn(s.label, {"Stark bullisch", "Bullisch", "Neutral", "Bearish", "Stark bearish"})
        self.assertIn(s.trend, {"aufwärts", "abwärts", "seitwärts"})

    def test_label_thresholds_consistent_with_score(self):
        for closes in (
            [100.0 + 0.05 * i for i in range(90)],
            [100.0 - 0.05 * i for i in range(90)],
            [100.0 + (0.3 if i % 5 < 2 else -0.25) for i in range(90)],
        ):
            s = market_sentiment(make_candles(closes, START, MIN))
            if s.score >= 0.55:
                self.assertEqual(s.label, "Stark bullisch")
            elif s.score >= 0.15:
                self.assertEqual(s.label, "Bullisch")
            elif s.score > -0.15:
                self.assertEqual(s.label, "Neutral")
            elif s.score > -0.55:
                self.assertEqual(s.label, "Bearish")
            else:
                self.assertEqual(s.label, "Stark bearish")


if __name__ == "__main__":
    unittest.main()
