"""Trading-Engine: verbindet Marktdaten, Strategie, Risiko und Papierkonto.

Die Engine enthält keine Oberflächen- und keine Netzwerk-Logik und ist damit
vollständig lokal testbar. ``on_candles`` wird bei jedem Datenabruf aufgerufen.
"""

from __future__ import annotations

import time

from .account import InsufficientFunds, PaperAccount
from .config import AppConfig
from .exchange import ExchangeError
from .filters import loss_streak
from .learning import Journal, JournalEntry, ai_caution, compute_lessons
from .models import Candle, Signal, Trade
from .risk import RiskManager
from .storage import Storage
from .strategy import EmaCrossRsiStrategy, Strategy, StrategyContext, create_strategy

MAX_SIGNALS_KEPT = 300
EXIT_REASON_LABELS = {
    "signal": "Signal",
    "stop_loss": "Stop-Loss",
    "take_profit": "Take-Profit",
    "manual": "Manuell",
    "not_aus": "Not-Aus",
    "symbol_change": "Symbolwechsel",
    "ende": "Testende",
    "exchange_sync": "Börsen-Abgleich",
    "trailing": "Trailing-Stop",
    "trend": "Trendfilter",
    "donchian": "Donchian-Ausstieg",
}


class TradingEngine:
    def __init__(
        self,
        config: AppConfig,
        account: PaperAccount,
        strategy: Strategy,
        risk: RiskManager,
        storage: Storage | None = None,
        veto=None,
        journal: Journal | None = None,
    ) -> None:
        self.config = config
        self.account = account
        self.strategy = strategy
        self.risk = risk
        self.storage = storage
        self.veto = veto                     # optionales KI-Veto (LmVeto) für Regelstrategien
        self.journal: Journal | None = journal  # Trade-Journal (Trades, Ablehnungen, Veto-Auswertung)

        self.last_block_reason: str = ""     # letzter Grund "Kein Trade: ..." für die Oberfläche
        self._last_closed: list[Candle] = []
        self._pending_vetoes: list[dict] = []  # verworfene Käufe, deren Ausgang noch geprüft wird
        self._rule_probe = None                # Regelstrategie für "geplante Signale" im KI-Kontext

        self.trades: list[Trade] = []
        self.open_trade: Trade | None = None
        self.signals: list[Signal] = []
        self.halted = False
        self.next_trade_id = 1
        # Zeitpunkt der letzten verarbeiteten abgeschlossenen Kerze je Zeitrahmen
        self.last_closed: dict[str, int] = {}
        self.last_price: float | None = None
        self.last_price_time: int | None = None
        self.last_symbol: str | None = None
        self.last_timeframe: str | None = None

        # Modus "test" (Spielgeld) oder "live" (Echtgeld). Live ist nur mit Börsen-Client aktiv.
        self.mode: str = "test"
        self.exchange = None                 # Börsen-Client (nur im Live-Modus gesetzt)
        self.audit = None                    # AuditLog (optional)
        self.last_live_error: str = ""      # letzter Börsenfehler für die Anzeige
        self.live_needs_reconcile: bool = False  # Abgleich mit der Börse steht noch aus
        self._live_exit_blocked: bool = False    # nach fehlgeschlagenem Notverkauf: kein blinder Retry

    # ------------------------------------------------------------------ Audit
    def _audit(self, event: str, result: str, reason: str = "", details: dict | None = None) -> None:
        if self.audit is not None:
            self.audit.log(event, self.mode, result, reason, details)

    # ------------------------------------------------------------------ Journal
    def _journal_add(self, **kwargs) -> JournalEntry | None:
        if self.journal is None:
            return None
        try:
            return self.journal.add(JournalEntry(**kwargs))
        except Exception:
            return None

    def _journal_trade(self, trade: Trade) -> None:
        """Schreibt einen abgeschlossenen Trade (Test oder Live) ins Journal."""
        pnl = float(trade.pnl or 0.0)
        outcome = "win" if pnl > 0 else ("loss" if pnl < 0 else "neutral")
        duration = None
        if trade.exit_time and trade.entry_time:
            duration = max(0, int(trade.exit_time - trade.entry_time))
        self._journal_add(
            time_ms=int(trade.exit_time or trade.entry_time or 0),
            mode=self.mode,
            kind="trade",
            strategy=self.strategy.name,
            symbol=trade.symbol,
            timeframe=trade.timeframe,
            action="sell",
            reason=EXIT_REASON_LABELS.get(trade.exit_reason or "", trade.exit_reason or ""),
            outcome=outcome,
            result_eur=round(pnl, 6),
            result_pct=round(pnl / trade.stake_eur * 100.0, 4) if trade.stake_eur else None,
            duration_ms=duration,
            context={
                "entry_price": trade.entry_price,
                "exit_price": trade.exit_price,
                "stake_eur": trade.stake_eur,
                "exit_reason": trade.exit_reason,
                "fees": trade.total_fees,
            },
            note=f"Trade #{trade.id}: {pnl:+.4f} €",
        )

    def _check_pending_vetoes(self, closed: list[Candle]) -> None:
        """Prüft verworfene Käufe nach 12 Kerzen: Kurs gefallen = Veto richtig, gestiegen = falsch."""
        if not self._pending_vetoes or not closed or self.journal is None:
            return
        last = closed[-1]
        step = 60_000
        if len(closed) >= 2:
            step = max(1, int(closed[-1].time - closed[-2].time))
        horizon_ms = 12 * step
        keep: list[dict] = []
        for item in self._pending_vetoes:
            if last.time - int(item.get("time_ms", 0)) < horizon_ms:
                keep.append(item)
                continue
            price0 = float(item.get("price") or 0.0)
            if price0 <= 0:
                continue
            chg = (last.close - price0) / price0 * 100.0
            if chg <= -0.25:
                outcome, note = "right", f"Veto richtig: Kurs fiel danach um {chg:+.2f} %"
            elif chg >= 0.25:
                outcome, note = "wrong", f"Veto falsch: Kurs stieg danach um {chg:+.2f} % (verpasste Chance)"
            else:
                outcome, note = "neutral", f"Veto neutral: Kurs bewegte sich {chg:+.2f} %"
            try:
                self.journal.update(item["id"], outcome=outcome, note=note, result_pct=round(chg, 4))
                self.journal.add(
                    JournalEntry(
                        mode=self.mode,
                        kind="veto_result",
                        strategy=self.strategy.name,
                        symbol=str(item.get("symbol", "")),
                        timeframe=str(item.get("timeframe", "")),
                        action="veto",
                        reason=note,
                        outcome=outcome,
                        result_pct=round(chg, 4),
                        context={"veto_id": item["id"], "price": price0, "price_after": last.close},
                        note=note,
                    )
                )
            except Exception:
                pass
        self._pending_vetoes = keep

    # ------------------------------------------------------------------ Laden/Speichern
    def load(self) -> None:
        """Stellt Konto, Trades und Not-Aus-Zustand aus dem Datenordner wieder her."""
        if self.storage is None:
            return
        self.trades = self.storage.load_trades()
        open_trades = [t for t in self.trades if t.is_open]
        self.open_trade = open_trades[-1] if open_trades else None
        state = self.storage.load_state()
        self.halted = bool(state.get("halted", False))
        max_id = max((t.id for t in self.trades), default=0)
        try:
            self.next_trade_id = max(max_id + 1, int(state.get("next_trade_id", 1)))
        except (TypeError, ValueError):
            self.next_trade_id = max_id + 1
        self.signals = Storage.signals_from_list(state.get("signals", []))
        # Bargeld aus den Trades ableiten, damit Konto und Protokoll immer zusammenpassen
        realized = sum(t.pnl for t in self.trades if not t.is_open and t.pnl is not None)
        open_cost = self.open_trade.cost if self.open_trade is not None else 0.0
        self.account.cash = self.config.starting_balance + realized - open_cost

    def _save(self) -> None:
        if self.storage is None:
            return
        self.storage.save_trades(self.trades)
        self.storage.save_state(
            {
                "halted": self.halted,
                "next_trade_id": self.next_trade_id,
                "signals": Storage.signals_to_list(self.signals[-MAX_SIGNALS_KEPT:]),
            }
        )

    # ------------------------------------------------------------------ Kennzahlen
    @property
    def closed_trades(self) -> list[Trade]:
        return [t for t in self.trades if not t.is_open]

    def equity(self) -> float:
        """Kontostand inklusive offener Position (zum Bid-Kurs des letzten Tickpreises)."""
        price = self.last_price if self.open_trade is not None else None
        return self.account.equity(self.open_trade, price)

    def unrealized_pnl(self) -> float:
        return self.account.unrealized_pnl(self.open_trade, self.last_price)

    def required_cash(self) -> float:
        return self.risk.required_cash()

    def status(self, now_ms: int | None = None) -> tuple[str, str]:
        """("halted" | "paused" | "active", deutsche Beschreibung)."""
        now = int(now_ms) if now_ms is not None else int(time.time() * 1000)
        if self.halted:
            return "halted", "NOT-AUS aktiv – Handel gestoppt"
        pause = self.risk.pause_reason(self.trades, now)
        if pause:
            return "paused", f"Pausiert: {pause}"
        return "active", "Handel aktiv"

    # ------------------------------------------------------------------ Handel
    def open_position(
        self,
        symbol: str,
        timeframe: str,
        mid_price: float,
        now_ms: int,
        stop_loss_pct: float | None = None,
        take_profit_pct: float | None = None,
    ) -> Trade:
        cfg = self.config
        sl = cfg.stop_loss_pct if stop_loss_pct is None else float(stop_loss_pct)
        tp = cfg.take_profit_pct if take_profit_pct is None else float(take_profit_pct)
        trade = self.account.open_long(
            trade_id=self.next_trade_id,
            symbol=symbol,
            timeframe=timeframe,
            stake_eur=cfg.stake_eur,
            mid_price=mid_price,
            time_ms=now_ms,
            stop_loss_pct=sl,
            take_profit_pct=max(0.0, tp),
        )
        if tp <= 0:
            trade.take_price = 0.0  # 0 = kein festes Ziel (Ausstieg über Strategie/Trailing)
        self.next_trade_id += 1
        self.open_trade = trade
        self.trades.append(trade)
        self._save()
        self._audit("order", "ok", f"Papier-Trade #{trade.id} eröffnet: {symbol} {timeframe}, Einsatz {trade.stake_eur:.2f} €")
        return trade

    def close_open_position(self, mid_price: float, now_ms: int, reason: str) -> Trade | None:
        if self.open_trade is None:
            return None
        trade = self.open_trade
        self.account.close_long(trade, mid_price, now_ms, reason)
        self.open_trade = None
        self._save()
        self._audit(
            "order", "ok",
            f"Papier-Trade #{trade.id} geschlossen ({EXIT_REASON_LABELS.get(reason, reason)}): {(trade.pnl or 0.0):+.4f} €",
        )
        self._journal_trade(trade)
        return trade

    def force_close_position(self, now_ms: int | None = None, reason: str = "manual") -> Trade | None:
        """Schließt die offene Position zum letzten Kurs (oder Einstiegspreis, falls noch kein Kurs).

        Im Live-Modus wird dafür eine echte Verkaufsorder an der Börse gesendet.
        """
        if self.open_trade is None:
            return None
        now = int(now_ms) if now_ms is not None else int(time.time() * 1000)
        if self.mode == "live" and self.exchange is not None:
            trade = self.open_trade
            ok, _detail = self._live_close(trade, now, reason)
            return trade if ok else None
        price = self.last_price if self.last_price is not None else self.open_trade.entry_price
        return self.close_open_position(price, now, reason)

    def emergency_stop(self, now_ms: int | None = None) -> Trade | None:
        """Not-Aus: stoppt sofort alles und schließt eine offene Position.

        Wirkt außerhalb der KI (auch im Live-Modus): Die Strategie wird nicht gefragt, und im
        Live-Modus geht sofort eine Verkaufsorder an die Börse. Schlägt sie fehl, bleibt der
        Not-Aus aktiv, die Position bleibt offen und der Fehler steht in ``last_live_error``.
        """
        self.halted = True
        self._audit("not_aus", "ok", "NOT-AUS ausgelöst – Handel gestoppt, offene Position wird geschlossen")
        closed = self.force_close_position(now_ms, reason="not_aus")
        self._save()
        return closed

    def reset_emergency(self) -> None:
        """Hebt den Not-Aus wieder auf (nur durch ausdrückliche Bestätigung in der Oberfläche)."""
        self.halted = False
        self._live_exit_blocked = False
        self._save()
        self._audit("not_aus", "ok", "NOT-AUS aufgehoben – Handel wieder freigegeben")

    def reset_account(self) -> None:
        """Setzt das Papierkonto auf das Startguthaben zurück (nur im Testmodus und ohne offene Position)."""
        if self.mode == "live" or self.exchange is not None:
            raise RuntimeError("Im Live-Modus gibt es kein Papierkonto zum Zurücksetzen")
        if self.open_trade is not None:
            raise RuntimeError("Erst die offene Position schließen")
        self.trades = []
        self.signals = []
        self.next_trade_id = 1
        self.account.cash = self.config.starting_balance
        self.last_price = None
        self._save()

    # ------------------------------------------------------------------ Datenverarbeitung
    def on_candles(
        self,
        symbol: str,
        timeframe: str,
        candles: list[Candle],
        now_ms: int | None = None,
    ) -> list[Trade | Signal]:
        """Verarbeitet einen frischen Kerzensatz (aufsteigend, letzte Kerze = laufend)."""
        if not candles:
            return []
        now = int(now_ms) if now_ms is not None else int(time.time() * 1000)
        self.last_symbol = symbol
        self.last_timeframe = timeframe
        self.last_price = candles[-1].close
        self.last_price_time = now
        events: list[Trade | Signal] = []

        # 0. Live-Modus: vor dem ersten Handel Abgleich mit der Börse (Position wiederherstellen,
        #    nicht doppelt kaufen). Klappt der Abgleich nicht, wird nicht gehandelt.
        if self.mode == "live" and self.exchange is not None and self.live_needs_reconcile:
            ok, msg = self.reconcile_live(now)
            if not ok:
                self.last_live_error = msg
                return events

        # 1. Stop-Loss und Take-Profit anhand des Live-Kurses prüfen
        if self.open_trade is not None and self.open_trade.symbol == symbol and not self.halted:
            bid = self.last_price if self.mode == "live" else self.account.bid(self.last_price)
            if bid <= self.open_trade.stop_price:
                closed = self._protective_exit(now, "stop_loss")
                if closed is not None:
                    events.append(closed)
            elif self.open_trade.take_price > 0 and bid >= self.open_trade.take_price:
                closed = self._protective_exit(now, "take_profit")
                if closed is not None:
                    events.append(closed)

        # 2. Abgeschlossene Kerzen: Strategie nur auf der neuesten neuen Kerze auswerten
        closed = candles[:-1]
        if closed:
            latest = closed[-1].time
            marker = self.last_closed.get(timeframe)
            if marker is None:
                # Erster Datenabruf für diesen Zeitrahmen: nur Ausgangspunkt merken
                self.last_closed[timeframe] = latest
            elif latest > marker:
                self.last_closed[timeframe] = latest
                if not self.halted:
                    signal = self._evaluate(symbol, timeframe, closed, now)
                    if signal is not None:
                        events.append(signal)
                self._save()
        return events

    def strategy_context(self, symbol: str, timeframe: str, now_ms: int) -> StrategyContext:
        """Aktuelle Lage für die Strategie (nur lesend, z. B. für den KI-Marktkontext)."""
        return StrategyContext(
            symbol=symbol,
            timeframe=timeframe,
            position=self.open_trade,
            halted=self.halted,
            pause_reason=self.risk.pause_reason(self.trades, now_ms),
            trades_today=self.risk.trades_today(self.trades, now_ms),
            trades_last_hour=self.risk.trades_last_hour(self.trades, now_ms),
            daily_pnl=self.risk.realized_pnl_today(self.trades, now_ms),
            last_price=self.last_price,
            loss_streak=loss_streak(self.trades),
            recent_results=tuple(
                f"#{t.id} {float(t.pnl or 0.0):+.4f} € ({EXIT_REASON_LABELS.get(t.exit_reason or '', t.exit_reason or '')})"
                for t in self.closed_trades[-5:]
            ),
            model=str(self.config.lm_model or ""),
        )

    def drain_strategy_decisions(self) -> None:
        """Schreibt protokollierte Entscheidungen der Strategie (z. B. jede KI-Antwort) ins Audit-Log."""
        if self.audit is None:
            return
        try:
            decisions = self.strategy.take_decisions()
        except Exception:
            return
        for item in decisions:
            if not isinstance(item, dict):
                continue
            self._audit(
                "ai_decision",
                str(item.get("result", "ok")),
                str(item.get("reason", "")),
                {
                    "action": str(item.get("action", "")),
                    "confidence": item.get("confidence"),
                    "status": str(item.get("status", "")),
                },
            )

    def poll_strategy(self, now_ms: int | None = None) -> list[Trade | Signal]:
        """Holt fertige Signale einer asynchronen Strategie ab (z. B. KI-Antwort aus dem Hintergrund).

        Jedes Signal durchläuft dieselbe Risiko-Prüfung und Ausführung wie ein direktes Signal.
        """
        self.drain_strategy_decisions()
        pending = self.strategy.take_pending()
        if not pending:
            return []
        now = int(now_ms) if now_ms is not None else int(time.time() * 1000)
        events: list[Trade | Signal] = []
        for signal in pending:
            if not isinstance(signal, Signal) or signal.action not in ("buy", "sell"):
                continue
            # Antwort zu einem inzwischen gewechselten Symbol/Zeitrahmen verwerfen
            if self.last_symbol and signal.symbol and signal.symbol != self.last_symbol:
                continue
            if self.last_timeframe and signal.timeframe and signal.timeframe != self.last_timeframe:
                continue
            events.append(self._handle_signal(signal, now))
        if events:
            self._save()
        return events

    def evaluate_at(self, symbol: str, timeframe: str, closed: list[Candle], mid_price: float, now_ms: int) -> Signal | None:
        """Backtest: wertet die Strategie auf ``closed`` aus und führt ein Signal zum Mittelkurs aus.

        Nutzt exakt dieselbe Risiko-Prüfung und Ausführung wie der Live-Testmodus
        (``_evaluate`` / ``_handle_signal``); nur der Ausführungskurs ist vorgegeben
        (im Backtest: Eröffnungskurs der nächsten Kerze).
        """
        self.last_price = mid_price
        return self._evaluate(symbol, timeframe, closed, now_ms)

    def _evaluate(self, symbol: str, timeframe: str, closed: list[Candle], now_ms: int) -> Signal | None:
        self._check_pending_vetoes(closed)
        ctx = self.strategy_context(symbol, timeframe, now_ms)
        from .lmstudio import LmStudioStrategy

        if isinstance(self.strategy, LmStudioStrategy):
            # Geplante Signale der Regelstrategie für den KI-Kontext (nur lesend, ohne Ausführung)
            try:
                if self._rule_probe is None:
                    self._rule_probe = EmaCrossRsiStrategy(
                        fast=self.config.ema_fast, slow=self.config.ema_slow, rsi_period=self.config.rsi_period,
                        rsi_buy_max=self.config.rsi_buy_max, rsi_sell_min=self.config.rsi_sell_min,
                    )
                self._rule_probe.set_context(ctx)
                probe = self._rule_probe.on_candles(closed)
                rule_text = f"{probe.action.upper()}: {probe.reason}" if probe is not None else "kein Signal (HOLD)"
            except Exception:
                rule_text = "nicht verfügbar"
            from dataclasses import replace as _replace

            ctx = _replace(ctx, rule_signal=rule_text)
        self.strategy.set_context(ctx)
        self._last_closed = list(closed)
        signal = self.strategy.on_candles(closed)
        if signal is None or signal.action not in ("buy", "sell"):
            # Schutzfilter: Grund „Kein Trade: ...“ ins Audit und für die Oberfläche merken
            try:
                notes = list(self.strategy.take_block_notes())
            except Exception:
                notes = []
            if notes:
                text = "Kein Trade: " + str(notes[-1])
                self.last_block_reason = text
                self._audit("risk_reject", "blocked", f"{symbol} ({timeframe}): {text}", {"action": "buy", "filter": "no_trade"})
                self._journal_add(
                    mode=self.mode, kind="reject", strategy=self.strategy.name, symbol=symbol, timeframe=timeframe,
                    action="buy", reason=str(notes[-1]), outcome="blocked",
                    context={"price": self.last_price, "filter": "no_trade"},
                )
            return None
        signal.symbol = symbol
        signal.timeframe = timeframe
        self.last_block_reason = ""
        self._audit("ai_decision", "signal", f"{signal.action.upper()} {symbol} ({timeframe}): {signal.reason}")
        return self._handle_signal(signal, now_ms)

    def _handle_signal(self, signal: Signal, now_ms: int) -> Signal:
        """Prüft ein Signal gegen die Risiko-Regeln und führt es aus.

        Testmodus: Papierkonto (Gebühr, Spread). Live-Modus: echte Spot-Market-Order an der Börse,
        nur wenn die Risiko-Prüfung zustimmt. Bei Börsenfehler wird nichts gebucht und nicht
        automatisch wiederholt.
        """
        self.signals.append(signal)
        if len(self.signals) > MAX_SIGNALS_KEPT:
            self.signals = self.signals[-MAX_SIGNALS_KEPT:]

        if signal.action == "buy":
            decision = self.risk.can_open(
                now_ms=now_ms,
                trades=self.trades,
                has_position=self.open_trade is not None,
                required_cash=self.required_cash(),
                cash=self.account.cash,
                halted=self.halted,
            )
            if not decision.allowed:
                signal.note = f"Nicht ausgeführt: {decision.reason}"
                self._audit("risk_reject", "blocked", f"Kauf {signal.symbol} abgelehnt: {decision.reason}")
                self._journal_add(
                    mode=self.mode, kind="reject", strategy=self.strategy.name, symbol=signal.symbol,
                    timeframe=signal.timeframe, action="buy", reason=decision.reason, outcome="blocked",
                    context={"price": signal.price, "filter": "risk"},
                )
                self.strategy.note_signal_result(signal)
                return signal
            if self.veto is not None:
                if hasattr(self.veto, "set_context"):
                    try:
                        self.veto.set_context(self.strategy_context(signal.symbol, signal.timeframe, now_ms))
                    except Exception:
                        pass
                try:
                    allowed, vreason = self.veto.review(signal, self._last_closed)
                except Exception as exc:  # ungültige KI-Antwort / Absturz → kein Trade
                    allowed, vreason = False, f"ungültige KI-Antwort ({exc})"
                if not allowed:
                    signal.note = f"Kein Trade: KI-Veto – {vreason}"
                    self.last_block_reason = signal.note
                    self._audit(
                        "risk_reject", "blocked", f"Kauf {signal.symbol}: {signal.note}",
                        {"action": "buy", "filter": "ai_veto"},
                    )
                    entry = self._journal_add(
                        mode=self.mode, kind="veto", strategy=self.strategy.name, symbol=signal.symbol,
                        timeframe=signal.timeframe, action="buy", reason=vreason, outcome="blocked",
                        context={"price": float(signal.price or 0.0), "signal_reason": signal.reason},
                        note="KI-Veto",
                    )
                    if entry is not None:
                        self._pending_vetoes.append({
                            "id": entry.id,
                            "time_ms": int(now_ms),
                            "price": float(signal.price or self.last_price or 0.0),
                            "symbol": signal.symbol,
                            "timeframe": signal.timeframe,
                        })
                    self.strategy.note_signal_result(signal)
                    return signal
                self._audit("ai_decision", "ok", f"KI-Veto freigegeben ({vreason or 'ok'}): {signal.symbol}")
            if self.mode == "live" and self.exchange is not None:
                return self._live_buy(signal, now_ms)
            price = self.last_price if self.last_price is not None else signal.price
            try:
                self.open_position(
                    signal.symbol, signal.timeframe, price, now_ms,
                    stop_loss_pct=signal.stop_pct, take_profit_pct=signal.take_pct,
                )
            except (InsufficientFunds, ValueError) as exc:
                signal.note = f"Nicht ausgeführt: {exc}"
                self._audit("risk_reject", "blocked", f"Kauf {signal.symbol} abgelehnt: {exc}")
                self.strategy.note_signal_result(signal)
                return signal
            signal.executed = True
            signal.note = "Ausgeführt"
            self.strategy.note_signal_result(signal)
            return signal

        # Verkaufssignal: nur die eigene offene Position wird geschlossen
        if self.mode == "live" and self.exchange is not None:
            return self._live_sell(signal, now_ms)
        if self.open_trade is not None:
            self.close_open_position(self.last_price, now_ms, "signal")
            signal.executed = True
            signal.note = "Position geschlossen"
        else:
            signal.note = "Keine offene Position"
        self.strategy.note_signal_result(signal)
        return signal

    # ------------------------------------------------------------------ Live-Handel (Echtgeld)
    def _protective_exit(self, now_ms: int, reason: str) -> Trade | None:
        """Stop-Loss / Take-Profit: im Testmodus Papierkonto, im Live-Modus echte Verkaufsorder."""
        if self.open_trade is None:
            return None
        if self.mode == "live" and self.exchange is not None:
            if self._live_exit_blocked:
                return None  # letzter Notverkauf schlug fehl: kein blinder Retry
            trade = self.open_trade
            ok, _detail = self._live_close(trade, now_ms, reason)
            if not ok:
                self._live_exit_blocked = True
                return None
            return trade
        price = self.last_price if self.last_price is not None else self.open_trade.entry_price
        return self.close_open_position(price, now_ms, reason)

    def _live_buy(self, signal: Signal, now_ms: int) -> Signal:
        """Echte Spot-Market-Kauforder. Bei Fehler/Zeitüberschreitung: keine Buchung, kein Retry."""
        symbol = signal.symbol or self.last_symbol or self.config.symbol
        quote = round(float(self.config.stake_eur), 8)
        # Vor jeder Order: Mindestmenge/-notional und Lot-Size der Börse prüfen (keine abgelehnte Order senden)
        info = None
        getter = getattr(self.exchange, "min_order_info", None)
        if callable(getter):
            try:
                info = getter(symbol)
            except Exception:
                info = None
        if isinstance(info, dict):
            from .live import order_size_problem

            ok, problem = order_size_problem(self.config, info, price=self.last_price)
            if not ok:
                self.last_block_reason = f"Kein Trade: {problem}"
                signal.executed = False
                signal.note = self.last_block_reason
                self._audit(
                    "risk_reject", "blocked", f"Kauf {symbol} {quote:.2f}: {problem}",
                    {"action": "buy", "filter": "min_order"},
                )
                self._journal_add(
                    mode=self.mode, kind="reject", strategy=self.strategy.name, symbol=symbol,
                    timeframe=signal.timeframe, action="buy", reason=problem, outcome="blocked",
                    context={"price": self.last_price, "filter": "min_order"},
                )
                self.strategy.note_signal_result(signal)
                return signal
        try:
            fill = self.exchange.market_buy(symbol, quote)
        except ExchangeError as exc:
            self._live_order_failed(signal, f"Kauforder fehlgeschlagen: {exc.message}", symbol, quote)
            return signal
        except Exception as exc:  # Absturzschutz: nie still weiterhandeln
            self._live_order_failed(signal, f"Unerwarteter Börsenfehler beim Kauf: {exc}", symbol, quote)
            return signal
        try:
            qty = float(fill.filled_qty)
            entry_price = float(fill.avg_price)
            spent = float(fill.quote_amount)
            fee = max(0.0, float(fill.fee_quote))
            order_id = str(fill.order_id)
            partial = bool(fill.partial)
        except (AttributeError, TypeError, ValueError):
            self._live_order_failed(signal, "Unerwartete Order-Antwort der Börse", symbol, quote)
            return signal
        if qty <= 0:
            self._live_order_failed(signal, "Börse hat die Kauforder nicht ausgeführt", symbol, quote)
            return signal
        if spent <= 0:
            price_fallback = self.last_price if self.last_price is not None else entry_price
            spent = qty * price_fallback
        if entry_price <= 0:
            entry_price = spent / qty
        cfg = self.config
        sl = cfg.stop_loss_pct if signal.stop_pct is None else float(signal.stop_pct)
        tp = cfg.take_profit_pct if signal.take_pct is None else float(signal.take_pct)
        trade = Trade(
            id=self.next_trade_id,
            symbol=symbol,
            timeframe=signal.timeframe or self.last_timeframe or cfg.timeframe,
            stake_eur=spent,
            quantity=qty,
            entry_time=now_ms,
            entry_price=entry_price,
            entry_fee=fee,
            stop_price=entry_price * (1.0 - sl / 100.0),
            take_price=entry_price * (1.0 + tp / 100.0) if tp > 0 else 0.0,
        )
        self.next_trade_id += 1
        self.trades.append(trade)
        self.open_trade = trade
        self.account.cash -= trade.cost
        self.last_live_error = ""
        self._live_exit_blocked = False
        partial_text = ", Teilausführung" if partial else ""
        signal.executed = True
        signal.note = f"Ausgeführt (Börse, Order {order_id}{partial_text})"
        self._audit(
            "order", "ok",
            f"Kauforder {symbol}: {quote:.2f} Quote → {qty:.8f} zu {entry_price:.4f} "
            f"(Order {order_id}{partial_text})",
        )
        self.strategy.note_signal_result(signal)
        self._save()
        return signal

    def _live_order_failed(self, signal: Signal, message: str, symbol: str, quote: float) -> None:
        self.last_live_error = message
        signal.executed = False
        signal.note = f"Nicht ausgeführt: Börsenfehler: {message}"
        self._audit("order", "error", f"Kauf {symbol} {quote:.2f}: {message}")
        self.strategy.note_signal_result(signal)

    def _live_sell(self, signal: Signal, now_ms: int) -> Signal:
        trade = self.open_trade
        if trade is None:
            signal.note = "Keine offene Position"
            self.strategy.note_signal_result(signal)
            return signal
        ok, detail = self._live_close(trade, now_ms, "signal")
        if ok:
            signal.executed = True
            signal.note = f"Position geschlossen (Börse, Order {detail})"
        else:
            signal.executed = False
            signal.note = f"Nicht ausgeführt: Börsenfehler: {detail}"
        self.strategy.note_signal_result(signal)
        return signal

    def _live_close(self, trade: Trade, now_ms: int, reason: str) -> tuple[bool, str]:
        """Echte Spot-Market-Verkaufsorder für die offene Position.

        Gibt ``(True, Order-Nummer bzw. Hinweis)`` zurück oder ``(False, Fehlermeldung)``.
        Bei Teilausführung bleibt der Rest offen; die Position bleibt immer konsistent.
        """
        qty = float(trade.quantity)
        symbol = trade.symbol
        label = EXIT_REASON_LABELS.get(reason, reason)
        try:
            fill = self.exchange.market_sell(symbol, qty)
        except ExchangeError as exc:
            msg = exc.message
            self.last_live_error = f"Verkaufsorder fehlgeschlagen ({label}): {msg}"
            self._audit("order", "error", f"Verkauf {symbol} ({label}): {msg}")
            return False, msg
        except Exception as exc:
            msg = f"Unerwarteter Börsenfehler beim Verkauf: {exc}"
            self.last_live_error = f"Verkaufsorder fehlgeschlagen ({label}): {msg}"
            self._audit("order", "error", f"Verkauf {symbol} ({label}): {msg}")
            return False, msg
        try:
            filled = float(fill.filled_qty)
            exit_price = float(fill.avg_price)
            proceeds = float(fill.quote_amount)
            fee = max(0.0, float(fill.fee_quote))
            order_id = str(fill.order_id)
            partial = bool(fill.partial)
        except (AttributeError, TypeError, ValueError):
            msg = "Unerwartete Order-Antwort der Börse"
            self.last_live_error = f"Verkaufsorder fehlgeschlagen ({label}): {msg}"
            self._audit("order", "error", f"Verkauf {symbol} ({label}): {msg}")
            return False, msg
        if filled <= 0:
            msg = "Börse hat die Verkaufsorder nicht ausgeführt"
            self.last_live_error = f"Verkaufsorder fehlgeschlagen ({label}): {msg}"
            self._audit("order", "error", f"Verkauf {symbol} ({label}): {msg}")
            return False, msg
        if exit_price <= 0:
            exit_price = (self.last_price if self.last_price is not None else trade.entry_price)
        if proceeds <= 0:
            proceeds = filled * exit_price
        remaining = qty - filled
        if remaining > max(qty * 0.02, 1e-12):
            # Teilausführung: nur der verkaufte Teil wird gebucht, der Rest bleibt offen.
            fraction = filled / qty
            self.account.cash += proceeds - fee
            trade.quantity = remaining
            trade.stake_eur *= (1.0 - fraction)
            trade.entry_fee *= (1.0 - fraction)
            self.last_live_error = ""
            self._audit(
                "order", "ok",
                f"Teilverkauf {symbol} ({label}): {filled:.8f} von {qty:.8f} zu {exit_price:.4f} "
                f"(Order {order_id}); Rest {remaining:.8f} bleibt offen",
            )
            self._save()
            return True, f"{order_id}, Teilausführung {filled:.8f} von {qty:.8f}"
        self.account.cash += proceeds - fee
        trade.exit_time = now_ms
        trade.exit_price = exit_price
        trade.exit_fee = fee
        trade.pnl = proceeds - fee - trade.cost
        trade.exit_reason = reason
        self.open_trade = None
        self.last_live_error = ""
        self._live_exit_blocked = False
        partial_text = ", Teilausführung" if partial else ""
        self._audit(
            "order", "ok",
            f"Verkaufsorder {symbol}: {filled:.8f} zu {exit_price:.4f} ({label}): "
            f"{(trade.pnl or 0.0):+.4f} € netto (Order {order_id}{partial_text})",
        )
        self._journal_trade(trade)
        self._save()
        return True, order_id

    def reconcile_live(self, now_ms: int) -> tuple[bool, str]:
        """Gleicht die lokale Position mit dem echten Bestand an der Börse ab.

        - Offene Position lokal + Bestand an der Börse: bestätigen (Menge ggf. anpassen).
        - Offene Position lokal, aber kein Bestand mehr: extern geschlossen → lokal schließen.
        - Kein lokaler Trade, aber Bestand an der Börse: Position übernehmen (kein Doppelkauf).
        - Kein Bestand, kein Trade: nichts zu tun.
        - Börsenfehler: ``(False, Meldung)``; die Engine handelt dann nicht weiter.
        """
        if self.exchange is None:
            return False, "Kein Börsen-Client für den Abgleich vorhanden."
        trade = self.open_trade
        symbol = trade.symbol if trade is not None else (self.last_symbol or self.config.symbol)
        base, _quote = _split_asset(symbol)
        try:
            balance = float(self.exchange.base_balance(symbol))
        except ExchangeError as exc:
            msg = f"Abgleich mit der Börse fehlgeschlagen: {exc.message}"
            self._audit("reconcile", "error", msg)
            return False, msg
        except Exception as exc:
            msg = f"Abgleich mit der Börse fehlgeschlagen: {exc}"
            self._audit("reconcile", "error", msg)
            return False, msg
        if balance < 0:
            balance = 0.0
        price = self.last_price if self.last_price is not None else (trade.entry_price if trade is not None else 0.0)
        if trade is not None:
            if balance >= trade.quantity * 0.5:
                if abs(balance - trade.quantity) > max(trade.quantity * 0.02, 1e-12):
                    old_qty = trade.quantity
                    trade.quantity = balance
                    self._audit(
                        "reconcile", "ok",
                        f"Offene Position bestätigt; Menge an die Börse angepasst "
                        f"({old_qty:.8f} → {balance:.8f} {base})",
                    )
                else:
                    self._audit("reconcile", "ok", f"Offene Position bestätigt: {balance:.8f} {base} an der Börse")
                self.live_needs_reconcile = False
                self.last_live_error = ""
                self._save()
                return True, "Offene Position mit der Börse bestätigt."
            exit_price = price if price > 0 else trade.entry_price
            self.account.cash += trade.quantity * exit_price
            trade.exit_time = int(now_ms)
            trade.exit_price = exit_price
            trade.exit_fee = 0.0
            trade.pnl = trade.quantity * exit_price - trade.cost
            trade.exit_reason = "exchange_sync"
            self.open_trade = None
            self._audit(
                "reconcile", "ok",
                f"Offene Position an der Börse nicht mehr vorhanden – lokal geschlossen "
                f"({trade.quantity:.8f} {base} zu {exit_price:.4f})",
            )
            self.live_needs_reconcile = False
            self.last_live_error = ""
            self._save()
            return True, "Die offene Position war an der Börse nicht mehr vorhanden und wurde lokal geschlossen."
        if balance > 0:
            if price <= 0:
                return False, "Kein aktueller Kurs für den Abgleich verfügbar."
            threshold = max(1e-12, float(self.config.stake_eur) * 0.2 / price, 1e-12)
            if balance >= threshold:
                cfg = self.config
                adopted = Trade(
                    id=self.next_trade_id,
                    symbol=symbol,
                    timeframe=self.last_timeframe or cfg.timeframe,
                    stake_eur=balance * price,
                    quantity=balance,
                    entry_time=int(now_ms),
                    entry_price=price,
                    entry_fee=0.0,
                    stop_price=price * (1.0 - cfg.stop_loss_pct / 100.0),
                    take_price=price * (1.0 + cfg.take_profit_pct / 100.0),
                )
                self.next_trade_id += 1
                self.trades.append(adopted)
                self.open_trade = adopted
                self.account.cash -= adopted.cost
                self._audit(
                    "reconcile", "ok",
                    f"Offene Position aus Börsendaten übernommen: {balance:.8f} {base} zu {price:.4f} "
                    "– es wird nicht doppelt gekauft",
                )
                self.live_needs_reconcile = False
                self.last_live_error = ""
                self._save()
                return True, f"Offene Position aus der Börse übernommen ({base} {balance:.8f}). Es wird nicht doppelt gekauft."
        self.live_needs_reconcile = False
        self.last_live_error = ""
        self._audit("reconcile", "ok", "Keine offene Position an der Börse")
        return True, "Keine offene Position an der Börse."


def _split_asset(symbol: str) -> tuple[str, str]:
    text = str(symbol or "BTC/USDT").upper().replace("-", "/")
    if "/" in text:
        base, quote = text.split("/", 1)
        return base.strip(), quote.strip()
    return text, "USDT"


def build_engine(config: AppConfig, storage: Storage | None = None) -> TradingEngine:
    """Baut Konto, Strategie, Risikomanager und Engine aus der Konfiguration."""
    account = PaperAccount(config.starting_balance, config.fee_rate_pct, config.spread_pct)
    strategy = create_strategy(config)
    risk = RiskManager(config)
    veto = None
    if getattr(strategy, "ai_veto", False):
        from .lmstudio import LmVeto

        veto = LmVeto(config)
    journal = Journal(storage.data_dir / "journal.jsonl") if storage is not None else None
    engine = TradingEngine(config, account, strategy, risk, storage, veto=veto, journal=journal)
    engine.load()
    if journal is not None:
        entries = journal.read()
        lessons = compute_lessons(entries)
        if hasattr(strategy, "lessons"):
            strategy.lessons = lessons
        if veto is not None:
            veto.set_lessons(lessons)
            veto.set_caution(*ai_caution(entries))
    return engine
