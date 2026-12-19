"""Papierkonto: virtuelle Einzahlung, Gebühren und Spread in jeder Rechnung."""

from __future__ import annotations

from .models import Trade

EPS = 1e-9


class InsufficientFunds(Exception):
    """Nicht genug virtuelles Guthaben für den Trade."""


class PaperAccount:
    def __init__(self, cash: float, fee_rate_pct: float, spread_pct: float) -> None:
        self.cash = float(cash)
        self.fee_rate_pct = float(fee_rate_pct)
        self.spread_pct = float(spread_pct)

    @property
    def fee_rate(self) -> float:
        return self.fee_rate_pct / 100.0

    # --- Kurse mit Spread -------------------------------------------------
    def ask(self, mid_price: float) -> float:
        """Kaufkurs: Mittelkurs plus halber Spread."""
        return mid_price * (1.0 + self.spread_pct / 200.0)

    def bid(self, mid_price: float) -> float:
        """Verkaufskurs: Mittelkurs minus halber Spread."""
        return mid_price * (1.0 - self.spread_pct / 200.0)

    # --- Trades -----------------------------------------------------------
    def open_long(
        self,
        trade_id: int,
        symbol: str,
        timeframe: str,
        stake_eur: float,
        mid_price: float,
        time_ms: int,
        stop_loss_pct: float,
        take_profit_pct: float,
    ) -> Trade:
        """Eröffnet einen Long-Trade. ``stake_eur`` ist der Einsatz (ohne Gebühr)."""
        if mid_price <= 0:
            raise ValueError("Kurs muss positiv sein")
        if stake_eur <= 0:
            raise ValueError("Einsatz muss positiv sein")
        entry_price = self.ask(mid_price)
        quantity = stake_eur / entry_price
        entry_fee = stake_eur * self.fee_rate
        total_cost = stake_eur + entry_fee
        if self.cash + EPS < total_cost:
            raise InsufficientFunds("Guthaben reicht nicht für Einsatz und Gebühr")
        self.cash -= total_cost
        return Trade(
            id=trade_id,
            symbol=symbol,
            timeframe=timeframe,
            stake_eur=stake_eur,
            quantity=quantity,
            entry_time=time_ms,
            entry_price=entry_price,
            entry_fee=entry_fee,
            stop_price=entry_price * (1.0 - stop_loss_pct / 100.0),
            take_price=entry_price * (1.0 + take_profit_pct / 100.0),
        )

    def close_long(self, trade: Trade, mid_price: float, time_ms: int, reason: str) -> float:
        """Schließt den Trade zum Bid-Kurs, zieht die Gebühr ab und liefert den Netto-Gewinn."""
        if not trade.is_open:
            raise ValueError("Trade ist bereits geschlossen")
        exit_price = self.bid(mid_price)
        gross = trade.quantity * exit_price
        exit_fee = gross * self.fee_rate
        proceeds = gross - exit_fee
        self.cash += proceeds
        pnl = proceeds - trade.cost
        trade.exit_time = time_ms
        trade.exit_price = exit_price
        trade.exit_fee = exit_fee
        trade.pnl = pnl
        trade.exit_reason = reason
        return pnl

    def equity(self, trade: Trade | None, mid_price: float | None) -> float:
        """Kontostand: Bargeld plus offene Position zum Bid-Kurs."""
        if trade is None or trade.is_open is False or mid_price is None:
            return self.cash
        return self.cash + trade.quantity * self.bid(mid_price)

    def unrealized_pnl(self, trade: Trade | None, mid_price: float | None) -> float:
        """Buchgewinn/-verlust der offenen Position zum Bid-Kurs, vor einer Ausstiegsgebühr."""
        if trade is None or mid_price is None:
            return 0.0
        return trade.quantity * self.bid(mid_price) - trade.cost
