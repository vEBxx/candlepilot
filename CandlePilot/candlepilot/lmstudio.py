"""Lokale KI-Strategie über LM Studio (OpenAI-kompatibler Server, nur Standardbibliothek).

Bausteine:
- ``LmStudioClient``: HTTP-Aufrufe an ``/models`` und ``/chat/completions`` (urllib, kein Proxy).
- ``parse_decision``: liest die JSON-Antwort der KI (BUY / SELL / HOLD, Konfidenz, Begründung).
- ``build_market_context`` / ``build_messages``: kompakter, ehrlicher Marktkontext nur aus
  abgeschlossenen Kerzen, Indikatoren, offener Position und Risiko-Lage.
- ``LmStudioStrategy``: Strategie-Schnittstelle ``on_candles`` / ``explain``. Die Anfrage läuft
  in einem eigenen Thread; die Antwort ist nur ein Signal. Alle Risiko-Regeln prüft die Engine.
"""

from __future__ import annotations

import http.client
import json
import math
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from .config import AppConfig
from .filters import trend_ema_state
from .indicators import atr_pct, ema, macd, rsi
from .learning import build_system_prompt
from .models import Candle, Signal, Trade
from .strategy import Strategy, StrategyContext, StrategyInsight

DEFAULT_BASE_URL = "http://127.0.0.1:1234/v1"
LM_STUDIO_HINT = (
    "LM Studio öffnen, ein Modell laden und den lokalen Server einschalten "
    "(Reiter „Developer“ → „Start Server“, Port 1234)."
)
MIN_CONTEXT_CANDLES = 35  # genug für EMA 21, RSI 14 und MACD (26 + 9)
ACTION_MAP = {"BUY": "buy", "SELL": "sell", "HOLD": "hold"}
ACTION_LABELS = {"buy": "KAUF", "sell": "VERKAUF", "hold": "HOLD"}
TIMEFRAME_LABELS = {"1m": "1 Minute", "5m": "5 Minuten", "1h": "1 Stunde", "4h": "4 Stunden"}

SYSTEM_PROMPT = (
    "Du bist ein vorsichtiger Analyse-Assistent in einer Paper-Trading-App. Es wird nur mit Spielgeld "
    "gehandelt, du gibst nur ein Signal und keine Order auf. "
    "Antworte ausschließlich mit einem einzigen JSON-Objekt, ohne Markdown und ohne Text davor oder danach. "
    'Format: {"action": "BUY" oder "SELL" oder "HOLD", "confidence": Zahl zwischen 0 und 1, '
    '"reason": "kurze Begründung in einfachem Deutsch"}. '
    "Regeln: BUY nur bei klarer Kaufgelegenheit, SELL nur zum Schließen einer offenen Long-Position, "
    "sonst HOLD. Bei Unsicherheit oder unklarer Lage: HOLD mit niedriger Konfidenz. "
    "Erfinde keine Zahlen, keine Nachrichten und keine Kurse. Nutze nur die gelieferten Daten. "
    "Die Begründung ist ein bis zwei einfache Sätze in Deutsch, ohne Fachjargon."
)
RETRY_PROMPT = (
    "Deine letzte Antwort war kein gültiges JSON. Antworte jetzt nur mit dem JSON-Objekt "
    '{"action": "BUY" | "SELL" | "HOLD", "confidence": 0..1, "reason": "..."} und ohne anderen Text.'
)


class LmStudioError(Exception):
    """Fehler bei der Verbindung zu LM Studio. ``kind`` beschreibt die Art."""

    def __init__(self, message: str, kind: str = "error") -> None:
        super().__init__(message)
        self.message = message
        self.kind = kind


class InvalidAiResponse(Exception):
    """Die Antwort der KI ist kein gültiges Entscheidungs-JSON."""


@dataclass(frozen=True)
class AiDecision:
    action: str        # "buy" | "sell" | "hold"
    confidence: float  # 0.0 .. 1.0
    reason: str        # Begründung in einfachem Deutsch
    raw: str = ""


@dataclass(frozen=True)
class ConnectionResult:
    ok: bool
    message: str
    model: str = ""
    models: tuple[str, ...] = ()


def normalize_base_url(url: str | None) -> str:
    """Ergänzt http:// und /v1, entfernt Schrägstrich am Ende."""
    value = (url or "").strip().rstrip("/")
    if not value:
        return DEFAULT_BASE_URL
    if not re.match(r"^https?://", value, re.IGNORECASE):
        value = "http://" + value
    if not re.search(r"/v\d+$", value):
        value += "/v1"
    return value


def _extract_json(text: str):
    """Holt das JSON-Objekt aus der Antwort (auch aus ```json ... ``` oder mit Text davor/danach)."""
    if not isinstance(text, str):
        raise InvalidAiResponse("Antwort ist kein Text.")
    value = text.strip()
    if value.startswith("```"):
        value = value.strip("`")
        if value[:4].lower() == "json":
            value = value[4:]
        value = value.strip()
    try:
        return json.loads(value)
    except ValueError:
        pass
    start = value.find("{")
    end = value.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(value[start:end + 1])
        except ValueError:
            pass
    raise InvalidAiResponse("Antwort enthält kein gültiges JSON.")


def parse_decision(text: str) -> AiDecision:
    """Prüft die KI-Antwort streng: nur action (BUY/SELL/HOLD), confidence (0..1), reason (Text)."""
    data = _extract_json(text)
    if not isinstance(data, dict):
        raise InvalidAiResponse("Antwort ist kein JSON-Objekt.")
    action_raw = data.get("action")
    if not isinstance(action_raw, str) or action_raw.strip().upper() not in ACTION_MAP:
        raise InvalidAiResponse("Feld „action“ fehlt oder ist nicht BUY, SELL oder HOLD.")
    action = ACTION_MAP[action_raw.strip().upper()]
    confidence_raw = data.get("confidence")
    if isinstance(confidence_raw, bool) or not isinstance(confidence_raw, (int, float)):
        raise InvalidAiResponse("Feld „confidence“ fehlt oder ist keine Zahl.")
    confidence = float(confidence_raw)
    if not math.isfinite(confidence) or confidence < 0.0 or confidence > 1.0:
        raise InvalidAiResponse("Feld „confidence“ muss zwischen 0 und 1 liegen.")
    reason_raw = data.get("reason")
    if not isinstance(reason_raw, str) or not reason_raw.strip():
        raise InvalidAiResponse("Feld „reason“ fehlt oder ist leer.")
    reason = " ".join(reason_raw.split())
    if len(reason) > 400:
        reason = reason[:397].rstrip() + "…"
    return AiDecision(action=action, confidence=confidence, reason=reason, raw=text)


def _num(value: float, decimals: int = 2) -> str:
    text = f"{value:.{decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _utc(ts_ms: int) -> str:
    return time.strftime("%d.%m.%Y %H:%M", time.gmtime(ts_ms / 1000.0))


def build_market_context(
    candles: list[Candle],
    symbol: str,
    timeframe: str,
    config: AppConfig,
    context: StrategyContext | None = None,
    candles_in_prompt: int = 12,
) -> str:
    """Komakter Text für die KI. ``candles`` sind ausschließlich abgeschlossene Kerzen (keine Zukunft)."""
    ctx = context or StrategyContext(symbol=symbol, timeframe=timeframe)
    closes = [c.close for c in candles]
    ef = ema(closes, config.ema_fast)
    es = ema(closes, config.ema_slow)
    et = ema(closes, config.ema_trend)
    rv = rsi(closes, config.rsi_period)
    macd_line, signal_line, hist = macd(closes, 12, 26, 9)
    i = len(closes) - 1

    def last(series: list[float | None]) -> float | None:
        for value in reversed(series):
            if value is not None:
                return value
        return None

    def fmt_val(value: float | None, decimals: int = 2) -> str:
        return _num(value, decimals) if value is not None else "nicht verfügbar"

    lines: list[str] = [
        f"Symbol: {symbol}",
        f"Zeitrahmen: {TIMEFRAME_LABELS.get(timeframe, timeframe)} ({timeframe})",
        f"Daten: {len(candles)} abgeschlossene Kerzen, letzte abgeschlossene Kerze um {_utc(candles[-1].time)} UTC",
        f"Schlusskurs der letzten abgeschlossenen Kerze: {fmt_val(closes[-1])}",
    ]
    gap = None
    if ef[i] is not None and es[i] is not None:
        gap = ef[i] - es[i]
        gap_pct = gap / es[i] * 100.0 if es[i] else 0.0
        lines.append(
            f"EMA {config.ema_fast}: {fmt_val(ef[i])} · EMA {config.ema_slow}: {fmt_val(es[i])} · "
            f"EMA {config.ema_trend}: {fmt_val(et[i])}"
        )
        lines.append(
            f"Abstand EMA {config.ema_fast} zu EMA {config.ema_slow}: {_num(gap, 4)} "
            f"({'+' if gap_pct >= 0 else ''}{_num(gap_pct, 3)} %)"
        )
    else:
        lines.append(f"EMA {config.ema_fast} / EMA {config.ema_slow} / EMA {config.ema_trend}: nicht verfügbar")
    lines.append(f"RSI {config.rsi_period}: {fmt_val(rv[i], 2)}")
    lines.append(
        f"MACD (12, 26, 9): Linie {fmt_val(last(macd_line), 4)} · Signal {fmt_val(last(signal_line), 4)} · "
        f"Histogramm {fmt_val(last(hist), 4)}"
    )
    atr_value = atr_pct(candles, 14)
    lines.append(
        f"ATR(14): {fmt_val(atr_value, 3)} ({fmt_val(atr_value, 2)} % des Kurses)"
        if atr_value is not None else "ATR(14): nicht verfügbar (zu wenige Kerzen)"
    )
    lines.append(
        f"Spread: {_num(config.spread_pct, 3)} % · Gebühr je Seite: {_num(config.fee_rate_pct, 3)} % · "
        f"Kosten hin und zurück: {_num(2 * config.fee_rate_pct + config.spread_pct, 3)} %"
    )
    ema200, below = trend_ema_state(candles)
    if ema200 is not None and below is not None:
        dist = (closes[-1] - ema200) / ema200 * 100.0 if ema200 else 0.0
        lines.append(
            f"EMA 200: {fmt_val(ema200)} · Kurs {'darunter (Abwärtstrend)' if below else 'darüber (Aufwärtstrend)'} "
            f"({'+' if dist >= 0 else ''}{_num(dist, 2)} % Abstand)"
        )
    else:
        lines.append("EMA 200: nicht verfügbar (weniger als 201 Kerzen) – Trend unklar")
    lines.append(f"Uhrzeit: {_utc(int(candles[-1].time))} UTC")
    lines.append(f"Aktives Modell: {ctx.model or config.lm_model or 'erstes geladenes Modell'}")
    recent_results = list(ctx.recent_results)[-5:]
    lines.append(
        "Letzte 5 Trade-Ergebnisse: " + (" · ".join(recent_results) if recent_results else "keine (noch keine abgeschlossenen Trades)")
    )
    lines.append(
        "Geplante Signale der Regelstrategie: " + (ctx.rule_signal or "keine (kein Signal)")
    )
    recent = candles[-max(1, int(candles_in_prompt)):]
    lines.append(
        f"Letzte {len(recent)} abgeschlossene Kerzen (Zeit UTC | Eröffnung | Hoch | Tief | Schluss | Volumen):"
    )
    for candle in recent:
        lines.append(
            f"  {time.strftime('%d.%m. %H:%M', time.gmtime(candle.time / 1000.0))} | "
            f"{_num(candle.open)} | {_num(candle.high)} | {_num(candle.low)} | {_num(candle.close)} | "
            f"{_num(candle.volume, 3)}"
        )

    lines.append("")
    position: Trade | None = ctx.position
    if position is not None:
        price = ctx.last_price if ctx.last_price is not None else closes[-1]
        mid = price * (1.0 - config.spread_pct / 200.0)
        pnl = (mid - position.entry_price) * position.quantity - position.entry_fee - mid * position.quantity * config.fee_rate_pct / 100.0
        pct = pnl / position.stake_eur * 100.0 if position.stake_eur else 0.0
        lines.append(
            f"Offene Position: Long {position.symbol}, Einsatz {_num(position.stake_eur)} €, "
            f"Einstieg {_num(position.entry_price)}, aktueller Kurs {_num(price)}, "
            f"unrealisiert {'+' if pnl >= 0 else ''}{_num(pnl, 4)} € ({'+' if pct >= 0 else ''}{_num(pct, 2)} %), "
            f"Stop-Loss {_num(position.stop_price)}, Take-Profit {_num(position.take_price)}"
        )
    else:
        lines.append("Offene Position: Keine")

    risk_bits: list[str] = []
    if ctx.halted:
        risk_bits.append("NOT-AUS aktiv – Handel gestoppt")
    elif ctx.pause_reason:
        risk_bits.append(f"Handel pausiert: {ctx.pause_reason}")
    else:
        risk_bits.append("Handel aktiv")
    risk_bits.append(f"{ctx.trades_today} von {config.max_trades_per_day} Trades heute")
    risk_bits.append(f"{ctx.trades_last_hour} von {config.max_trades_per_hour} in der letzten Stunde")
    risk_bits.append(
        f"Tagesergebnis {'+' if ctx.daily_pnl >= 0 else ''}{_num(ctx.daily_pnl, 4)} € "
        f"(Grenze -{_num(config.max_daily_loss_eur)} €)"
    )
    lines.append("Risiko-Lage: " + " · ".join(risk_bits))
    lines.append(
        f"Regeln der App: Einsatz {_num(config.stake_eur)} € pro Trade · Stop-Loss {_num(config.stop_loss_pct)} % · "
        f"Take-Profit {_num(config.take_profit_pct)} % · höchstens eine Position, nur Long, kein Nachkaufen. "
        "Die App prüft alle Risiko-Regeln selbst; deine Antwort ist nur ein Signal."
    )
    lines.append("")
    lines.append("Entscheide nur anhand dieser Daten: BUY (Long eröffnen), SELL (offene Long-Position schließen) oder HOLD.")
    return "\n".join(lines)


def build_messages(
    candles: list[Candle],
    symbol: str,
    timeframe: str,
    config: AppConfig,
    context: StrategyContext | None = None,
    candles_in_prompt: int = 12,
    lessons: list[str] | None = None,
) -> list[dict]:
    """Chat-Nachrichten (System mit Grundwissen/Prüfschritt/Lektionen + Marktkontext) für LM Studio."""
    user_content = build_market_context(
        candles, symbol, timeframe, config, context=context, candles_in_prompt=candles_in_prompt
    ) + "\n\nAntworte jetzt nur mit dem JSON-Objekt."
    return [
        {"role": "system", "content": build_system_prompt(SYSTEM_PROMPT, lessons)},
        {"role": "user", "content": user_content},
    ]


class LmStudioClient:
    """Minimaler Client für den OpenAI-kompatiblen Server von LM Studio."""

    def __init__(self, base_url: str = DEFAULT_BASE_URL, model: str = "", timeout: float = 20.0) -> None:
        self.base_url = normalize_base_url(base_url)
        self.model = (model or "").strip()
        self.timeout = max(0.5, float(timeout))
        # Kein System-Proxy: LM Studio läuft lokal auf demselben PC.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    # ------------------------------------------------------------------ HTTP
    def _unreachable_error(self, kind: str) -> LmStudioError:
        """Einheitliche Meldung für Timeout und Verbindungsfehler (gleicher Text auf jedem System)."""
        return LmStudioError(
            f"LM Studio ist nicht erreichbar oder Zeitüberschreitung (keine Antwort nach {self.timeout:g} s). "
            f"Läuft der Server und ist das Modell geladen? {LM_STUDIO_HINT}",
            kind=kind,
        )

    def _request_json(self, method: str, path: str, payload: dict | None = None):
        url = self.base_url + path
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                body = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            try:
                exc.close()
            except Exception:
                pass
            raise LmStudioError(
                f"LM Studio antwortet mit HTTP-Fehler {exc.code}. Stimmen Adresse ({self.base_url}) und Modellname?",
                kind="http",
            ) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise self._unreachable_error("timeout") from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise self._unreachable_error("timeout") from exc
            raise self._unreachable_error("connection") from exc
        except (http.client.InvalidURL, ValueError) as exc:
            raise LmStudioError(
                f"Die LM-Studio-Adresse ist ungültig ({self.base_url}). Bitte z. B. http://127.0.0.1:1234/v1 eintragen.",
                kind="connection",
            ) from exc
        except OSError as exc:
            raise self._unreachable_error("connection") from exc
        try:
            return json.loads(body)
        except ValueError as exc:
            raise LmStudioError(
                "LM Studio hat keine gültige JSON-Antwort geliefert. Adresse prüfen (Standard: http://127.0.0.1:1234/v1).",
                kind="bad_json",
            ) from exc

    # ------------------------------------------------------------------ API
    def list_models(self) -> list[str]:
        data = self._request_json("GET", "/models")
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise LmStudioError("LM Studio hat eine unerwartete Modell-Liste geliefert.", kind="bad_response")
        models: list[str] = []
        for item in items:
            if isinstance(item, dict) and item.get("id"):
                models.append(str(item["id"]))
        return models

    def check(self) -> ConnectionResult:
        """Prüft Erreichbarkeit und Modell und liefert eine klare deutsche Meldung."""
        try:
            models = self.list_models()
        except LmStudioError as exc:
            return ConnectionResult(False, exc.message)
        if not models:
            return ConnectionResult(
                False,
                "LM Studio antwortet, aber es ist kein Modell geladen. Lade in LM Studio ein Modell "
                "(Reiter „My Models“ → „Load“) und versuche es erneut.",
            )
        if self.model and self.model not in models:
            return ConnectionResult(
                False,
                f"Das Modell „{self.model}“ ist nicht geladen. Verfügbar: {', '.join(models)}. "
                "Lade das Modell in LM Studio oder trage den richtigen Namen ein.",
                models=tuple(models),
            )
        model = self.model or models[0]
        return ConnectionResult(True, f"Verbunden · Antwortendes Modell: {model}", model=model, models=tuple(models))

    def chat(self, messages: list[dict], temperature: float = 0.0, max_tokens: int = 350) -> str:
        model = self.model
        if not model:
            models = self.list_models()
            if not models:
                raise LmStudioError(
                    "Kein Modell in LM Studio geladen. Lade in LM Studio ein Modell und versuche es erneut.",
                    kind="no_model",
                )
            model = models[0]
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        data = self._request_json("POST", "/chat/completions", payload)
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LmStudioError(
                "LM Studio hat eine unerwartete Antwort geliefert (kein choices/message-Text).",
                kind="bad_response",
            ) from exc
        if not isinstance(content, str) or not content.strip():
            raise LmStudioError("LM Studio hat eine leere Antwort geliefert.", kind="bad_response")
        return content


class LmStudioStrategy(Strategy):
    """Lokale KI über LM Studio als Strategie.

    ``on_candles`` startet die Anfrage in einem eigenen Thread und liefert sofort ``None``.
    Das Ergebnis (ein ``Signal`` bei BUY/SELL mit Konfidenz ≥ Schwelle) liegt danach über
    ``take_pending`` bereit; die Engine holt es in ``poll_strategy`` ab und prüft alle
    Risiko-Regeln. ``explain`` liefert immer den letzten bekannten Stand ohne Netzwerkzugriff.
    """

    name = "Lokale KI (LM Studio)"

    def __init__(
        self,
        config: AppConfig,
        client: LmStudioClient | None = None,
        candles_in_prompt: int = 12,
    ) -> None:
        self.config = config
        self.client = client or LmStudioClient(config.lm_base_url, config.lm_model, config.lm_timeout)
        self.candles_in_prompt = max(1, int(candles_in_prompt))
        self.description = (
            "Die lokale KI (LM Studio) bekommt einen kompakten Marktkontext: nur abgeschlossene Kerzen, "
            f"EMA {config.ema_fast}/{config.ema_slow}/{config.ema_trend}, RSI {config.rsi_period}, MACD, "
            "offene Position und Risiko-Lage. Sie antwortet nur mit JSON: BUY, SELL oder HOLD, Konfidenz "
            "0 bis 1 und einer kurzen Begründung auf einfachem Deutsch."
        )
        self._lock = threading.Lock()
        self._pending: list[Signal] = []
        self._decisions: list[dict] = []
        self._insight: StrategyInsight | None = None
        self._context = StrategyContext()
        self._thread: threading.Thread | None = None
        self._request_id = 0
        self._latest_candle_time: int | None = None
        self._requested_time: int | None = None
        self._updated = False
        self.lessons: list[str] = []  # aktuelle Lektionen aus Journal/Vortraining (von der App gesetzt)

    # ------------------------------------------------------------------ Strategy-Schnittstelle
    @property
    def needed(self) -> int:
        return max(self.config.ema_slow, self.config.rsi_period + 1, MIN_CONTEXT_CANDLES)

    def set_context(self, context: StrategyContext) -> None:
        self._context = context

    def on_candles(self, candles: list[Candle]) -> Signal | None:
        if not candles:
            return None
        needed = self.needed
        if len(candles) < needed:
            self._set_insight(
                StrategyInsight(
                    stance="insufficient",
                    headline=f"KI wartet auf mehr Kerzen ({len(candles)}/{needed})",
                    reasons=("Die KI braucht genug abgeschlossene Kerzen für EMA, RSI und MACD.",),
                    next_step="Weiter beobachten – die KI startet automatisch, sobald genug Kerzen da sind.",
                )
            )
            return None
        last = candles[-1]
        with self._lock:
            self._latest_candle_time = last.time
            if self._requested_time == last.time:
                return None
            if self._thread is not None and self._thread.is_alive():
                # Es läuft noch eine Anfrage. Kein zweiter Aufruf: die alte Antwort wird ggf. verworfen.
                return None
            self._requested_time = last.time
            self._request_id += 1
            request_id = self._request_id
            snapshot = list(candles)
            context = self._context
        threshold = self.config.lm_min_confidence
        self._set_insight(
            StrategyInsight(
                stance="wait",
                headline="KI prüft die neue Kerze …",
                reasons=(
                    f"Anfrage an LM Studio läuft (Modell: {self.client.model or 'erstes geladenes Modell'}, "
                    f"Zeitlimit {self.client.timeout:g} s, Mindest-Konfidenz {threshold:.2f}).",
                ),
                next_step="Antwort der KI abwarten – danach prüft die App die Risiko-Regeln.",
            )
        )
        thread = threading.Thread(
            target=self._run_request,
            args=(request_id, snapshot, context),
            name="LmStudioRequest",
            daemon=True,
        )
        self._thread = thread
        thread.start()
        return None

    def explain(self, candles: list[Candle]) -> StrategyInsight:
        with self._lock:
            insight = self._insight
        if insight is not None:
            return insight
        return StrategyInsight(
            stance="wait",
            headline="KI wartet auf die nächste abgeschlossene Kerze",
            reasons=(
                f"LM Studio: {self.client.base_url} · Modell: {self.client.model or 'erstes geladenes Modell'}",
            ),
            next_step=(
                "LM Studio muss laufen und der lokale Server eingeschaltet sein. "
                "In den Einstellungen „Verbindung testen“ drücken."
            ),
        )

    def take_pending(self) -> list[Signal]:
        with self._lock:
            items = self._pending
            self._pending = []
            return items

    def take_decisions(self) -> list[dict]:
        """Jede abgeschlossene KI-Antwort (inklusive HOLD und Fehler) für das Audit-Log."""
        with self._lock:
            items = self._decisions
            self._decisions = []
            return items

    def note_signal_result(self, signal: Signal) -> None:
        """Wird von der Engine aufgerufen, nachdem sie das Signal geprüft/ausgeführt hat."""
        with self._lock:
            insight = self._insight
        if insight is None or insight.action not in ("KAUF", "VERKAUF"):
            return
        label = insight.action
        confidence = insight.confidence
        conf_text = f"{confidence:.2f}" if confidence is not None else "?"
        if signal.executed:
            note = "Ausgeführt" if signal.action == "buy" else "Position geschlossen"
            status = "Ausgeführt" if signal.action == "buy" else "Position geschlossen"
            next_step = (
                "Die Papier-Position wird laufend überwacht (Stop-Loss und Take-Profit)."
                if signal.action == "buy"
                else "Keine Position mehr offen – die KI beobachtet den Markt weiter."
            )
            new = StrategyInsight(
                stance=signal.action,
                headline=f"KI: {label} – {note} (Konfidenz {conf_text})",
                reasons=(*insight.reasons, f"Status: {status}"),
                next_step=next_step,
                action=label,
                confidence=confidence,
                status=status,
            )
        elif signal.action == "sell":
            new = StrategyInsight(
                stance="wait",
                headline=f"KI: VERKAUF – {signal.note} (Konfidenz {conf_text})",
                reasons=tuple(insight.reasons),
                next_step="Keine offene Position – ein Verkaufssignal wird nur markiert.",
                action=label,
                confidence=confidence,
                status=signal.note,
            )
        else:
            reason = signal.note.replace("Nicht ausgeführt: ", "") or "Risiko-Regel"
            new = StrategyInsight(
                stance="wait",
                headline=f"KI: {label} abgelehnt (Konfidenz {conf_text})",
                reasons=(*insight.reasons, f"Abgelehnt: {reason}"),
                next_step="Die Risiko-Regeln der App haben den Trade verhindert. Auf die nächste Kerze warten.",
                action=label,
                confidence=confidence,
                status=f"Abgelehnt: {reason}",
            )
        self._set_insight(new)

    def take_updated(self) -> bool:
        with self._lock:
            changed = self._updated
            self._updated = False
            return changed

    def wait_idle(self, timeout: float | None = None) -> bool:
        """Wartet auf die laufende Anfrage (für Tests und sauberes Beenden)."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
            return not thread.is_alive()
        return True

    # ------------------------------------------------------------------ Intern
    def _set_insight(self, insight: StrategyInsight) -> None:
        with self._lock:
            self._insight = insight
            self._updated = True

    def _run_request(self, request_id: int, candles: list[Candle], context: StrategyContext) -> None:
        last = candles[-1]
        try:
            decision = self._ask(candles, context)
        except LmStudioError as exc:
            self._finish_error(request_id, last.time, exc.kind, exc.message)
            return
        except InvalidAiResponse as exc:
            self._finish_error(
                request_id,
                last.time,
                "invalid",
                f"Die KI hat keine gültige JSON-Antwort geliefert (auch nach einem zweiten Versuch): {exc}",
            )
            return
        except Exception as exc:  # Absturzschutz: die App handelt dann einfach nicht
            self._finish_error(request_id, last.time, "internal", f"Unerwarteter Fehler bei der KI-Anfrage: {exc}")
            return
        with self._lock:
            if request_id != self._request_id:
                return
            if self._latest_candle_time is not None and last.time != self._latest_candle_time:
                return  # veraltete Kerze: Ergebnis verwerfen
            threshold = float(self.config.lm_min_confidence)
            label = ACTION_LABELS[decision.action]
            conf_text = f"{decision.confidence:.2f}"
            signal: Signal | None = None
            if decision.action == "hold":
                insight = StrategyInsight(
                    stance="wait",
                    headline=f"KI empfiehlt HOLD (Konfidenz {conf_text})",
                    reasons=(
                        f"KI-Begründung: {decision.reason}",
                        "Kein Trade: Die KI sieht keine klare Gelegenheit.",
                    ),
                    next_step="Auf die nächste abgeschlossene Kerze warten.",
                    action="HOLD",
                    confidence=decision.confidence,
                    status="Kein Trade",
                )
            elif decision.confidence < threshold:
                insight = StrategyInsight(
                    stance="wait",
                    headline=f"KI: {label} mit zu wenig Konfidenz ({conf_text})",
                    reasons=(
                        f"KI-Begründung: {decision.reason}",
                        f"Konfidenz {conf_text} liegt unter der Schwelle {threshold:.2f} – die App handelt nicht (HOLD).",
                    ),
                    next_step="Auf die nächste abgeschlossene Kerze warten oder die Schwelle in den Einstellungen prüfen.",
                    action=label,
                    confidence=decision.confidence,
                    status="Abgelehnt: Konfidenz unter Schwelle",
                )
            else:
                signal = Signal(
                    action=decision.action,
                    time=last.time,
                    price=last.close,
                    reason=f"KI: {decision.reason} (Konfidenz {conf_text})",
                    symbol=context.symbol,
                    timeframe=context.timeframe,
                )
                self._pending.append(signal)
                insight = StrategyInsight(
                    stance=decision.action,
                    headline=f"KI empfiehlt {label} (Konfidenz {conf_text})",
                    reasons=(
                        f"KI-Begründung: {decision.reason}",
                        "Die Antwort ist nur ein Signal – die Risiko-Regeln der App entscheiden.",
                    ),
                    next_step="Risiko-Prüfung läuft: Einsatz, Tagesverlust, Trade-Limits und Not-Aus.",
                    action=label,
                    confidence=decision.confidence,
                    status="Signal wird geprüft",
                )
            self._insight = insight
            self._updated = True
            if decision.action == "hold":
                result = "hold"
                action_label = "HOLD"
            elif signal is not None:
                result = "signal"
                action_label = label
            else:
                result = "low_confidence"
                action_label = label
            self._decisions.append(
                {
                    "action": action_label,
                    "confidence": round(float(decision.confidence), 2),
                    "reason": decision.reason,
                    "status": insight.status,
                    "result": result,
                }
            )
            if len(self._decisions) > 100:
                self._decisions = self._decisions[-100:]

    def _finish_error(self, request_id: int, candle_time: int, kind: str, message: str) -> None:
        with self._lock:
            if request_id != self._request_id:
                return
            if self._latest_candle_time is not None and candle_time != self._latest_candle_time:
                return
            if kind == "timeout":
                headline, status = "KI-Zeitüberschreitung – HOLD", "Keine Antwort: Zeitüberschreitung"
                next_step = (
                    "LM Studio antwortet nicht rechtzeitig. Zeitlimit in den Einstellungen erhöhen, "
                    "ein kleineres Modell laden oder „Verbindung testen“ drücken."
                )
            elif kind in ("connection", "http", "bad_json", "bad_response", "no_model"):
                headline, status = "LM Studio nicht erreichbar – HOLD", "LM Studio nicht erreichbar"
                next_step = (
                    "LM Studio öffnen, ein Modell laden und den lokalen Server einschalten "
                    "(Reiter „Developer“ → „Start Server“, Port 1234). Danach in den Einstellungen "
                    "„Verbindung testen“ drücken."
                )
            elif kind == "invalid":
                headline, status = "KI-Antwort ungültig – HOLD", "Ungültige KI-Antwort"
                next_step = (
                    "Die KI hat kein verwertbares JSON geliefert. Nichts tun – beim nächsten Signal "
                    "versucht es die App erneut, oder ein anderes Modell in LM Studio laden."
                )
            else:
                headline, status = "KI-Fehler – HOLD", "Unerwarteter KI-Fehler"
                next_step = "Die App handelt nicht. Bei Bedarf LM Studio neu starten und erneut versuchen."
            self._insight = StrategyInsight(
                stance="error",
                headline=headline,
                reasons=(message, "Die App handelt nicht – es gilt HOLD."),
                next_step=next_step,
                action="HOLD",
                status=status,
            )
            self._updated = True
            self._decisions.append(
                {
                    "action": "HOLD",
                    "confidence": None,
                    "reason": message,
                    "status": status,
                    "result": "error",
                }
            )
            if len(self._decisions) > 100:
                self._decisions = self._decisions[-100:]

    def _ask(self, candles: list[Candle], context: StrategyContext) -> AiDecision:
        messages = build_messages(
            candles,
            context.symbol,
            context.timeframe,
            self.config,
            context=context,
            candles_in_prompt=self.candles_in_prompt,
            lessons=self.lessons,
        )
        text = self.client.chat(messages)
        try:
            return parse_decision(text)
        except InvalidAiResponse:
            # Einmal erneut versuchen – nur bei ungültiger Antwort, nicht bei Zeit-/Verbindungsfehlern.
            retry_messages = messages + [
                {"role": "assistant", "content": text},
                {"role": "user", "content": RETRY_PROMPT},
            ]
            return parse_decision(self.client.chat(retry_messages))


VETO_SYSTEM_PROMPT = (
    "Du bist ein strenges Risiko-Veto in einer Paper-Trading-App. Die Handelsregeln haben einen Kauf "
    "geplant; du darfst ihn nur verhindern oder zustimmen – du gibst niemals selbst ein Signal und keine Order auf. "
    "Lehne im Zweifel ab (allow = false). Antworte ausschließlich mit einem einzigen JSON-Objekt, ohne Markdown: "
    '{"allow": true oder false, "reason": "kurze Begründung in einfachem Deutsch"}. '
    "Erfinde keine Zahlen und keine Nachrichten; nutze nur die gelieferten Daten."
)


class LmVeto:
    """KI als Veto/Begründungsgeber: prüft einen geplanten Kauf der Regelstrategie.

    - ``allow = true`` → Kauf darf durchgeführt werden.
    - ``allow = false`` → Veto mit Begründung („Kein Trade: KI-Veto – …“).
    - Kein/ungültiges JSON, keine boolesche Antwort, Server nicht erreichbar oder Timeout →
      Veto („ungültige KI-Antwort“), es wird nicht gehandelt.
    - Modellwechsel gegenüber dem ersten erfolgreichen Check → Veto.
    """

    def __init__(
        self,
        config: AppConfig,
        client: "LmStudioClient | None" = None,
        lessons: list[str] | None = None,
    ) -> None:
        self.config = config
        if client is None:
            timeout = max(0.5, min(float(config.lm_timeout), 5.0))
            client = LmStudioClient(config.lm_base_url, config.lm_model, timeout)
        self.client = client
        self.baseline_model: str | None = None
        self.last_reason: str = ""
        self.lessons: list[str] = list(lessons or [])
        self._context: StrategyContext | None = None
        self.caution_active: bool = False
        self.caution_reason: str = ""

    def set_context(self, context: StrategyContext | None) -> None:
        self._context = context

    def set_lessons(self, lessons: list[str] | None) -> None:
        self.lessons = list(lessons or [])

    def set_caution(self, active: bool, reason: str = "") -> None:
        """Vorsichtsmode: Wenn die KI oft falsch lag, verlangt das Veto hohe Konfidenz."""
        self.caution_active = bool(active)
        self.caution_reason = str(reason or "")

    def _prompt(self, signal: Signal, candles: list[Candle] | None) -> str:
        ctx = self._context
        lines = [
            f"Symbol: {signal.symbol or self.config.symbol} ({signal.timeframe or self.config.timeframe})",
            f"Geplanter Kauf: {signal.action.upper()} zu {signal.price:.4f}",
            f"Grund der Regelstrategie: {signal.reason}",
            f"Geplante Signale der Regelstrategie: {signal.reason}",
            f"Einsatz: {self.config.stake_eur:.2f} € · Stop-Loss: {self.config.stop_loss_pct:g} % · "
            f"Ziel: {self.config.take_profit_pct:g} %",
            f"Gebühr: {self.config.fee_rate_pct:g} % je Seite · Spread: {self.config.spread_pct:g} %",
            f"Aktives Modell: {self.config.lm_model or getattr(self.client, 'model', '') or 'erstes geladenes Modell'}",
        ]
        if candles:
            lines.append(f"Abgeschlossene Kerzen: {len(candles)} · letzter Schlusskurs: {candles[-1].close:.4f}")
            atr_value = atr_pct(candles, 14)
            lines.append(
                f"ATR(14): {atr_value:.3f} ({atr_value:.2f} % des Kurses)" if atr_value is not None
                else "ATR(14): nicht verfügbar"
            )
            ema200, below = trend_ema_state(candles)
            if ema200 is not None and below is not None:
                lines.append(
                    f"EMA 200: {ema200:.4f} · Kurs {'darunter (Abwärtstrend)' if below else 'darüber (Aufwärtstrend)'}"
                )
            else:
                lines.append("EMA 200: nicht verfügbar (weniger als 201 Kerzen)")
            lines.append(f"Uhrzeit: {_utc(int(candles[-1].time))} UTC")
        if ctx is not None:
            lines.append(f"Offene Position: {'ja' if ctx.position is not None else 'keine'}")
            lines.append(f"Trades heute: {ctx.trades_today} von {self.config.max_trades_per_day} · "
                         f"letzte Stunde: {ctx.trades_last_hour} von {self.config.max_trades_per_hour}")
            lines.append(f"Tagesergebnis: {ctx.daily_pnl:+.4f} € (Grenze -{self.config.max_daily_loss_eur:.2f} €)")
            recent = list(ctx.recent_results)[-5:]
            lines.append("Letzte 5 Trade-Ergebnisse: " + (" · ".join(recent) if recent else "keine"))
        if self.lessons:
            lines.append("Lektionen aus bisherigen Trades/Prognosen:")
            lines.extend(f"- {item}" for item in self.lessons[:6])
        if self.caution_active:
            lines.append(
                f"VORSICHT AKTIV: {self.caution_reason} Antworte nur mit allow=true, wenn du dir sehr sicher bist, "
                "und gib eine Konfidenz zwischen 0 und 1 an."
            )
        lines.append(
            "Soll dieser Kauf ausgeführt werden? Prüfe Marktlage, Trend, ATR/Spread, offene Position, "
            "Tagesverlust und letzte Ergebnisse. Antworte nur mit dem JSON-Objekt "
            '{"allow": true|false, "confidence": 0..1, "reason": "..."}.'
        )
        return "\n".join(lines)

    def review(self, signal: Signal, candles: list[Candle] | None = None) -> tuple[bool, str]:
        """Prüft einen geplanten Kauf. Liefert (erlaubt, Begründung)."""
        try:
            status = self.client.check()
        except Exception as exc:  # ungültige Antwort / Verbindungsfehler → Veto
            self.last_reason = f"ungültige KI-Antwort ({exc})"
            return False, self.last_reason
        if not status.ok:
            self.last_reason = f"ungültige KI-Antwort – {status.message}"
            return False, self.last_reason
        model = str(status.model or "")
        if self.baseline_model is None:
            self.baseline_model = model
        elif model and model != self.baseline_model:
            self.last_reason = f"Modellwechsel erkannt ({self.baseline_model} → {model})"
            return False, self.last_reason
        messages = [
            {"role": "system", "content": build_system_prompt(VETO_SYSTEM_PROMPT, self.lessons)},
            {"role": "user", "content": self._prompt(signal, candles)},
        ]
        try:
            reply = self.client.chat(messages, temperature=0.0, max_tokens=120)
        except LmStudioError as exc:
            self.last_reason = f"ungültige KI-Antwort – {exc.message}"
            return False, self.last_reason
        except Exception as exc:
            self.last_reason = f"ungültige KI-Antwort ({exc})"
            return False, self.last_reason
        try:
            data = _extract_json(reply)
        except InvalidAiResponse:
            data = None
        if not isinstance(data, dict):
            self.last_reason = "ungültige KI-Antwort (kein gültiges JSON-Objekt)"
            return False, self.last_reason
        allow = data.get("allow")
        reason = " ".join(str(data.get("reason") or "").split())[:200]
        if not isinstance(allow, bool):
            self.last_reason = "ungültige KI-Antwort (Feld \"allow\" fehlt oder ist kein true/false)"
            return False, self.last_reason
        confidence: float | None = None
        if "confidence" in data and data.get("confidence") is not None:
            raw_conf = data.get("confidence")
            if isinstance(raw_conf, bool) or not isinstance(raw_conf, (int, float)) or not (0.0 <= float(raw_conf) <= 1.0):
                self.last_reason = "ungültige KI-Antwort (Feld \"confidence\" muss zwischen 0 und 1 liegen)"
                return False, self.last_reason
            confidence = float(raw_conf)
        if self.caution_active and allow:
            if confidence is None or confidence < 0.75:
                conf_text = "fehlt" if confidence is None else f"{confidence:.2f}"
                self.last_reason = (
                    f"Vorsichtsmode – {self.caution_reason} KI-Konfidenz {conf_text} unter 0,75."
                )
                return False, self.last_reason
        if allow:
            self.last_reason = reason or "freigegeben"
            return True, self.last_reason
        self.last_reason = reason or "KI lehnt den Trade ab"
        return False, self.last_reason
