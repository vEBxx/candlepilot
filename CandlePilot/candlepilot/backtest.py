"""Ehrlicher Backtest für CandlePilot (nur Spielgeld, kein Echtgeld).

Der Backtest nutzt exakt dieselben Bausteine wie der Live-Testmodus:
- ``TradingEngine`` mit ``RiskManager`` (Einsatz, Stop-Loss, Take-Profit, Tagesverlust-Grenze,
  Stunden-/Tages-Limits, kein Nachkaufen) über ``evaluate_at`` / ``poll_strategy``,
- ``PaperAccount`` (Gebühr je Seite, Spread) – hier nur um die einstellbare Slippage erweitert,
- dieselbe Strategie-Schnittstelle (``on_candles``), inklusive lokaler KI mit Aufruf-Limit.

Ehrliche Ausführung:
- Die Strategie sieht zur Kerze i nur die abgeschlossenen Kerzen davor (``candles[:i]``).
- Ein Signal wird erst zur nächsten Kerze ausgeführt, und zwar zu deren Eröffnungskurs
  (Ask + Slippage beim Kauf, Bid − Slippage beim Verkauf).
- Stop-Loss / Take-Profit werden mit Hoch/Tief der Kerze geprüft; treffen beide im selben
  Kerzenbereich, gilt konservativ zuerst der Stop-Loss. Ein Kurssprung über den Stop hinaus
  wird zum Eröffnungskurs gefüllt.
- Keine Kerze wird doppelt ausgewertet oder gehandelt; es gibt keine Zukunftsdaten.

Selbstbetrug-Prüfung:
- Der Zeitraum wird in Training (erste 70 %) und Test (letzte 30 %) geteilt; jeder Abschnitt
  startet mit frischem Papierkonto, damit die Ergebnisse vergleichbar sind.
- Zusätzlich eine einfache Walk-Forward-Prüfung: der Zeitraum wird in Abschnitte geteilt und
  die Strategie in jedem späteren Abschnitt erneut auf einem frischen Konto getestet.
- Es werden keine Parameter optimiert: ``variants_tested`` ist 1 (die aktuellen Einstellungen).
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import dataclass

from .account import PaperAccount
from .config import AppConfig
from .engine import TradingEngine
from .lmstudio import LmStudioStrategy
from .market_data import TIMEFRAME_MS
from .models import Candle, Signal, Trade
from .risk import RiskManager
from .strategy import Strategy, create_strategy
from .util import fmt_number

MIN_CANDLES = 60
DEFAULT_SPLIT = 0.70
DEFAULT_FOLDS = 4
DEFAULT_AI_CHECKS = 30
AI_CHECKS_MAX = 200


class BacktestCancelled(Exception):
    """Der Backtest wurde vom Nutzer abgebrochen."""


class BacktestError(Exception):
    """Backtest kann nicht durchgeführt werden (z. B. zu wenige Kerzen)."""


class BacktestAccount(PaperAccount):
    """Papierkonto wie im Live-Testmodus, zusätzlich mit Slippage in Prozent je Seite.

    Buy = Ask × (1 + Slippage), Sell = Bid × (1 − Slippage). Gebühr und Spread
    kommen unverändert aus ``PaperAccount``.
    """

    def __init__(self, cash: float, fee_rate_pct: float, spread_pct: float, slippage_pct: float = 0.0) -> None:
        super().__init__(cash, fee_rate_pct, spread_pct)
        self.slippage_pct = max(0.0, float(slippage_pct))

    @property
    def _slip(self) -> float:
        return self.slippage_pct / 100.0

    def ask(self, mid_price: float) -> float:
        return super().ask(mid_price) * (1.0 + self._slip)

    def bid(self, mid_price: float) -> float:
        return super().bid(mid_price) * (1.0 - self._slip)


@dataclass(frozen=True)
class Metrics:
    trades: int
    wins: int
    losses: int
    win_rate: float              # Prozent der abgeschlossenen Trades
    net_eur: float
    net_pct: float               # bezogen auf das Startguthaben
    gross_profit: float
    gross_loss: float            # negativ oder 0
    profit_factor: float | None  # None = nicht berechenbar; inf = keine Verluste
    expectancy_eur: float        # Erwartungswert je Trade
    max_drawdown_eur: float
    max_drawdown_pct: float
    best_streak: int             # längste Gewinnserie
    worst_streak: int            # längste Verlustserie
    fees_eur: float
    buy_hold_eur: float
    buy_hold_pct: float
    start_balance: float
    end_balance: float


@dataclass
class SegmentResult:
    label: str
    kind: str                      # "train" | "test" | "walkforward"
    start_ms: int
    end_ms: int
    candle_count: int
    metrics: Metrics
    trades: list[Trade]
    signals: list[Signal]
    equity: list[tuple[int, float]]       # (Zeit, Kontostand) je Kerze
    buy_hold: list[tuple[int, float]]     # (Zeit, Buy-and-Hold-Kapital) je Kerze
    ai_checks: int
    starting_balance: float


@dataclass
class BacktestReport:
    symbol: str
    timeframe: str
    strategy_name: str
    strategy_mode: str
    provider: str
    slippage_pct: float
    stake_eur: float
    start_ms: int
    end_ms: int
    candle_count: int
    train: SegmentResult
    test: SegmentResult
    walk_forward: list[SegmentResult]
    warnings: list[str]
    variants_tested: int
    segments_tested: int
    ai_checks_total: int
    ai_check_limit: int | None
    split_ratio: float
    folds: int
    duration_seconds: float
    # Kostenquote (aus den Einstellungen + Slippage) – ehrliche Kennzahl, keine Gewinnzusage
    cost_roundtrip_pct: float = 0.0
    cost_share_stop_pct: float = 0.0
    breakeven_win_rate_pct: float | None = None
    cost_warnings: tuple[str, ...] = ()


# ---------------------------------------------------------------------------- Kennzahlen
def compute_metrics(
    trades: list[Trade],
    equity_values: list[float],
    starting_balance: float,
    buy_hold_eur: float,
) -> Metrics:
    """Berechnet den Bericht aus abgeschlossenen Trades, Kapitalkurve und Buy-and-Hold-Ergebnis."""
    closed = [t for t in trades if not t.is_open and t.pnl is not None]
    count = len(closed)
    wins = [t for t in closed if t.pnl > 0]
    losses = [t for t in closed if t.pnl < 0]
    gross_profit = sum(t.pnl for t in wins)
    gross_loss = sum(t.pnl for t in losses)
    fees = sum(t.total_fees for t in closed)
    net = sum(t.pnl for t in closed)
    if gross_loss < 0:
        profit_factor: float | None = gross_profit / abs(gross_loss)
    elif gross_profit > 0:
        profit_factor = math.inf
    else:
        profit_factor = None

    peak = float(starting_balance)
    max_dd_eur = 0.0
    max_dd_pct = 0.0
    for value in equity_values:
        if value > peak:
            peak = value
        dd = peak - value
        if dd > max_dd_eur:
            max_dd_eur = dd
            max_dd_pct = (dd / peak * 100.0) if peak > 0 else 0.0

    best_streak = worst_streak = 0
    cur_win = cur_loss = 0
    for t in closed:
        if t.pnl > 0:
            cur_win += 1
            cur_loss = 0
        elif t.pnl < 0:
            cur_loss += 1
            cur_win = 0
        else:
            cur_win = cur_loss = 0
        best_streak = max(best_streak, cur_win)
        worst_streak = max(worst_streak, cur_loss)

    start = float(starting_balance)
    return Metrics(
        trades=count,
        wins=len(wins),
        losses=len(losses),
        win_rate=(len(wins) / count * 100.0) if count else 0.0,
        net_eur=net,
        net_pct=(net / start * 100.0) if start else 0.0,
        gross_profit=gross_profit,
        gross_loss=gross_loss,
        profit_factor=profit_factor,
        expectancy_eur=(net / count) if count else 0.0,
        max_drawdown_eur=max_dd_eur,
        max_drawdown_pct=max_dd_pct,
        best_streak=best_streak,
        worst_streak=worst_streak,
        fees_eur=fees,
        buy_hold_eur=buy_hold_eur,
        buy_hold_pct=(buy_hold_eur / start * 100.0) if start else 0.0,
        start_balance=start,
        end_balance=start + net,
    )


def profit_factor_text(value: float | None) -> str:
    if value is None:
        return "–"
    if math.isinf(value):
        return "∞"
    return fmt_number(value, 2)


def overfit_warning(train: Metrics, test: Metrics) -> str:
    """Warnt, wenn der Testabschnitt deutlich schlechter ist als der Trainingsabschnitt."""
    train_pct, test_pct = train.net_pct, test.net_pct
    if train.trades == 0 and test.trades == 0:
        return ""
    pair = f"Training {fmt_number(train_pct, 2, signed=True)} %, Test {fmt_number(test_pct, 2, signed=True)} %"
    if train_pct > 0 and test_pct <= 0:
        return (
            f"Der Testabschnitt ist deutlich schlechter als der Trainingsabschnitt ({pair}): "
            "aus einem Gewinn wurde ein Verlust. Das deutet auf Zufall oder Überanpassung hin."
        )
    if train_pct > 0 and test_pct < 0.5 * train_pct and (train_pct - test_pct) >= 0.10:
        return (
            f"Der Testabschnitt ist deutlich schlechter als der Trainingsabschnitt ({pair}): "
            "weniger als die Hälfte des Trainingsergebnisses. Das deutet auf Zufall oder Überanpassung hin."
        )
    if (train_pct - test_pct) >= 0.50:
        return (
            f"Der Testabschnitt ist deutlich schlechter als der Trainingsabschnitt ({pair}): "
            "mehr als 0,5 Prozentpunkte Unterschied. Das deutet auf Zufall oder Überanpassung hin."
        )
    return ""


# ---------------------------------------------------------------------------- Simulation
def _check_protective_exits(engine: TradingEngine, candle: Candle) -> None:
    """Prüft Stop-Loss und Take-Profit mit Hoch/Tief der Kerze (konservativ: Stop zuerst)."""
    trade = engine.open_trade
    if trade is None:
        return
    account = engine.account
    bid_unit = account.bid(1.0)
    if bid_unit <= 0:
        return
    stop_mid = trade.stop_price / bid_unit
    take_mid = (trade.take_price / bid_unit) if trade.take_price > 0 else None  # 0 = kein festes Ziel
    if candle.open <= stop_mid:
        engine.close_open_position(candle.open, candle.time, "stop_loss")
        return
    if take_mid is not None and candle.open >= take_mid:
        engine.close_open_position(candle.open, candle.time, "take_profit")
        return
    if candle.low <= stop_mid:
        engine.close_open_position(stop_mid, candle.time, "stop_loss")
    elif take_mid is not None and candle.high >= take_mid:
        engine.close_open_position(take_mid, candle.time, "take_profit")


def _eval_indices(start: int, end: int, async_strategy: bool, strategy: Strategy, ai_budget: int | None) -> set[int]:
    """Welche Kerzen werden der Strategie zur Auswertung vorgelegt?

    Regelstrategie: jede Kerze (schnell). Lokale KI: höchstens ``ai_budget`` Prüfungen,
    gleichmäßig über den Abschnitt verteilt (deterministisch, ohne Zukunftsdaten).
    """
    if not async_strategy:
        return set(range(max(start, 1), end))
    budget = int(ai_budget or 0)
    if budget <= 0:
        return set()
    needed = int(getattr(strategy, "needed", 2))
    candidates = [i for i in range(start, end) if i >= max(1, needed)]
    if len(candidates) <= budget:
        return set(candidates)
    picked = [candidates[int((k + 0.5) * len(candidates) / budget)] for k in range(budget)]
    return set(picked)


def simulate_segment(
    candles: list[Candle],
    start: int,
    end: int,
    config: AppConfig,
    symbol: str,
    timeframe: str,
    *,
    slippage_pct: float = 0.0,
    label: str = "",
    kind: str = "",
    strategy_factory=None,
    ai_budget: int | None = None,
    cancel=None,
    progress=None,
) -> SegmentResult:
    """Simuliert die Strategie auf ``candles[start:end]`` mit frischem Papierkonto.

    ``progress`` wird als ``progress(frac, text)`` mit frac 0..1 innerhalb des Abschnitts aufgerufen.
    """
    if not (0 <= start < end <= len(candles)):
        raise BacktestError("Ungültiger Abschnitt")
    step_ms = TIMEFRAME_MS.get(timeframe, 60_000)
    factory = strategy_factory or create_strategy
    strategy = factory(config)
    veto = None
    if getattr(strategy, "ai_veto", False):
        from .lmstudio import LmVeto

        veto = LmVeto(config)
    account = BacktestAccount(config.starting_balance, config.fee_rate_pct, config.spread_pct, slippage_pct)
    engine = TradingEngine(config, account, strategy, RiskManager(config), None, veto=veto)
    engine.last_symbol = symbol
    engine.last_timeframe = timeframe
    is_async = isinstance(strategy, LmStudioStrategy)
    eval_set = _eval_indices(start, end, is_async, strategy, ai_budget)

    checks = 0
    equity: list[tuple[int, float]] = []
    span = max(1, end - start)
    for i in range(start, end):
        if cancel is not None and cancel.is_set():
            raise BacktestCancelled()
        candle = candles[i]
        now = candle.time

        # 1. Offene Position: Stop-Loss / Take-Profit mit dieser Kerze prüfen
        _check_protective_exits(engine, candle)

        # 2. Strategie sieht nur die abgeschlossenen Kerzen davor; Ausführung zur Eröffnung dieser Kerze
        if i in eval_set:
            closed = candles[:i]
            open_price = candle.open
            if is_async:
                engine.evaluate_at(symbol, timeframe, closed, open_price, now)  # startet Hintergrund-Anfrage
                checks += 1
                timeout = float(getattr(strategy.client, "timeout", config.lm_timeout)) + 5.0
                strategy.wait_idle(timeout)
                engine.last_price = open_price
                engine.poll_strategy(now_ms=now)
            else:
                engine.evaluate_at(symbol, timeframe, closed, open_price, now)
            # Eine frisch eröffnete Position kann im selben Kerzenbereich noch Stop/Take treffen
            if engine.open_trade is not None:
                _check_protective_exits(engine, candle)

        engine.last_price = candle.close
        equity.append((now, engine.equity()))
        if progress is not None and (i - start) % 100 == 0:
            progress((i - start + 1) / span, label)

    # 3. Offene Position am Ende zum letzten Schlusskurs schließen (mit Kosten)
    last = candles[end - 1]
    if engine.open_trade is not None:
        engine.close_open_position(last.close, last.time + step_ms, "ende")
        equity[-1] = (last.time, engine.equity())

    # 4. Vergleich: einfach halten (Buy and Hold) über denselben Zeitraum, mit denselben Kosten
    first = candles[start]
    bh_account = BacktestAccount(config.starting_balance, config.fee_rate_pct, config.spread_pct, slippage_pct)
    bh_stake = config.starting_balance / (1.0 + bh_account.fee_rate)
    bh_trade = bh_account.open_long(1, symbol, timeframe, bh_stake, first.open, first.time, 0.0, 0.0)
    buy_hold: list[tuple[int, float]] = []
    for candle in candles[start:end - 1]:
        buy_hold.append((candle.time, bh_account.equity(bh_trade, candle.close)))
    bh_account.close_long(bh_trade, last.close, last.time + step_ms, "ende")
    buy_hold.append((last.time, bh_account.cash))
    buy_hold_eur = bh_account.cash - config.starting_balance

    metrics = compute_metrics(list(engine.trades), [value for _, value in equity], config.starting_balance, buy_hold_eur)
    if progress is not None:
        progress(1.0, label)
    return SegmentResult(
        label=label,
        kind=kind,
        start_ms=first.time,
        end_ms=last.time + step_ms,
        candle_count=end - start,
        metrics=metrics,
        trades=list(engine.trades),
        signals=list(engine.signals),
        equity=equity,
        buy_hold=buy_hold,
        ai_checks=checks,
        starting_balance=config.starting_balance,
    )


def _sanitize(candles: list[Candle]) -> list[Candle]:
    by_time = {c.time: c for c in candles}
    return [by_time[t] for t in sorted(by_time)]


def run_backtest(
    candles: list[Candle],
    config: AppConfig,
    symbol: str,
    timeframe: str,
    *,
    slippage_pct: float = 0.0,
    provider: str = "",
    split: float = DEFAULT_SPLIT,
    folds: int = DEFAULT_FOLDS,
    ai_check_limit: int = DEFAULT_AI_CHECKS,
    strategy_factory=None,
    cancel=None,
    progress=None,
) -> BacktestReport:
    """Führt den vollständigen Backtest durch: Training/Test (70/30) + Walk-Forward.

    ``progress(frac, text)`` wird mit frac 0..1 über den gesamten Lauf aufgerufen.
    ``cancel`` ist ein Event-ähnliches Objekt mit ``is_set()``; bei Abbruch wird
    ``BacktestCancelled`` geworfen.
    """
    t0 = time.monotonic()
    data = _sanitize(list(candles))
    if len(data) < MIN_CANDLES:
        raise BacktestError(
            f"Zu wenig Kerzen für einen Backtest ({len(data)} erhalten, mindestens {MIN_CANDLES} nötig). "
            "Bitte einen längeren Zeitraum wählen."
        )
    step_ms = TIMEFRAME_MS.get(timeframe, 60_000)
    n = len(data)
    split = min(0.9, max(0.5, float(split)))
    split_idx = min(n - 1, max(1, int(round(n * split))))

    plan: list[tuple[str, str, int, int]] = [
        ("train", f"Training ({int(round(split * 100))} %)", 0, split_idx),
        ("test", f"Test ({100 - int(round(split * 100))} %)", split_idx, n),
    ]
    folds = int(folds)
    wf_count = 0
    if folds >= 2 and n >= folds * 20:
        bounds = [int(round(k * n / folds)) for k in range(folds + 1)]
        for k in range(1, folds):
            s, e = bounds[k], bounds[k + 1]
            if e - s >= 10:
                wf_count += 1
                plan.append(("walkforward", f"Walk-Forward {wf_count}", s, e))

    if cancel is not None and cancel.is_set():
        raise BacktestCancelled()

    factory = strategy_factory or create_strategy
    strategy_name = factory(config).name

    is_lm = config.strategy_mode == "lmstudio"
    if is_lm:
        limit = max(1, min(AI_CHECKS_MAX, int(ai_check_limit)))
        seg_count = len(plan)
        budgets: list[int | None] = [
            limit // seg_count + (1 if k < limit % seg_count else 0) for k in range(seg_count)
        ]
    else:
        limit = None
        budgets = [None] * len(plan)

    total_span = sum(e - s for _, _, s, e in plan)
    done_span = 0
    results: list[SegmentResult] = []
    for (kind, label, s, e), budget in zip(plan, budgets):
        if cancel is not None and cancel.is_set():
            raise BacktestCancelled()
        span = e - s

        def seg_progress(frac: float, _label: str, _done: float = done_span, _span: float = span) -> None:
            if progress is not None:
                overall = (_done + min(1.0, max(0.0, frac)) * _span) / max(1, total_span)
                progress(overall, f"Simuliere {_label} …")

        segment = simulate_segment(
            data, s, e, config, symbol, timeframe,
            slippage_pct=slippage_pct, label=label, kind=kind,
            strategy_factory=strategy_factory, ai_budget=budget, cancel=cancel, progress=seg_progress,
        )
        results.append(segment)
        done_span += span

    train = results[0]
    test = results[1]
    walk_forward = [r for r in results if r.kind == "walkforward"]
    ai_checks_total = sum(r.ai_checks for r in results)
    warnings: list[str] = []

    warn = overfit_warning(train.metrics, test.metrics)
    if warn:
        warnings.append(warn)
    total_trades = train.metrics.trades + test.metrics.trades
    if total_trades < 3:
        warnings.append(
            f"Sehr wenige Trades im Backtest ({total_trades} in Training und Test). "
            "Die Kennzahlen sind damit statistisch nicht aussagekräftig."
        )
    if test.metrics.buy_hold_pct > test.metrics.net_pct:
        warnings.append(
            "Einfach halten (Buy and Hold) war im Testabschnitt besser "
            f"({fmt_number(test.metrics.buy_hold_pct, 2, signed=True)} % gegen "
            f"{fmt_number(test.metrics.net_pct, 2, signed=True)} %)."
        )
    if is_lm:
        warnings.append(
            f"Lokale KI: höchstens {limit} Prüfungen je Backtest, davon {ai_checks_total} durchgeführt. "
            "Die KI wird dabei nicht bei jeder Kerze gefragt, sondern gleichmäßig verteilt – "
            "das Ergebnis ist dadurch gröber und kann einige Minuten dauern."
        )

    from .costs import cost_info

    ci = cost_info(config, slippage_pct)
    return BacktestReport(
        symbol=symbol,
        timeframe=timeframe,
        strategy_name=strategy_name,
        strategy_mode=config.strategy_mode,
        provider=provider,
        slippage_pct=float(slippage_pct),
        stake_eur=config.stake_eur,
        start_ms=data[0].time,
        end_ms=data[-1].time + step_ms,
        candle_count=n,
        train=train,
        test=test,
        walk_forward=walk_forward,
        warnings=warnings,
        variants_tested=1,
        segments_tested=len(results),
        ai_checks_total=ai_checks_total,
        ai_check_limit=limit,
        split_ratio=split,
        folds=wf_count + 1 if wf_count else 0,
        duration_seconds=time.monotonic() - t0,
        cost_roundtrip_pct=ci.roundtrip_pct,
        cost_share_stop_pct=ci.cost_share_of_stop_pct,
        breakeven_win_rate_pct=ci.breakeven_win_rate_pct,
        cost_warnings=ci.warnings,
    )


# ---------------------------------------------------------------------------- Live-Gate
def backtest_signature(config: AppConfig) -> str:
    """Signatur der Einstellungen, die für den Live-Modus gelten.

    Ein bestandener Backtest gilt nur, solange diese Einstellungen unverändert sind
    (Strategie, Symbol, Zeitrahmen, Kosten, Risiko-Limits, KI-Einstellungen).
    """
    payload = {
        "v": 2,
        "strategy_mode": config.strategy_mode,
        "ai_veto": bool(config.ai_veto),
        "trade_filters": bool(config.trade_filters),
        "avoid_thin_hours": bool(config.avoid_thin_hours),
        "loss_streak_pause": int(config.loss_streak_pause),
        "max_spread_pct": round(float(config.max_spread_pct), 6),
        "min_atr_pct": round(float(config.min_atr_pct), 6),
        "lm_base_url": config.lm_base_url,
        "lm_model": config.lm_model,
        "lm_min_confidence": round(float(config.lm_min_confidence), 4),
        "symbol": config.symbol,
        "timeframe": config.timeframe,
        "fee_rate_pct": round(float(config.fee_rate_pct), 6),
        "spread_pct": round(float(config.spread_pct), 6),
        "stake_eur": round(float(config.stake_eur), 6),
        "stop_loss_pct": round(float(config.stop_loss_pct), 6),
        "take_profit_pct": round(float(config.take_profit_pct), 6),
        "max_daily_loss_eur": round(float(config.max_daily_loss_eur), 6),
        "max_trades_per_hour": int(config.max_trades_per_hour),
        "max_trades_per_day": int(config.max_trades_per_day),
    }
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:20]


@dataclass(frozen=True)
class BacktestCheck:
    """Ergebnis der Live-Gate-Prüfung eines Backtests."""

    passed: bool
    reasons: tuple[str, ...] = ()


_LM_NOTE_PREFIX = "Lokale KI:"


def evaluate_backtest_pass(report: BacktestReport) -> BacktestCheck:
    """Prüft, ob ein Backtest für das Live-Gate bestanden ist.

    Bedingungen: Testabschnitt nach Kosten positiv, nicht schlechter als Buy and Hold,
    und kein Warnhinweis (Überanpassung, zu wenige Trades, Buy and Hold besser).
    Der reine Hinweis zur lokalen KI (Aufruflimit) zählt nicht als Warnung.
    """
    test = report.test.metrics
    reasons: list[str] = []
    if test.trades < 1:
        reasons.append("Der Testabschnitt hat keine Trades.")
    if test.net_eur <= 0:
        reasons.append(
            f"Der Testabschnitt ist nach Kosten nicht positiv ({fmt_number(test.net_pct, 2, signed=True)} %)."
        )
    if test.net_pct < test.buy_hold_pct:
        reasons.append(
            "Der Testabschnitt ist schlechter als Buy and Hold "
            f"({fmt_number(test.net_pct, 2, signed=True)} % gegen {fmt_number(test.buy_hold_pct, 2, signed=True)} %)."
        )
    for warning in report.warnings:
        if str(warning).startswith(_LM_NOTE_PREFIX):
            continue
        reasons.append(f"Warnhinweis: {warning}")
    return BacktestCheck(passed=not reasons, reasons=tuple(reasons))
