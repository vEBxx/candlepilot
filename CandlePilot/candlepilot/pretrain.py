"""KI-Vortraining mit alten Kerzen (nur Testmodus, kein Echtgeld, keine Börsenaufrufe).

Ablauf: Die KI sieht nur Kerzen bis Zeitpunkt T (keine Zukunft) und sagt die nächste Bewegung
über ``horizon`` Kerzen voraus: ``up``, ``down`` oder ``sideways`` mit Konfidenz und kurzer
Begründung. Danach wird mit dem tatsächlichen Verlauf verglichen. Fehler werden gezählt und in
Lektionen übersetzt (z. B. „Bei niedrigem ATR lagen die Prognosen oft falsch“).

Fortschritt wird nach jeder Prognose gespeichert (``pretrain.json``) – ein Abbruch verliert
nichts, ein Neustart macht an der letzten Stelle weiter. Die Trefferquote wird ehrlich gegen
Zufall (33,3 % bei drei Richtungen) und die Mehrheitsrichtung im Testzeitraum gestellt.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from .config import AppConfig, _atomic_write_json
from .filters import trend_ema_state
from .indicators import atr_pct
from .learning import Journal, JournalEntry
from .lmstudio import LmStudioError, _extract_json, build_market_context
from .models import Candle
from .strategy import StrategyContext

PRETRAIN_SYSTEM_PROMPT = (
    "Du bist ein vorsichtiger Prognose-Assistent in einer Paper-Trading-App. Du siehst nur "
    "abgeschlossene Kerzen bis jetzt – keine Zukunft. Sage die nächste Bewegung über die angegebene "
    "Anzahl Kerzen voraus: \"up\" (steigt), \"down\" (fällt) oder \"sideways\" (Seitwärts). "
    "Antworte ausschließlich mit einem einzigen JSON-Objekt, ohne Markdown und ohne Text davor oder danach: "
    '{"direction": "up" oder "down" oder "sideways", "confidence": Zahl zwischen 0 und 1, '
    '"reason": "kurze Begründung in einfachem Deutsch"}. '
    "Bei Unsicherheit: niedrige Konfidenz. Erfinde keine Zahlen und keine Nachrichten. "
    "Denke daran: Kosten und Spread fressen kleine Bewegungen auf; ein LLM ist kein verlässlicher "
    "Prognose-Apparat – sei ehrlich unsicher."
)
DIRECTIONS = ("up", "down", "sideways")
DIRECTION_LABELS = {"up": "hoch", "down": "runter", "sideways": "seitwärts"}
DEFAULT_HORIZON = 4
DEFAULT_SIDEWAYS_PCT = 0.5
DEFAULT_LOW_ATR_PCT = 0.5
MIN_CONTEXT = 60


def parse_forecast(text: str) -> tuple[str, float, str]:
    """Prüft die Prognose-Antwort streng: direction (up/down/sideways), confidence 0..1, reason."""
    try:
        data = _extract_json(text)
    except Exception:
        raise ValueError("Antwort enthält kein gültiges JSON.") from None
    if not isinstance(data, dict):
        raise ValueError("Antwort ist kein JSON-Objekt.")
    direction = str(data.get("direction") or "").strip().lower()
    if direction not in DIRECTIONS:
        raise ValueError("Feld „direction“ fehlt oder ist nicht up, down oder sideways.")
    conf_raw = data.get("confidence")
    if isinstance(conf_raw, bool) or not isinstance(conf_raw, (int, float)):
        raise ValueError("Feld „confidence“ fehlt oder ist keine Zahl.")
    confidence = float(conf_raw)
    if not (0.0 <= confidence <= 1.0):
        raise ValueError("Feld „confidence“ muss zwischen 0 und 1 liegen.")
    reason = " ".join(str(data.get("reason") or "").split())[:300]
    if not reason:
        raise ValueError("Feld „reason“ fehlt oder ist leer.")
    return direction, confidence, reason


def new_state(symbol: str, timeframe: str, horizon: int, model: str = "") -> dict:
    return {
        "version": 1,
        "symbol": symbol,
        "timeframe": timeframe,
        "horizon": int(horizon),
        "model": model,
        "start": 0,
        "cursor": 0,
        "total": 0,
        "predictions": 0,
        "correct": 0,
        "wrong": 0,
        "invalid": 0,
        "actual_up": 0,
        "actual_down": 0,
        "actual_sideways": 0,
        "buy_hold_up": 0,
        "buy_hold_total": 0,
        "by_regime": {
            "low_atr": {"n": 0, "correct": 0},
            "high_atr": {"n": 0, "correct": 0},
            "falling_trend": {"n": 0, "correct": 0, "predicted_up": 0},
            "rising_trend": {"n": 0, "correct": 0, "predicted_up": 0},
            "high_confidence": {"n": 0, "correct": 0},
        },
        "lessons": [],
        "done": False,
        "started_ms": int(time.time() * 1000),
        "updated_ms": int(time.time() * 1000),
    }


def load_state(path: Path) -> dict | None:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and data.get("version") == 1:
            return data
    except (OSError, ValueError):
        pass
    return None


def stats_summary(state: dict) -> dict:
    """Ehrliche Kennzahlen für Anzeige und Bericht."""
    predictions = int(state.get("predictions", 0))
    correct = int(state.get("correct", 0))
    hit = (correct / predictions * 100.0) if predictions else 0.0
    actual_total = int(state.get("actual_up", 0)) + int(state.get("actual_down", 0)) + int(state.get("actual_sideways", 0))
    majority = 0.0
    if actual_total:
        majority = max(int(state.get("actual_up", 0)), int(state.get("actual_down", 0)), int(state.get("actual_sideways", 0))) / actual_total * 100.0
    bh_total = int(state.get("buy_hold_total", 0))
    bh_up = (int(state.get("buy_hold_up", 0)) / bh_total * 100.0) if bh_total else 0.0
    return {
        "predictions": predictions,
        "correct": correct,
        "wrong": int(state.get("wrong", 0)),
        "invalid": int(state.get("invalid", 0)),
        "hit_rate_pct": hit,
        "random_pct": 100.0 / 3.0,
        "majority_pct": majority,
        "buy_hold_up_pct": bh_up,
        "cursor": int(state.get("cursor", 0)),
        "done": max(0, int(state.get("cursor", 0)) - int(state.get("start", 0))),
        "total": int(state.get("total", 0)),
        "completed": bool(state.get("done", False)),
        "lessons": list(state.get("lessons", [])),
        "by_regime": dict(state.get("by_regime", {})),
    }


def pretrain_lessons(state: dict) -> list[str]:
    """Übersetzt die Fehler des Vortrainings in kurze, ehrliche Lektionen."""
    lessons: list[str] = []
    predictions = int(state.get("predictions", 0))
    correct = int(state.get("correct", 0))
    if predictions < 3:
        return lessons
    hit = correct / predictions * 100.0
    summary = stats_summary(state)
    lessons.append(
        f"Vortraining: {hit:.0f} % Trefferquote bei {predictions} Prognosen "
        f"(Zufall bei 3 Richtungen: 33,3 %, Mehrheitsrichtung im Zeitraum: {summary['majority_pct']:.0f} %)."
    )
    regimes = state.get("by_regime", {})
    low = regimes.get("low_atr", {})
    if int(low.get("n", 0)) >= 3:
        rate = int(low.get("correct", 0)) / int(low["n"]) * 100.0
        if rate < 45.0:
            lessons.append(
                f"Bei niedrigem ATR lagen die Prognosen oft falsch (nur {rate:.0f} % von {int(low['n'])} richtig)."
            )
    falling = regimes.get("falling_trend", {})
    if int(falling.get("n", 0)) >= 3:
        rate = int(falling.get("correct", 0)) / int(falling["n"]) * 100.0
        up_share = int(falling.get("predicted_up", 0)) / int(falling["n"]) * 100.0
        if rate < 45.0 or up_share >= 50.0:
            lessons.append(
                f"In fallenden Trends (unter EMA 200) waren die Prognosen zu optimistisch: nur {rate:.0f} % "
                f"richtig, in {up_share:.0f} % der Fälle „hoch“ vorhergesagt."
            )
    high = regimes.get("high_confidence", {})
    if int(high.get("n", 0)) >= 3:
        rate = int(high.get("correct", 0)) / int(high["n"]) * 100.0
        if rate < 50.0:
            lessons.append(
                f"Bei hoher Konfidenz (≥ 0,7) lagen nur {rate:.0f} % richtig ({int(high['n'])} Fälle) – "
                "die Konfidenz der KI ist kein verlässliches Maß."
            )
    return lessons


class Pretrainer:
    """Führt das KI-Vortraining auf alten Kerzen aus (fortsetzbar, abbrechbar)."""

    def __init__(
        self,
        candles: list[Candle],
        config: AppConfig,
        client,
        state_path: Path,
        journal: Journal | None = None,
        *,
        symbol: str = "",
        timeframe: str = "",
        horizon: int = DEFAULT_HORIZON,
        sideways_pct: float = DEFAULT_SIDEWAYS_PCT,
        low_atr_pct: float = DEFAULT_LOW_ATR_PCT,
        min_context: int = MIN_CONTEXT,
        progress=None,
        cancel=None,
    ) -> None:
        self.candles = list(candles)
        self.config = config
        self.client = client
        self.state_path = Path(state_path)
        self.journal = journal
        self.symbol = symbol or config.symbol
        self.timeframe = timeframe or config.timeframe
        self.horizon = max(1, int(horizon))
        self.sideways_pct = max(0.0, float(sideways_pct))
        self.low_atr_pct = max(0.0, float(low_atr_pct))
        self.min_context = max(20, int(min_context))
        self.progress = progress
        self.cancel = cancel
        self.model = str(getattr(client, "model", "") or config.lm_model or "erstes geladenes Modell")

    def _index_range(self) -> tuple[int, int]:
        start = self.min_context
        end = len(self.candles) - self.horizon  # exklusiv; actual = Kerze i-1+horizon
        return start, max(start, end)

    def _load_or_new(self) -> dict:
        state = load_state(self.state_path)
        if state is None or state.get("symbol") != self.symbol or state.get("timeframe") != self.timeframe \
                or int(state.get("horizon", 0)) != self.horizon:
            state = new_state(self.symbol, self.timeframe, self.horizon, self.model)
        start, end = self._index_range()
        state["start"] = start
        state["total"] = max(0, end - start)
        if int(state.get("cursor", 0)) < start:
            state["cursor"] = start
        return state

    def _save(self, state: dict) -> None:
        state["updated_ms"] = int(time.time() * 1000)
        try:
            _atomic_write_json(self.state_path, state)
        except OSError:
            pass

    def _prompt(self, index: int) -> str:
        closed = self.candles[:index]
        last = closed[-1]
        ctx = StrategyContext(symbol=self.symbol, timeframe=self.timeframe, last_price=last.close)
        context_text = build_market_context(
            closed, self.symbol, self.timeframe, self.config, context=ctx, candles_in_prompt=6
        )
        return (
            context_text
            + f"\n\nAktives Modell: {self.model}\n"
            + f"Prognose: Wohin bewegt sich der Kurs in den nächsten {self.horizon} Kerzen? "
            + f"Antworte nur mit dem JSON-Objekt {{\"direction\": \"up\"|\"down\"|\"sideways\", "
            + f"\"confidence\": 0..1, \"reason\": \"...\"}}. Seitwärts gilt bei weniger als "
            + f"{self.sideways_pct:g} % Bewegung."
        )

    def run(self, max_predictions: int | None = None, resume: bool = True) -> dict:
        """Startet bzw. setzt das Vortraining fort. Liefert die ehrlichen Kennzahlen."""
        state = self._load_or_new() if resume else new_state(self.symbol, self.timeframe, self.horizon, self.model)
        start, end = self._index_range()
        state["start"] = start
        state["total"] = max(0, end - start)
        if not resume or int(state.get("cursor", start)) < start:
            state["cursor"] = start
        state["done"] = False
        self._save(state)
        done_now = 0
        cursor = int(state["cursor"])
        for i in range(cursor, end):
            if self.cancel is not None and self.cancel.is_set():
                break
            if max_predictions is not None and done_now >= int(max_predictions):
                break
            base = float(self.candles[i - 1].close)
            actual_close = float(self.candles[i - 1 + self.horizon].close)
            chg_pct = ((actual_close - base) / base * 100.0) if base > 0 else 0.0
            if chg_pct > self.sideways_pct:
                actual_dir = "up"
            elif chg_pct < -self.sideways_pct:
                actual_dir = "down"
            else:
                actual_dir = "sideways"
            closed = self.candles[:i]
            atr_value = atr_pct(closed, 14)
            _ema200, below = trend_ema_state(closed)
            trend = "fallend" if below is True else ("steigend" if below is False else "unbekannt")
            state["actual_" + actual_dir] = int(state.get("actual_" + actual_dir, 0)) + 1
            state["buy_hold_total"] = int(state.get("buy_hold_total", 0)) + 1
            if actual_dir == "up":
                state["buy_hold_up"] = int(state.get("buy_hold_up", 0)) + 1

            direction = ""
            confidence: float | None = None
            reason = ""
            outcome = "invalid"
            try:
                reply = self.client.chat(
                    [
                        {"role": "system", "content": PRETRAIN_SYSTEM_PROMPT},
                        {"role": "user", "content": self._prompt(i)},
                    ],
                    temperature=0.0,
                    max_tokens=120,
                )
                direction, confidence, reason = parse_forecast(reply)
            except (LmStudioError, ValueError, TypeError, KeyError) as exc:
                state["invalid"] = int(state.get("invalid", 0)) + 1
                reason = f"ungültige Antwort: {exc}"
            except Exception as exc:  # Absturzschutz: Vortraining bricht nicht ab
                state["invalid"] = int(state.get("invalid", 0)) + 1
                reason = f"unerwarteter Fehler: {exc}"

            if direction:
                state["predictions"] = int(state.get("predictions", 0)) + 1
                correct = direction == actual_dir
                outcome = "correct" if correct else "wrong"
                if correct:
                    state["correct"] = int(state.get("correct", 0)) + 1
                else:
                    state["wrong"] = int(state.get("wrong", 0)) + 1
                regimes = state.setdefault("by_regime", {})
                low = regimes.setdefault("low_atr", {"n": 0, "correct": 0})
                high = regimes.setdefault("high_atr", {"n": 0, "correct": 0})
                bucket = low if (atr_value is not None and atr_value < self.low_atr_pct) else high
                bucket["n"] = int(bucket.get("n", 0)) + 1
                if correct:
                    bucket["correct"] = int(bucket.get("correct", 0)) + 1
                if below is True:
                    key = "falling_trend"
                elif below is False:
                    key = "rising_trend"
                else:
                    key = ""
                if key:
                    reg = regimes.setdefault(key, {"n": 0, "correct": 0, "predicted_up": 0})
                    reg["n"] = int(reg.get("n", 0)) + 1
                    if correct:
                        reg["correct"] = int(reg.get("correct", 0)) + 1
                    if direction == "up":
                        reg["predicted_up"] = int(reg.get("predicted_up", 0)) + 1
                if confidence is not None and confidence >= 0.7:
                    hc = regimes.setdefault("high_confidence", {"n": 0, "correct": 0})
                    hc["n"] = int(hc.get("n", 0)) + 1
                    if correct:
                        hc["correct"] = int(hc.get("correct", 0)) + 1

            if self.journal is not None:
                self.journal.add(
                    JournalEntry(
                        time_ms=int(self.candles[i - 1].time),
                        mode="test",
                        kind="prediction",
                        strategy="KI-Vortraining",
                        symbol=self.symbol,
                        timeframe=self.timeframe,
                        action=direction,
                        reason=reason,
                        outcome=outcome,
                        result_pct=round(chg_pct, 4),
                        confidence=confidence,
                        context={
                            "actual": actual_dir,
                            "atr_pct": round(atr_value, 3) if atr_value is not None else None,
                            "trend": trend,
                            "horizon": self.horizon,
                            "model": self.model,
                        },
                        note=f"Prognose {DIRECTION_LABELS.get(direction, '?')} vs. tatsächlich {DIRECTION_LABELS.get(actual_dir, '?')} ({chg_pct:+.2f} %)",
                    )
                )
            state["cursor"] = i + 1
            done_now += 1
            self._save(state)
            if self.progress is not None:
                try:
                    self.progress(int(state["cursor"]) - start, int(state["total"]), stats_summary(state))
                except Exception:
                    pass

        state["done"] = int(state.get("cursor", 0)) >= end
        lessons = pretrain_lessons(state)
        state["lessons"] = lessons
        self._save(state)
        if self.journal is not None and done_now > 0:
            existing = {str(e.get("note") or "") for e in self.journal.read() if e.get("kind") == "pretrain_lesson"}
            for lesson in lessons:
                if lesson not in existing:
                    self.journal.add(
                        JournalEntry(
                            mode="test",
                            kind="pretrain_lesson",
                            strategy="KI-Vortraining",
                            symbol=self.symbol,
                            timeframe=self.timeframe,
                            reason=lesson,
                            note=lesson,
                            outcome="info",
                        )
                    )
        return stats_summary(state)
