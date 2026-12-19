import unittest

from candlepilot.stats import daily_stats, overall_stats
from tests.helpers import make_trade, ms


class StatsTests(unittest.TestCase):
    def test_empty(self):
        o = overall_stats([])
        self.assertEqual((o.count, o.wins, o.losses, o.net, o.fees), (0, 0, 0, 0.0, 0.0))
        self.assertEqual(daily_stats([]), [])

    def test_overall_and_daily(self):
        day1 = ms(2026, 6, 14, 10, 0)
        day2 = ms(2026, 6, 15, 10, 0)
        trades = [
            make_trade(1, day1, day1 + 60_000, 2.0),
            make_trade(2, day1, day1 + 120_000, -1.0),
            make_trade(3, day1, day1 + 180_000, 0.0),
            make_trade(4, day2, day2 + 60_000, 0.5),
            make_trade(5, day2, None, None),           # offen: zählt nicht mit
        ]
        o = overall_stats(trades)
        self.assertEqual(o.count, 4)
        self.assertEqual((o.wins, o.losses, o.breakeven), (2, 1, 1))
        self.assertAlmostEqual(o.win_rate, 50.0)
        self.assertAlmostEqual(o.gross_profit, 2.5)
        self.assertAlmostEqual(o.gross_loss, -1.0)
        self.assertAlmostEqual(o.net, 1.5)
        self.assertAlmostEqual(o.fees, 0.008)

        days = daily_stats(trades)
        self.assertEqual([d.date_iso for d in days], ["2026-06-15", "2026-06-14"])
        self.assertEqual((days[0].count, days[0].wins, days[0].losses), (1, 1, 0))
        self.assertAlmostEqual(days[0].net, 0.5)
        self.assertAlmostEqual(days[0].fees, 0.002)
        self.assertEqual((days[1].count, days[1].wins, days[1].losses), (3, 1, 1))
        self.assertAlmostEqual(days[1].net, 1.0)
        self.assertAlmostEqual(days[1].fees, 0.006)
        # Summe der Tage = Gesamt
        self.assertAlmostEqual(sum(d.net for d in days), o.net)
        self.assertAlmostEqual(sum(d.count for d in days), o.count)

    def test_day_of_exit_counts(self):
        late = ms(2026, 6, 15, 23, 59, 0)
        trade = make_trade(1, late, ms(2026, 6, 16, 0, 0, 30), -0.2)
        days = daily_stats([trade])
        self.assertEqual([d.date_iso for d in days], ["2026-06-16"])


if __name__ == "__main__":
    unittest.main()
