import unittest

from candlepilot.account import InsufficientFunds, PaperAccount


class PaperAccountTests(unittest.TestCase):
    def setUp(self):
        self.acc = PaperAccount(cash=100.0, fee_rate_pct=0.10, spread_pct=0.05)

    def test_bid_ask_include_spread(self):
        self.assertAlmostEqual(self.acc.ask(100.0), 100.025)
        self.assertAlmostEqual(self.acc.bid(100.0), 99.975)

    def test_open_long_charges_stake_and_fee(self):
        trade = self.acc.open_long(1, "BTC/USDT", "1m", 1.0, 100.0, 1000, 0.6, 1.0)
        self.assertAlmostEqual(trade.entry_price, 100.025)
        self.assertAlmostEqual(trade.quantity, 1.0 / 100.025)
        self.assertAlmostEqual(trade.entry_fee, 0.001)
        self.assertAlmostEqual(self.acc.cash, 98.999)
        self.assertAlmostEqual(trade.stop_price, 100.025 * 0.994)
        self.assertAlmostEqual(trade.take_price, 100.025 * 1.01)
        self.assertTrue(trade.is_open)

    def test_round_trip_at_same_price_loses_spread_and_fees(self):
        trade = self.acc.open_long(1, "BTC/USDT", "1m", 1.0, 100.0, 1000, 0.6, 1.0)
        pnl = self.acc.close_long(trade, 100.0, 2000, "signal")
        gross = trade.quantity * 99.975
        exit_fee = gross * 0.001
        expected = gross - exit_fee - (1.0 + 0.001)
        self.assertAlmostEqual(pnl, expected)
        self.assertAlmostEqual(trade.exit_fee, exit_fee)
        self.assertAlmostEqual(trade.pnl, expected)
        self.assertLess(pnl, 0)
        self.assertAlmostEqual(self.acc.cash, 100.0 + expected)
        self.assertAlmostEqual(trade.total_fees, 0.001 + exit_fee)
        self.assertEqual(trade.exit_reason, "signal")
        self.assertFalse(trade.is_open)

    def test_profitable_trade_and_equity(self):
        trade = self.acc.open_long(1, "BTC/USDT", "1m", 1.0, 100.0, 1000, 0.6, 1.0)
        # Kontostand bei Kurs 100: Einsatz abzüglich Spread/Gebühren
        self.assertAlmostEqual(self.acc.equity(trade, 100.0), self.acc.cash + trade.quantity * 99.975)
        self.assertAlmostEqual(self.acc.equity(trade, 100.0), 100.0 - 0.0015, places=4)
        pnl = self.acc.close_long(trade, 102.0, 2000, "take_profit")
        self.assertGreater(pnl, 0)
        self.assertAlmostEqual(pnl, 102.0 * (1 - 0.00025) * (1 - 0.001) / 100.025 - 1.001)
        self.assertAlmostEqual(self.acc.cash, 100.0 + pnl)
        self.assertAlmostEqual(self.acc.equity(None, 102.0), 100.0 + pnl)

    def test_unrealized_pnl(self):
        trade = self.acc.open_long(1, "BTC/USDT", "1m", 1.0, 100.0, 1000, 0.6, 1.0)
        self.assertAlmostEqual(self.acc.unrealized_pnl(None, 100.0), 0.0)
        expected = trade.quantity * 101.0 * (1 - 0.00025) - trade.cost
        self.assertAlmostEqual(self.acc.unrealized_pnl(trade, 101.0), expected)
        self.assertGreater(self.acc.unrealized_pnl(trade, 101.0), 0)

    def test_insufficient_funds(self):
        poor = PaperAccount(cash=1.0005, fee_rate_pct=0.10, spread_pct=0.0)
        with self.assertRaises(InsufficientFunds):
            poor.open_long(1, "BTC/USDT", "1m", 1.0, 100.0, 1000, 0.6, 1.0)
        self.assertAlmostEqual(poor.cash, 1.0005)

    def test_cannot_close_twice(self):
        trade = self.acc.open_long(1, "BTC/USDT", "1m", 1.0, 100.0, 1000, 0.6, 1.0)
        self.acc.close_long(trade, 101.0, 2000, "signal")
        with self.assertRaises(ValueError):
            self.acc.close_long(trade, 101.0, 3000, "signal")

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            self.acc.open_long(1, "BTC/USDT", "1m", 1.0, 0.0, 1000, 0.6, 1.0)
        with self.assertRaises(ValueError):
            self.acc.open_long(1, "BTC/USDT", "1m", -1.0, 100.0, 1000, 0.6, 1.0)


if __name__ == "__main__":
    unittest.main()
