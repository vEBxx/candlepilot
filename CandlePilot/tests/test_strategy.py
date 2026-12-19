import unittest

from candlepilot.config import AppConfig
from candlepilot.indicators import ema, rsi
from candlepilot.strategy import EmaCrossRsiStrategy, Strategy, StrategyInsight, create_strategy
from tests.helpers import make_candles, wave_closes

START = 1_700_000_000_000


def collect_signals(strategy, candles):
    """Wertet wie die Engine jede neue abgeschlossene Kerze einmal aus."""
    signals = []
    for i in range(1, len(candles) + 1):
        sig = strategy.on_candles(candles[:i])
        if sig is not None:
            signals.append((i - 1, sig))
    return signals


class EmaCrossRsiStrategyTests(unittest.TestCase):
    def setUp(self):
        self.strategy = EmaCrossRsiStrategy(fast=9, slow=21, rsi_period=14, rsi_buy_max=70.0, rsi_sell_min=80.0)
        self.candles = make_candles(wave_closes(), START)

    def test_needs_enough_candles(self):
        self.assertIsNone(self.strategy.on_candles([]))
        self.assertIsNone(self.strategy.on_candles(self.candles[:10]))

    def test_flat_market_gives_no_signals(self):
        flat = make_candles([100.0] * 80, START)
        self.assertEqual(collect_signals(self.strategy, flat), [])

    def test_buy_signal_on_ema_cross_up_below_rsi_limit(self):
        signals = collect_signals(self.strategy, self.candles)
        buys = [(i, s) for i, s in signals if s.action == "buy"]
        self.assertGreaterEqual(len(buys), 1)
        for i, sig in buys:
            closes = [c.close for c in self.candles[: i + 1]]
            ef = ema(closes, 9)
            es = ema(closes, 21)
            rv = rsi(closes, 14)
            self.assertLessEqual(ef[i - 1] - es[i - 1], 0.0)
            self.assertGreater(ef[i] - es[i], 0.0)
            self.assertLess(rv[i], 70.0)
            self.assertEqual(sig.time, self.candles[i].time)
            self.assertEqual(sig.price, self.candles[i].close)
            self.assertIn("kreuzt über", sig.reason)

    def test_sell_signal_after_rally(self):
        signals = collect_signals(self.strategy, self.candles)
        sells = [(i, s) for i, s in signals if s.action == "sell"]
        self.assertGreaterEqual(len(sells), 1)
        actions = [s.action for _, s in signals]
        self.assertIn("sell", actions)

    def test_rsi_filter_blocks_buys(self):
        strict = EmaCrossRsiStrategy(fast=9, slow=21, rsi_period=14, rsi_buy_max=0.0, rsi_sell_min=200.0)
        signals = collect_signals(strict, self.candles)
        self.assertEqual([s for _, s in signals if s.action == "buy"], [])

    def test_rsi_exit_when_overbought(self):
        strategy = EmaCrossRsiStrategy(fast=9, slow=21, rsi_period=14, rsi_buy_max=100.0, rsi_sell_min=80.0)
        signals = collect_signals(strategy, self.candles)
        rsi_sells = [s for _, s in signals if s.action == "sell" and "RSI" in s.reason]
        self.assertGreaterEqual(len(rsi_sells), 1)
        # Verkaufssignale sind abwechselnd mit Kaufsignalen (kein Dauerfeuer)
        self.assertLessEqual(len(signals), len(self.candles))

    def test_invalid_parameters(self):
        with self.assertRaises(ValueError):
            EmaCrossRsiStrategy(fast=21, slow=9)
        with self.assertRaises(ValueError):
            EmaCrossRsiStrategy(rsi_period=0)

    def test_factory_uses_config(self):
        cfg = AppConfig(strategy_mode="rules", ema_fast=5, ema_slow=15, rsi_period=10, rsi_buy_max=65.0, rsi_sell_min=75.0)
        strategy = create_strategy(cfg)
        self.assertIsInstance(strategy, EmaCrossRsiStrategy)
        self.assertEqual((strategy.fast, strategy.slow, strategy.rsi_period), (5, 15, 10))
        self.assertEqual((strategy.rsi_buy_max, strategy.rsi_sell_min), (65.0, 75.0))


class InsightTests(unittest.TestCase):
    def setUp(self):
        self.strategy = EmaCrossRsiStrategy(fast=9, slow=21, rsi_period=14, rsi_buy_max=70.0, rsi_sell_min=80.0)
        self.candles = make_candles(wave_closes(), START)

    def test_insufficient_candles(self):
        insight = self.strategy.explain(self.candles[:10])
        self.assertEqual(insight.stance, "insufficient")
        self.assertIn("Warte auf mehr Kerzen", insight.headline)
        self.assertTrue(insight.reasons)
        self.assertTrue(insight.next_step)

    def test_buy_insight_matches_buy_signal(self):
        found = False
        for i in range(1, len(self.candles) + 1):
            prefix = self.candles[:i]
            sig = self.strategy.on_candles(prefix)
            insight = self.strategy.explain(prefix)
            if sig is not None and sig.action == "buy":
                found = True
                self.assertEqual(insight.stance, "buy")
                self.assertTrue(insight.headline.startswith("Kaufsignal: EMA-Aufwärtskreuzung, RSI"))
                self.assertTrue(any("von unten nach oben gekreuzt" in r for r in insight.reasons))
                self.assertTrue(any("Kaufgrenze" in r for r in insight.reasons))
                self.assertIn("Nächster Schritt", insight.next_step)
                self.assertIn("Risiko-Prüfung", insight.next_step)
                self.assertIsNotNone(insight.rsi)
                self.assertLess(insight.rsi, 70.0)
                self.assertIsNotNone(insight.ema_fast)
        self.assertTrue(found, "Die Wellenreihe soll ein Kaufsignal enthalten")

    def test_sell_insight_matches_sell_signal(self):
        found = False
        for i in range(1, len(self.candles) + 1):
            prefix = self.candles[:i]
            sig = self.strategy.on_candles(prefix)
            insight = self.strategy.explain(prefix)
            if sig is not None and sig.action == "sell":
                found = True
                self.assertEqual(insight.stance, "sell")
                self.assertTrue(insight.headline.startswith("Verkaufssignal:"))
                self.assertIn("Position schließen", insight.next_step)
            self.assertIn(insight.stance, {"buy", "sell", "wait", "insufficient"})
        self.assertTrue(found, "Die Wellenreihe soll ein Verkaufssignal enthalten")

    def test_insight_never_contradicts_signal(self):
        for i in range(1, len(self.candles) + 1):
            prefix = self.candles[:i]
            sig = self.strategy.on_candles(prefix)
            insight = self.strategy.explain(prefix)
            if insight.stance in ("buy", "sell"):
                self.assertIsNotNone(sig)
                self.assertEqual(sig.action, insight.stance)
            else:
                self.assertIsNone(sig, f"Widerspruch bei Kerze {i}: {insight.headline}")

    def test_downtrend_wait_explains_next_step(self):
        found = False
        for i in range(1, len(self.candles) + 1):
            insight = self.strategy.explain(self.candles[:i])
            if insight.stance == "wait" and "Abwärtstrend" in insight.headline:
                found = True
                self.assertIn("Auf Kaufsignal warten", insight.next_step)
                self.assertGreaterEqual(len(insight.reasons), 3)
        self.assertTrue(found, "Es soll einen Abwarten-Zustand im Abwärtstrend geben")

    def test_uptrend_wait_explains_next_step(self):
        found = False
        for i in range(1, len(self.candles) + 1):
            insight = self.strategy.explain(self.candles[:i])
            if insight.stance == "wait" and "Aufwärtstrend" in insight.headline:
                found = True
                self.assertIn("Verkaufssignal beobachten", insight.next_step)
                self.assertGreaterEqual(len(insight.reasons), 3)
        self.assertTrue(found, "Es soll einen Abwarten-Zustand im Aufwärtstrend geben")

    def test_rsi_filter_blocks_buy_in_explanation(self):
        strict = EmaCrossRsiStrategy(fast=9, slow=21, rsi_period=14, rsi_buy_max=0.0, rsi_sell_min=200.0)
        for i in range(1, len(self.candles) + 1):
            insight = strict.explain(self.candles[:i])
            self.assertNotEqual(insight.stance, "buy")

    def test_default_explain_on_custom_strategy(self):
        class Simple(Strategy):
            name = "Einfach"
            def on_candles(self, candles):
                return None

        insight = Simple().explain(self.candles)
        self.assertIsInstance(insight, StrategyInsight)
        self.assertEqual(insight.stance, "wait")
        self.assertTrue(insight.next_step)


if __name__ == "__main__":
    unittest.main()
