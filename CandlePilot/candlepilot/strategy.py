"""Handelsstrategien. Die Strategie ist austauschbar: später kann hier eine
KI-Strategie (LM Studio) dieselbe Schnittstelle ``on_candles`` / ``explain``
bedienen."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from .config import AppConfig
from .indicators import ema, rsi
from .models import Candle, Signal, Trade
from .util import fmt_number, fmt_price, price_decimals


@dataclass(frozen=True)
class StrategyInsight:
    """Einfache, erklärbare Einschätzung der Strategie zur letzten abgeschlossenen Kerze.

    ``stance`` ist "buy", "sell", "wait", "insufficient" oder "error". Die Texte sind
    für die Anzeige im KI-Bereich der Oberfläche gedacht. ``action`` (z. B. "KAUF",
    "HOLD"), ``confidence`` (0..1) und ``status`` (z. B. "Abgelehnt: …") sind nur bei
    der KI-Strategie gesetzt.
    """

    stance: str
    headline: str
    reasons: tuple[str, ...]
    next_step: str
    ema_fast: float | None = None
    ema_slow: float | None = None
    rsi: float | None = None
    action: str = ""
    confidence: float | None = None
    status: str = ""


@dataclass(frozen=True)
class StrategyContext:
    """Lage, die die Engine der Strategie vor der Auswertung mitteilt (nur lesend)."""

    symbol: str = ""
    timeframe: str = ""
    position: Trade | None = None
    halted: bool = False
    pause_reason: str = ""
    trades_today: int = 0
    trades_last_hour: int = 0
    daily_pnl: float = 0.0
    last_price: float | None = None
    loss_streak: int = 0      # Anzahl der letzten abgeschlossenen Trades in Folge mit Verlust
    recent_results: tuple[str, ...] = ()   # die letzten 5 Trade-Ergebnisse als kurze Texte
    rule_signal: str = ""     # geplantes Signal der Regelstrategie (für den KI-Kontext)
    model: str = ""           # aktives KI-Modell (falls bekannt)


class Strategy(ABC):
    """Basis für alle Strategien.

    ``on_candles`` bekommt eine Liste abgeschlossener Kerzen (aufsteigend nach
    Zeit) und liefert ein Signal ("buy" / "sell") oder ``None``.
    ``explain`` beschreibt dieselbe Entscheidung in Worten (ohne Seiteneffekte).
    """

    name: str = "Strategie"
    description: str = ""

    @abstractmethod
    def on_candles(self, candles: list[Candle]) -> Signal | None:
        raise NotImplementedError

    def explain(self, candles: list[Candle]) -> StrategyInsight:
        return StrategyInsight(
            stance="wait",
            headline=f"{self.name}: keine Begründung verfügbar",
            reasons=(),
            next_step="Auf die nächste abgeschlossene Kerze warten.",
        )

    # Optional von der Fabrik gesetzt: diese Regelstrategie lässt geplante Käufe von der KI prüfen (Veto).
    ai_veto: bool = False

    # --- Haken für asynchrone Strategien (KI im Hintergrund-Thread); Standard: nichts zu tun ---
    def set_context(self, context: StrategyContext) -> None:
        pass

    def take_pending(self) -> list[Signal]:
        """Fertige Signale, die im Hintergrund entstanden sind."""
        return []

    def note_signal_result(self, signal: Signal) -> None:
        """Die Engine meldet zurück, was mit einem Signal passiert ist."""

    def take_updated(self) -> bool:
        """True, wenn sich die Anzeige (``explain``) seit dem letzten Abholen geändert hat."""
        return False

    def wait_idle(self, timeout: float | None = None) -> bool:
        """Wartet auf laufende Hintergrundarbeit (für Tests)."""
        return True

    def take_decisions(self) -> list[dict]:
        """Protokollierte Entscheidungen für das Audit-Log (nur asynchrone Strategien wie die KI)."""
        return []

    def take_block_notes(self) -> list[str]:
        """Gründe, warum die Strategie gerade nicht handelt („Kein Trade: …“) – für Audit und Oberfläche."""
        return []


class EmaCrossRsiStrategy(Strategy):
    """Einfache Regelstrategie als Start:

    - Kauf: EMA schnell kreuzt über EMA langsam und RSI liegt unter ``rsi_buy_max``.
    - Verkauf: EMA schnell kreuzt unter EMA langsam, oder RSI steigt über ``rsi_sell_min``.
    """

    name = "EMA-Kreuzung mit RSI-Filter"

    def __init__(
        self,
        fast: int = 9,
        slow: int = 21,
        rsi_period: int = 14,
        rsi_buy_max: float = 70.0,
        rsi_sell_min: float = 80.0,
    ) -> None:
        if fast <= 0 or slow <= 0 or fast >= slow:
            raise ValueError("EMA-Parameter ungültig: fast muss kleiner als slow sein")
        if rsi_period <= 0:
            raise ValueError("RSI-Periode muss positiv sein")
        self.fast = fast
        self.slow = slow
        self.rsi_period = rsi_period
        self.rsi_buy_max = rsi_buy_max
        self.rsi_sell_min = rsi_sell_min
        self.description = (
            f"Kauf: EMA {fast} kreuzt über EMA {slow} und RSI({rsi_period}) < {rsi_buy_max:g}. "
            f"Verkauf: Gegenkreuzung oder RSI({rsi_period}) ≥ {rsi_sell_min:g}."
        )

    @property
    def _needed(self) -> int:
        return max(self.slow + 1, self.rsi_period + 2)

    def on_candles(self, candles: list[Candle]) -> Signal | None:
        if len(candles) < self._needed:
            return None
        closes = [c.close for c in candles]
        ema_fast = ema(closes, self.fast)
        ema_slow = ema(closes, self.slow)
        rsi_vals = rsi(closes, self.rsi_period)
        i = len(closes) - 1
        values = (ema_fast[i], ema_slow[i], ema_fast[i - 1], ema_slow[i - 1], rsi_vals[i], rsi_vals[i - 1])
        if any(v is None for v in values):
            return None
        prev_diff = ema_fast[i - 1] - ema_slow[i - 1]
        diff = ema_fast[i] - ema_slow[i]
        rsi_now = rsi_vals[i]
        rsi_prev = rsi_vals[i - 1]
        last = candles[-1]

        # Einstieg: Aufwärtskreuzung mit RSI-Filter
        if prev_diff <= 0.0 < diff:
            if rsi_now < self.rsi_buy_max:
                return Signal(
                    action="buy",
                    time=last.time,
                    price=last.close,
                    reason=f"EMA {self.fast} kreuzt über EMA {self.slow}, RSI {rsi_now:.1f}",
                )
            return None

        # Ausstieg 1: Abwärtskreuzung
        if prev_diff >= 0.0 > diff:
            return Signal(
                action="sell",
                time=last.time,
                price=last.close,
                reason=f"EMA {self.fast} kreuzt unter EMA {self.slow}",
            )

        # Ausstieg 2: RSI steigt über die Überkauft-Grenze
        if rsi_prev < self.rsi_sell_min <= rsi_now:
            return Signal(
                action="sell",
                time=last.time,
                price=last.close,
                reason=f"RSI {rsi_now:.1f} über {self.rsi_sell_min:g}",
            )
        return None

    def explain(self, candles: list[Candle]) -> StrategyInsight:
        """Begründet die aktuelle Entscheidung mit denselben Bedingungen wie ``on_candles``."""
        needed = self._needed
        if len(candles) < needed:
            return StrategyInsight(
                stance="insufficient",
                headline=f"Warte auf mehr Kerzen ({len(candles)}/{needed})",
                reasons=(
                    f"Noch {needed - len(candles)} abgeschlossene Kerzen, damit EMA {self.slow} "
                    f"und RSI {self.rsi_period} berechenbar sind.",
                ),
                next_step="Weiter beobachten – die Strategie startet automatisch, sobald genug Kerzen da sind.",
            )
        closes = [c.close for c in candles]
        ema_fast = ema(closes, self.fast)
        ema_slow = ema(closes, self.slow)
        rsi_vals = rsi(closes, self.rsi_period)
        i = len(closes) - 1
        ef, es, rv = ema_fast[i], ema_slow[i], rsi_vals[i]
        ef_prev, es_prev, rv_prev = ema_fast[i - 1], ema_slow[i - 1], rsi_vals[i - 1]
        if ef is None or es is None or rv is None or ef_prev is None or es_prev is None or rv_prev is None:
            return StrategyInsight(
                stance="insufficient",
                headline="Indikatoren noch nicht bereit",
                reasons=("Zu wenige gültige Werte für EMA und RSI.",),
                next_step="Auf die nächste abgeschlossene Kerze warten.",
            )
        prev_diff = ef_prev - es_prev
        diff = ef - es
        facts = (
            f"EMA {self.fast}: {fmt_price(ef)} · EMA {self.slow}: {fmt_price(es)}",
            f"RSI {self.rsi_period}: {fmt_number(rv, 1)} (Kaufgrenze {fmt_number(self.rsi_buy_max, 0)}, "
            f"Verkaufsgrenze {fmt_number(self.rsi_sell_min, 0)})",
            f"Abstand EMA {self.fast} zu EMA {self.slow}: {fmt_number(diff, price_decimals(diff), signed=True)}",
        )
        rsi_text = fmt_number(rv, 1)

        # Aufwärtskreuzung
        if prev_diff <= 0.0 < diff:
            if rv < self.rsi_buy_max:
                return StrategyInsight(
                    stance="buy",
                    headline=f"Kaufsignal: EMA-Aufwärtskreuzung, RSI {rsi_text}",
                    reasons=(
                        f"EMA {self.fast} hat EMA {self.slow} von unten nach oben gekreuzt.",
                        f"RSI {rsi_text} liegt unter der Kaufgrenze {fmt_number(self.rsi_buy_max, 0)}.",
                        *facts,
                    ),
                    next_step=(
                        "Nächster Schritt: Risiko-Prüfung (Einsatz, Tagesverlust, Trade-Limits). "
                        "Bei Freigabe eröffnet die App eine Papier-Position mit Stop-Loss und Take-Profit."
                    ),
                    ema_fast=ef,
                    ema_slow=es,
                    rsi=rv,
                )
            return StrategyInsight(
                stance="wait",
                headline=f"Kein Kauf: EMA-Aufwärtskreuzung, aber RSI {rsi_text} über {fmt_number(self.rsi_buy_max, 0)}",
                reasons=(
                    f"EMA {self.fast} hat EMA {self.slow} von unten nach oben gekreuzt.",
                    f"Der RSI-Filter blockiert den Kauf: RSI {rsi_text} liegt über {fmt_number(self.rsi_buy_max, 0)}.",
                    *facts,
                ),
                next_step=(
                    f"Nächster Schritt: Auf eine neue Aufwärtskreuzung warten, bei der der RSI unter "
                    f"{fmt_number(self.rsi_buy_max, 0)} liegt."
                ),
                ema_fast=ef,
                ema_slow=es,
                rsi=rv,
            )

        # Abwärtskreuzung
        if prev_diff >= 0.0 > diff:
            return StrategyInsight(
                stance="sell",
                headline=f"Verkaufssignal: EMA-Abwärtskreuzung, RSI {rsi_text}",
                reasons=(
                    f"EMA {self.fast} hat EMA {self.slow} von oben nach unten gekreuzt.",
                    "Eine offene Papier-Position wird zum Bid-Kurs geschlossen; ohne Position wird nur markiert.",
                    *facts,
                ),
                next_step=(
                    "Nächster Schritt: Position schließen (falls offen). Danach wartet die Strategie auf "
                    f"eine neue Aufwärtskreuzung mit RSI unter {fmt_number(self.rsi_buy_max, 0)}."
                ),
                ema_fast=ef,
                ema_slow=es,
                rsi=rv,
            )

        # RSI steigt über die Verkaufsgrenze
        if rv_prev < self.rsi_sell_min <= rv:
            return StrategyInsight(
                stance="sell",
                headline=f"Verkaufssignal: RSI {rsi_text} über {fmt_number(self.rsi_sell_min, 0)}",
                reasons=(
                    f"RSI {rsi_text} ist über die Verkaufsgrenze {fmt_number(self.rsi_sell_min, 0)} gestiegen.",
                    "Eine offene Papier-Position wird zum Bid-Kurs geschlossen; ohne Position wird nur markiert.",
                    *facts,
                ),
                next_step=(
                    "Nächster Schritt: Position schließen (falls offen). Danach wartet die Strategie auf "
                    f"eine neue Aufwärtskreuzung mit RSI unter {fmt_number(self.rsi_buy_max, 0)}."
                ),
                ema_fast=ef,
                ema_slow=es,
                rsi=rv,
            )

        # Kein frisches Signal: aktuellen Zustand beschreiben
        if diff > 0.0:
            return StrategyInsight(
                stance="wait",
                headline=f"Abwarten: Aufwärtstrend aktiv, RSI {rsi_text}",
                reasons=(
                    f"EMA {self.fast} liegt über EMA {self.slow} – der Trend zeigt nach oben.",
                    f"Kein frisches Signal: Für einen Kauf fehlt die Kreuzung, für einen Verkauf liegt "
                    f"RSI unter {fmt_number(self.rsi_sell_min, 0)}.",
                    *facts,
                ),
                next_step=(
                    f"Nächster Schritt: Verkaufssignal beobachten (EMA-Abwärtskreuzung oder RSI über "
                    f"{fmt_number(self.rsi_sell_min, 0)})."
                ),
                ema_fast=ef,
                ema_slow=es,
                rsi=rv,
            )
        return StrategyInsight(
            stance="wait",
            headline=f"Abwarten: Abwärtstrend, RSI {rsi_text}",
            reasons=(
                f"EMA {self.fast} liegt unter EMA {self.slow} – der Trend zeigt nach unten.",
                f"Kein Kaufsignal: Es fehlt die Aufwärtskreuzung mit RSI unter {fmt_number(self.rsi_buy_max, 0)}.",
                *facts,
            ),
            next_step=(
                f"Nächster Schritt: Auf Kaufsignal warten (EMA-Aufwärtskreuzung bei RSI unter "
                f"{fmt_number(self.rsi_buy_max, 0)})."
            ),
            ema_fast=ef,
            ema_slow=es,
            rsi=rv,
        )


class TrendDcaStrategy(Strategy):
    """Trend/DCA: nur oberhalb der EMA 200 kaufen, höchstens einmal pro Intervall (Standard: täglich).

    - Kauf: keine Position offen, Schlusskurs über EMA 200 (langfristiger Aufwärtstrend) und seit
      dem letzten Kauf mindestens ``interval_hours`` vergangen. Zusätzlich gelten die Schutzfilter
      (dünne Stunden, Spread, Verlustserie, Chop/ATR).
    - Verkauf: Schlusskurs fällt unter die EMA 200 → aus dem Markt (Cash). Kein festes Ziel; ein
      weiter Stop-Loss (``stop_loss_pct``) bleibt als Sicherheitsnetz.
    - Braucht mindestens 201 abgeschlossene Kerzen (EMA 200). Wenige Trades, niedrige Kosten.
    """

    name = "Trend/DCA (EMA-200-Filter)"

    def __init__(
        self,
        config: AppConfig,
        trend_period: int = 200,
        interval_hours: float = 24.0,
        stop_loss_pct: float = 8.0,
    ) -> None:
        self.config = config
        self.trend_period = max(20, int(trend_period))
        self.interval_hours = max(0.0, float(interval_hours))
        self.stop_loss_pct = max(0.5, float(stop_loss_pct))
        self.description = (
            f"Kauft nur, wenn der Kurs über der EMA {self.trend_period} liegt, und höchstens einmal pro "
            f"{self.interval_hours:g} Stunden. Fällt der Kurs unter die EMA {self.trend_period}, wird verkauft "
            "(aus dem Markt). Kein festes Kursziel; Stop-Loss als Sicherheitsnetz. Wenige Trades, niedrige Kosten."
        )
        self._last_entry_ms: int | None = None
        self._block_notes: list[str] = []

    @property
    def needed(self) -> int:
        return self.trend_period + 1

    def set_context(self, context: StrategyContext) -> None:
        self._context = context

    def _add_block(self, note: str) -> None:
        text = " ".join(str(note or "").split())
        if text and (not self._block_notes or self._block_notes[-1] != text):
            self._block_notes.append(text)
            del self._block_notes[:-5]

    def take_block_notes(self) -> list[str]:
        notes, self._block_notes = self._block_notes, []
        return notes

    def note_signal_result(self, signal: Signal) -> None:
        if signal.action == "buy" and signal.executed:
            self._last_entry_ms = int(signal.time)

    def on_candles(self, candles: list[Candle]) -> Signal | None:
        from .filters import check_entry_filters, trend_ema_state

        if len(candles) < self.needed:
            return None
        _ema, below = trend_ema_state(candles)
        if below is None:
            return None
        last = candles[-1]
        context = getattr(self, "_context", StrategyContext())
        position = context.position
        if position is not None:
            if below:
                return Signal(
                    action="sell",
                    time=last.time,
                    price=last.close,
                    reason=f"Kurs unter EMA {self.trend_period} – Trendfilter: aus dem Markt",
                )
            return None
        if below:
            return None
        reason = check_entry_filters(self.config, candles, int(context.loss_streak), now_ms=last.time, check_trend=False)
        if reason:
            self._add_block(reason)
            return None
        if self._last_entry_ms is not None and self.interval_hours > 0:
            if last.time - self._last_entry_ms < self.interval_hours * 3_600_000:
                return None
        return Signal(
            action="buy",
            time=last.time,
            price=last.close,
            reason=f"Kurs über EMA {self.trend_period} – Trend intakt, Sparplan-Kauf (Abstand {self.interval_hours:g} h)",
            stop_pct=self.stop_loss_pct,
            take_pct=0.0,
        )

    def explain(self, candles: list[Candle]) -> StrategyInsight:
        from .filters import trend_ema_state

        needed = self.needed
        if len(candles) < needed:
            return StrategyInsight(
                stance="insufficient",
                headline=f"Warte auf mehr Kerzen ({len(candles)}/{needed})",
                reasons=(f"Für die EMA {self.trend_period} fehlen noch {needed - len(candles)} abgeschlossene Kerzen.",),
                next_step="Weiter beobachten – die Strategie startet automatisch, sobald genug Kerzen da sind.",
            )
        ema200, below = trend_ema_state(candles)
        last = candles[-1]
        context = getattr(self, "_context", StrategyContext())
        position = context.position
        facts = (
            f"Kurs: {fmt_price(last.close)} · EMA {self.trend_period}: {fmt_price(ema200 or 0.0)}",
            f"Abstand zur EMA {self.trend_period}: "
            f"{fmt_number((last.close - (ema200 or last.close)) / (ema200 or last.close) * 100.0, 2, signed=True)} %",
            f"Abstand zwischen Sparplan-Käufen: {self.interval_hours:g} h",
        )
        if position is not None:
            if below:
                return StrategyInsight(
                    stance="sell",
                    headline=f"Verkaufssignal: Kurs unter EMA {self.trend_period} – aus dem Markt",
                    reasons=("Der Schlusskurs liegt unter der EMA 200 (Abwärtstrend).", *facts),
                    next_step="Position wird geschlossen; die Strategie bleibt in Cash, bis der Kurs wieder über der EMA 200 liegt.",
                    ema_slow=ema200,
                )
            return StrategyInsight(
                stance="wait",
                headline="Position halten: Kurs über EMA 200",
                reasons=("Der Aufwärtstrend ist intakt; gehalten wird, bis der Kurs unter die EMA 200 fällt.", *facts),
                next_step="Auf Bruch unter die EMA 200 warten (dann Verkauf).",
                ema_slow=ema200,
            )
        if below:
            return StrategyInsight(
                stance="wait",
                headline=f"Kein Trade: Preis unter EMA {self.trend_period} – Abwärtstrend",
                reasons=("Die Trend-Regel kauft nicht im Abwärtstrend (Preis unter der EMA 200).", *facts),
                next_step="Auf Kurs über der EMA 200 warten.",
                ema_slow=ema200,
            )
        return StrategyInsight(
            stance="buy",
            headline=f"Kurs über EMA {self.trend_period}: Trend intakt",
            reasons=("Der Preis liegt über der EMA 200 – ein Sparplan-Kauf ist erlaubt, sobald das Intervall erreicht ist.", *facts),
            next_step="Risiko-Prüfung und ggf. KI-Veto; danach Kauf.",
            ema_slow=ema200,
        )


class DonchianBreakoutStrategy(Strategy):
    """4h-Donchian-Breakout (Turtle-Stil): wenige, große Trades.

    - Kauf: Schlusskurs bricht über das Hoch der letzten 20 Kerzen (ohne die aktuelle) aus.
      Stop-Loss = 2,5 × ATR(14) unter dem Einstieg (als Prozent für die Engine), kein festes Ziel.
    - Verkauf: Bruch unter das Tief der letzten 10 Kerzen oder Trailing-Stop (3 × ATR unter dem
      höchsten Hoch seit Einstieg), jeweils auf Schlusskursbasis.
    - Zusätzlich gelten die Schutzfilter (dünne Stunden, Spread, Verlustserie, Chop/ATR, EMA 200).
    - Gedacht für 4h-Kerzen; auf 1m/5m-Kerzen ist das Muster zu klein (dann greifen die Filter).
    """

    name = "4h-Donchian-Breakout"

    def __init__(
        self,
        config: AppConfig,
        entry_period: int = 20,
        exit_period: int = 10,
        atr_period: int = 14,
        stop_atr: float = 2.5,
        trail_atr: float = 3.0,
    ) -> None:
        self.config = config
        self.entry_period = max(2, int(entry_period))
        self.exit_period = max(2, int(exit_period))
        self.atr_period = max(2, int(atr_period))
        self.stop_atr = max(0.1, float(stop_atr))
        self.trail_atr = max(0.1, float(trail_atr))
        self.description = (
            f"Kauf beim Ausbruch über das {self.entry_period}-Kerzen-Hoch (4h), Stop {self.stop_atr:g}×ATR({self.atr_period}) "
            f"unter dem Einstieg, Trailing-Ausstieg {self.trail_atr:g}×ATR unter dem Hoch oder Bruch unter das "
            f"{self.exit_period}-Kerzen-Tief. Wenige Trades, große Gewinner möglich, viele kleine Verluste."
        )
        self._block_notes: list[str] = []
        self._context = StrategyContext()

    @property
    def needed(self) -> int:
        return max(self.entry_period, self.exit_period, self.atr_period + 1) + 1

    def set_context(self, context: StrategyContext) -> None:
        self._context = context

    def _add_block(self, note: str) -> None:
        text = " ".join(str(note or "").split())
        if text and (not self._block_notes or self._block_notes[-1] != text):
            self._block_notes.append(text)
            del self._block_notes[:-5]

    def take_block_notes(self) -> list[str]:
        notes, self._block_notes = self._block_notes, []
        return notes

    def on_candles(self, candles: list[Candle]) -> Signal | None:
        from .filters import check_entry_filters
        from .indicators import atr

        if len(candles) < self.needed:
            return None
        last = candles[-1]
        atr_values = atr(candles, self.atr_period)
        atr_now = atr_values[-1]
        if atr_now is None or atr_now <= 0 or last.close <= 0:
            return None
        context = getattr(self, "_context", StrategyContext())
        position = context.position
        if position is None:
            prior_high = max(c.high for c in candles[-(self.entry_period + 1):-1])
            if last.close <= prior_high:
                return None
            reason = check_entry_filters(self.config, candles, int(context.loss_streak), now_ms=last.time)
            if reason:
                self._add_block(reason)
                return None
            stop_pct = self.stop_atr * atr_now / last.close * 100.0
            stop_pct = min(40.0, max(0.10, stop_pct))
            return Signal(
                action="buy",
                time=last.time,
                price=last.close,
                reason=(
                    f"Donchian-Ausbruch: Schlusskurs {fmt_price(last.close)} über {self.entry_period}-Kerzen-Hoch "
                    f"{fmt_price(prior_high)} (Stop {self.stop_atr:g}×ATR = {stop_pct:.2f} %)"
                ),
                stop_pct=round(stop_pct, 4),
                take_pct=0.0,
            )
        # Offene Position: Trailing-Stop (3×ATR unter höchstem Hoch seit Einstieg) oder 10-Kerzen-Tief
        prior_low = min(c.low for c in candles[-(self.exit_period + 1):-1])
        since = [c for c in candles if c.time >= position.entry_time]
        highest = max((c.high for c in since), default=position.entry_price)
        trail = highest - self.trail_atr * atr_now
        if last.close < trail:
            return Signal(
                action="sell",
                time=last.time,
                price=last.close,
                reason=(
                    f"Trailing-Stop: Schlusskurs {fmt_price(last.close)} unter {self.trail_atr:g}×ATR "
                    f"({fmt_price(trail)}) unter dem Hoch {fmt_price(highest)}"
                ),
            )
        if last.close < prior_low:
            return Signal(
                action="sell",
                time=last.time,
                price=last.close,
                reason=f"Donchian-Ausstieg: Schlusskurs unter {self.exit_period}-Kerzen-Tief {fmt_price(prior_low)}",
            )
        return None

    def explain(self, candles: list[Candle]) -> StrategyInsight:
        from .indicators import atr

        needed = self.needed
        if len(candles) < needed:
            return StrategyInsight(
                stance="insufficient",
                headline=f"Warte auf mehr Kerzen ({len(candles)}/{needed})",
                reasons=(f"Für Donchian ({self.entry_period} Kerzen) und ATR({self.atr_period}) fehlen noch {needed - len(candles)} Kerzen.",),
                next_step="Weiter beobachten – die Strategie startet automatisch, sobald genug Kerzen da sind.",
            )
        last = candles[-1]
        atr_values = atr(candles, self.atr_period)
        atr_now = atr_values[-1]
        prior_high = max(c.high for c in candles[-(self.entry_period + 1):-1])
        prior_low = min(c.low for c in candles[-(self.exit_period + 1):-1])
        context = getattr(self, "_context", StrategyContext())
        position = context.position
        facts = (
            f"Kurs: {fmt_price(last.close)} · {self.entry_period}-Kerzen-Hoch: {fmt_price(prior_high)} · "
            f"{self.exit_period}-Kerzen-Tief: {fmt_price(prior_low)}",
            f"ATR({self.atr_period}): {fmt_price(atr_now or 0.0)} "
            f"({fmt_number((atr_now or 0.0) / last.close * 100.0, 2)} % des Kurses)",
            f"Stop: {self.stop_atr:g}×ATR · Trailing: {self.trail_atr:g}×ATR unter dem Hoch",
        )
        if position is not None:
            since = [c for c in candles if c.time >= position.entry_time]
            highest = max((c.high for c in since), default=position.entry_price)
            trail = highest - self.trail_atr * (atr_now or 0.0)
            return StrategyInsight(
                stance="wait",
                headline="Position halten: Ausstieg über Trailing-Stop oder 10-Kerzen-Tief",
                reasons=(
                    f"Höchstes Hoch seit Einstieg: {fmt_price(highest)} – Trailing-Stop bei etwa {fmt_price(trail)}.",
                    f"Verkauft wird, wenn der Schlusskurs unter {fmt_price(max(trail, prior_low))} fällt.",
                    *facts,
                ),
                next_step="Auf Ausbruch nach unten (Trailing-Stop oder 10-Kerzen-Tief) warten.",
            )
        if last.close > prior_high:
            return StrategyInsight(
                stance="buy",
                headline=f"Ausbruch über {self.entry_period}-Kerzen-Hoch",
                reasons=(f"Der Schlusskurs {fmt_price(last.close)} liegt über dem Hoch {fmt_price(prior_high)}.", *facts),
                next_step="Schutzfilter, Risiko-Prüfung und ggf. KI-Veto; danach Kauf mit ATR-Stop.",
            )
        return StrategyInsight(
            stance="wait",
            headline="Abwarten: kein Ausbruch über das 20-Kerzen-Hoch",
            reasons=(f"Der Schlusskurs {fmt_price(last.close)} liegt unter dem {self.entry_period}-Kerzen-Hoch {fmt_price(prior_high)}.", *facts),
            next_step=f"Auf Schlusskurs über {fmt_price(prior_high)} warten.",
        )


def create_strategy(config: AppConfig) -> Strategy:
    """Strategie-Fabrik: Trend/DCA, Donchian-Breakout, EMA/RSI-Regel oder lokale KI (LM Studio)."""
    mode = str(getattr(config, "strategy_mode", "rules") or "rules")
    if mode == "lmstudio":
        from .lmstudio import LmStudioStrategy

        return LmStudioStrategy(config)
    if mode == "trend_dca":
        strategy: Strategy = TrendDcaStrategy(config)
    elif mode == "donchian":
        strategy = DonchianBreakoutStrategy(config)
    else:
        strategy = EmaCrossRsiStrategy(
            fast=config.ema_fast,
            slow=config.ema_slow,
            rsi_period=config.rsi_period,
            rsi_buy_max=config.rsi_buy_max,
            rsi_sell_min=config.rsi_sell_min,
        )
    # KI als Veto nur für Regelstrategien (die KI-Strategie selbst gibt Signale).
    strategy.ai_veto = bool(getattr(config, "ai_veto", False))
    return strategy
