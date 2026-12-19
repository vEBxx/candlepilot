"""Datenmodelle: Kerze, Signal, Trade."""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Candle:
    """Eine OHLCV-Kerze. ``time`` ist die Eröffnungszeit in Millisekunden (UTC)."""

    time: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


@dataclass
class Signal:
    """Strategiesignal. ``action`` ist "buy" (Long eröffnen) oder "sell" (Long schließen)."""

    action: str
    time: int
    price: float
    reason: str
    symbol: str = ""
    timeframe: str = ""
    executed: bool = False
    note: str = ""
    # Optional: Stop-Loss / Take-Profit in Prozent ab Einstieg für diesen Trade überschreiben.
    # take_pct = 0.0 bedeutet: kein festes Ziel (Ausstieg über Strategie/Trailing).
    stop_pct: float | None = None
    take_pct: float | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Signal":
        names = cls.__dataclass_fields__.keys()
        return cls(**{k: v for k, v in data.items() if k in names})


@dataclass
class Trade:
    """Ein simulierter Long-Trade im Papierkonto."""

    id: int
    symbol: str
    timeframe: str
    stake_eur: float
    quantity: float
    entry_time: int
    entry_price: float
    entry_fee: float
    stop_price: float
    take_price: float
    exit_time: int | None = None
    exit_price: float | None = None
    exit_fee: float | None = None
    pnl: float | None = None
    exit_reason: str | None = None

    @property
    def is_open(self) -> bool:
        return self.exit_time is None

    @property
    def cost(self) -> float:
        """Einsatz plus Einstiegsgebühr (was das Konto beim Kauf belastet hat)."""
        return self.quantity * self.entry_price + self.entry_fee

    @property
    def total_fees(self) -> float:
        return self.entry_fee + (self.exit_fee or 0.0)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Trade":
        names = cls.__dataclass_fields__.keys()
        return cls(**{k: v for k, v in data.items() if k in names})
