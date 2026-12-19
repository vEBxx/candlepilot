import random
import unittest

from candlepilot.indicators import ema, macd, rsi


class EmaTests(unittest.TestCase):
    def test_constant_series(self):
        out = ema([5.0] * 10, 4)
        self.assertEqual(out[:3], [None, None, None])
        for value in out[3:]:
            self.assertAlmostEqual(value, 5.0)

    def test_hand_calculated(self):
        # SMA(3) über [1,2,3] = 2; danach k = 0.5
        out = ema([1, 2, 3, 4, 5], 3)
        self.assertIsNone(out[1])
        self.assertAlmostEqual(out[2], 2.0)
        self.assertAlmostEqual(out[3], 3.0)
        self.assertAlmostEqual(out[4], 4.0)

    def test_too_short_returns_nones(self):
        self.assertEqual(ema([1, 2], 5), [None, None])
        self.assertEqual(ema([], 3), [])
        self.assertEqual(ema([1, 2, 3], 0), [None, None, None])

    def test_period_one_equals_values(self):
        values = [3.0, 1.0, 4.0, 1.5]
        for got, want in zip(ema(values, 1), values):
            self.assertAlmostEqual(got, want)


class RsiTests(unittest.TestCase):
    def test_constant_series_is_neutral(self):
        out = rsi([10.0] * 10, 3)
        self.assertEqual(out[:3], [None, None, None])
        for value in out[3:]:
            self.assertAlmostEqual(value, 50.0)

    def test_rising_series_is_100(self):
        out = rsi([1, 2, 3, 4, 5, 6], 3)
        self.assertAlmostEqual(out[3], 100.0)
        self.assertAlmostEqual(out[5], 100.0)

    def test_falling_series_is_0(self):
        out = rsi([6, 5, 4, 3, 2, 1], 3)
        self.assertAlmostEqual(out[3], 0.0)
        self.assertAlmostEqual(out[5], 0.0)

    def test_hand_calculated_wilder(self):
        # Periode 2: [1,2,1] -> +1/-1 -> 50; danach +1:
        # avg_gain = (0.5*1 + 1)/2 = 0.75, avg_loss = (0.5*1 + 0)/2 = 0.25 -> RS 3 -> 75
        out = rsi([1, 2, 1, 2], 2)
        self.assertIsNone(out[1])
        self.assertAlmostEqual(out[2], 50.0)
        self.assertAlmostEqual(out[3], 75.0)

    def test_bounds_and_warmup(self):
        rnd = random.Random(42)
        values = [100.0]
        for _ in range(200):
            values.append(values[-1] + rnd.uniform(-2, 2))
        out = rsi(values, 14)
        self.assertTrue(all(v is None for v in out[:14]))
        self.assertTrue(all(v is not None for v in out[14:]))
        self.assertTrue(all(0.0 <= v <= 100.0 for v in out[14:]))

    def test_too_short(self):
        self.assertEqual(rsi([1, 2, 3], 14), [None, None, None])


class MacdTests(unittest.TestCase):
    def test_too_short_all_none(self):
        line, signal, hist = macd([1.0] * 5, fast=3, slow=6, signal=4)
        self.assertEqual(len(line), 5)
        self.assertTrue(all(v is None for v in line))
        self.assertTrue(all(v is None for v in signal))
        self.assertTrue(all(v is None for v in hist))

    def test_constant_series_is_zero(self):
        line, signal, hist = macd([5.0] * 80, 12, 26, 9)
        self.assertTrue(all(v is None for v in line[:25]))
        self.assertAlmostEqual(line[25], 0.0)
        self.assertIsNone(signal[32])      # 25 + 9 - 1 - 1
        self.assertAlmostEqual(signal[33], 0.0)
        self.assertAlmostEqual(hist[-1], 0.0)
        self.assertTrue(all(abs(v) < 1e-12 for v in line[25:]))

    def test_rising_series_positive(self):
        closes = [100.0 + i for i in range(90)]
        line, signal, hist = macd(closes, 12, 26, 9)
        self.assertGreater(line[-1], 0.0)
        self.assertGreater(signal[-1], 0.0)
        self.assertIsNotNone(hist[-1])
        for m, s, h in zip(line, signal, hist):
            if m is None or s is None:
                self.assertIsNone(h)
            else:
                self.assertAlmostEqual(h, m - s)

    def test_signal_starts_after_macd(self):
        closes = [100.0 + (i % 5) for i in range(60)]
        line, signal, hist = macd(closes, 6, 12, 4)
        self.assertIsNone(line[10])
        self.assertIsNotNone(line[11])
        self.assertIsNone(signal[13])
        self.assertIsNotNone(signal[14])
        self.assertIsNone(hist[13])
        self.assertIsNotNone(hist[14])
        self.assertEqual(len(line), 60)

    def test_hand_calculated_small(self):
        # fast=2, slow=3, signal=2 über [1,2,3,4]
        # EMA2: [-,1.5,2.5,3.5]; EMA3: [-,-,2,3] -> MACD: [-,-,0.5,0.5]
        # Signal = EMA2 über [0.5, 0.5] -> 0.5; Histogramm 0
        line, signal, hist = macd([1, 2, 3, 4], 2, 3, 2)
        self.assertEqual(line[:2], [None, None])
        self.assertAlmostEqual(line[2], 0.5)
        self.assertAlmostEqual(line[3], 0.5)
        self.assertIsNone(signal[2])
        self.assertAlmostEqual(signal[3], 0.5)
        self.assertAlmostEqual(hist[3], 0.0)


if __name__ == "__main__":
    unittest.main()
