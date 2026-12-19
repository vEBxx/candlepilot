import unittest

from candlepilot.config import AppConfig
from candlepilot.risk import RiskManager
from tests.helpers import make_trade, ms

NOW = ms(2026, 6, 15, 12, 0, 0)
MIN = 60_000


class RiskManagerTests(unittest.TestCase):
    def setUp(self):
        self.cfg = AppConfig()
        self.risk = RiskManager(self.cfg)

    def can_open(self, trades, now=NOW, has_position=False, cash=100.0, halted=False):
        return self.risk.can_open(
            now_ms=now,
            trades=trades,
            has_position=has_position,
            required_cash=self.risk.required_cash(),
            cash=cash,
            halted=halted,
        )

    def test_allows_entry_when_all_rules_pass(self):
        decision = self.can_open([])
        self.assertTrue(decision.allowed)
        self.assertAlmostEqual(self.risk.required_cash(), 1.001)

    def test_halted_blocks_everything(self):
        decision = self.can_open([], halted=True)
        self.assertFalse(decision.allowed)
        self.assertIn("Not-Aus", decision.reason)

    def test_no_rebuy_while_position_open(self):
        decision = self.can_open([], has_position=True)
        self.assertFalse(decision.allowed)
        self.assertIn("Nachkaufen", decision.reason)

    def test_insufficient_cash(self):
        decision = self.can_open([], cash=0.5)
        self.assertFalse(decision.allowed)
        self.assertIn("Guthaben", decision.reason)

    def test_daily_loss_limit_pauses_for_the_day(self):
        losing = [make_trade(1, NOW - 10 * MIN, NOW - 5 * MIN, -3.0)]
        decision = self.can_open(losing)
        self.assertFalse(decision.allowed)
        self.assertIn("Tagesverlust", decision.reason)
        self.assertTrue(self.risk.daily_loss_reached(losing, NOW))
        # nächster Tag: Pause vorbei
        next_day = ms(2026, 6, 16, 0, 5, 0)
        self.assertFalse(self.risk.daily_loss_reached(losing, next_day))
        self.assertTrue(self.can_open(losing, now=next_day).allowed)

    def test_losses_from_yesterday_do_not_count(self):
        yesterday = [make_trade(1, ms(2026, 6, 14, 10, 0), ms(2026, 6, 14, 10, 5), -10.0)]
        self.assertFalse(self.risk.daily_loss_reached(yesterday, NOW))
        self.assertTrue(self.can_open(yesterday).allowed)

    def test_wins_offset_losses_today(self):
        trades = [
            make_trade(1, NOW - 20 * MIN, NOW - 15 * MIN, -2.5),
            make_trade(2, NOW - 10 * MIN, NOW - 5 * MIN, 1.0),
        ]
        self.assertAlmostEqual(self.risk.realized_pnl_today(trades, NOW), -1.5)
        self.assertFalse(self.risk.daily_loss_reached(trades, NOW))
        self.assertTrue(self.can_open(trades).allowed)

    def test_open_trade_does_not_count_as_loss(self):
        open_trade = make_trade(1, NOW - 5 * MIN, None, None)
        self.assertAlmostEqual(self.risk.realized_pnl_today([open_trade], NOW), 0.0)
        self.assertTrue(self.can_open([open_trade]).allowed)

    def test_max_trades_per_hour(self):
        trades = [make_trade(i, NOW - (i * 5 + 1) * MIN, NOW - i * 5 * MIN, 0.01) for i in range(1, 6)]
        self.assertEqual(self.risk.trades_last_hour(trades, NOW), 5)
        decision = self.can_open(trades)
        self.assertFalse(decision.allowed)
        self.assertIn("Stunden-Limit", decision.reason)
        # eine Stunde später sind die alten Trades aus dem Fenster
        later = NOW + 60 * MIN
        self.assertTrue(self.can_open(trades, now=later).allowed)

    def test_max_trades_per_day(self):
        self.cfg.max_trades_per_hour = 50
        self.cfg.max_daily_loss_eur = 1000.0
        trades = [make_trade(i, NOW - 600 * MIN + i * MIN, NOW - 600 * MIN + i * MIN + 1000, 0.01) for i in range(20)]
        self.assertEqual(self.risk.trades_today(trades, NOW), 20)
        decision = self.can_open(trades)
        self.assertFalse(decision.allowed)
        self.assertIn("Tages-Limit", decision.reason)
        self.assertTrue(self.can_open(trades, now=ms(2026, 6, 16, 0, 1)).allowed)

    def test_day_boundary_uses_local_calendar_day(self):
        trade_late = make_trade(1, ms(2026, 6, 15, 23, 59, 30), ms(2026, 6, 15, 23, 59, 55), -1.0)
        trade_early = make_trade(2, ms(2026, 6, 16, 0, 0, 5), ms(2026, 6, 16, 0, 0, 10), -1.0)
        self.assertEqual(self.risk.trades_today([trade_late], ms(2026, 6, 15, 23, 59, 59)), 1)
        self.assertEqual(self.risk.trades_today([trade_late, trade_early], ms(2026, 6, 16, 0, 0, 30)), 1)

    def test_config_changes_apply_immediately(self):
        self.cfg.max_daily_loss_eur = 0.5
        trades = [make_trade(1, NOW - 10 * MIN, NOW - 5 * MIN, -0.6)]
        self.assertFalse(self.can_open(trades).allowed)


if __name__ == "__main__":
    unittest.main()
