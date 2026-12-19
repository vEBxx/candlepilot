"""KI-Lernrunde: festes Grundwissen, Selbstfrage, Trade-Journal und Lektionen.

Bausteine:
- ``KNOWLEDGE_BLOCK`` / ``SELF_QUESTION`` / ``CHECK_STEPS``: fester Wissens- und Prüfblock für den
  System-Prompt der KI (nicht optional).
- ``build_system_prompt``: setzt Basis-Prompt, Grundwissen, Prüfschritt, Selbstfrage und die
  aktuellen Lektionen zusammen.
- ``Journal``: JSON-Zeilen-Datei ``journal.jsonl`` im Datenordner. Jeder Trade, jede Ablehnung,
  jedes Veto (mit späterer Auswertung), jede KI-Entscheidung und jede Vortraining-Prognose
  werden mit Grund, Kontext, Ergebnis und Dauer gespeichert.
- ``compute_lessons``: berechnet aus dem Journal höchstens die wichtigsten Lektionen in kurzen,
  klaren Worten (keine Gewinnversprechen).
- ``ai_caution``: sagt, ob die App vorsichtiger sein soll, weil die KI oft falsch lag.

Alles ist rein lokal, ohne Netzwerk und ohne echte Börsenaufrufe.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path


# ---------------------------------------------------------------------------- Festes Grundwissen
KNOWLEDGE_BLOCK = """\
Grundwissen (erforschte Fakten, nicht verhandelbar):
- Kosten entscheiden: Gebühren + Spread + Slippage kosten 0,25–0,35 % pro Hin-und-Rück-Trade.
  Bei einem Stop-Loss von 0,60 % fressen die Kosten 42–58 % des Risikos. Die Gewinnschwelle
  steigt dann von 37,5 % auf etwa 53–59 % Trefferquote.
- Enge Stops und kurze Zeitrahmen verlieren nach Kosten fast immer: 0,60 % Stop ist auf 1m/5m/15m
  kleiner als das normale Marktrauschen. Unter 15 Minuten waren nur wenige Regeln profitabel.
- Die einzige belegte aktive Chance ist der 4h-Donchian-Breakout mit weiten ATR-Stops (2–3 × ATR)
  und Trailing-Ausstieg: wenige Trades, niedrige Trefferquote (24–28 %), aber große Gewinner.
- Für kleine Konten sind Halten oder ein DCA-Sparplan mit Trendfilter (EMA 100/200) am besten:
  sehr niedrige Kosten, wenige Trades, kleinerer Drawdown.
- Ein LLM ist keine Renditequelle (kein belastbares Alpha). Die KI ist Veto und Begründungsgeber,
  kein täglicher Käufer/Verkäufer. Sie erfindet keine Zahlen und keine Nachrichten.
- Vermeiden: 1m–15m-Handel, enge Stops, feste kleine Ziele, RSI-Mean-Reversion, Grid, Martingale,
  Hebel, Copy-Trading.

Typische Anfängerfehler (nicht machen):
- zu oft handeln (jeder Trade kostet Gebühr und Spread),
- zu enge Stops (Stop kleiner als das Marktrauschen),
- Verluste nachkaufen (kein Nachkaufen, kein Averaging-down),
- Hebel, Grid, Martingale, Rache-Trades nach Verlusten,
- Gebühren und Spread ignorieren,
- Signale ohne Kontext (Trend, ATR, Spread, offene Position, Tagesverlust nicht geprüft).

Strategien der App:
- Trend/DCA (EMA-200-Filter): kauft nur über der EMA 200, höchstens 1× pro 24 h; unter der EMA 200
  wird verkauft (aus dem Markt). Standard für kleine Konten.
- 4h-Donchian-Breakout: Kauf über dem 20-Kerzen-Hoch, Stop 2,5 × ATR(14), Trailing 3 × ATR oder
  Bruch unter das 10-Kerzen-Tief. Nur für 4h-Kerzen.
- Regelstrategie EMA 9/21 + RSI: kostenintensiv, nur für Tests/erfahrene Nutzer.
- Lokale KI (LM Studio): gibt selbst Signale (BUY/SELL/HOLD) mit Konfidenz und Begründung.

Regeln „nicht handeln“ (die App prüft sie, die KI muss sie kennen und respektieren):
- Chop / ATR zu niedrig (Seitwärtsmarkt), Preis unter EMA 200 (Abwärtstrend),
- Spread zu hoch, dünne Stunden (2–5 Uhr UTC),
- nach 2–3 Verlusten in Folge Pause, Tagesverlust-Grenze oder Trade-Limit erreicht,
- Modellwechsel oder ungültige/fehlende KI-Antwort → kein Trade,
- Not-Aus aktiv, Einsatz unter der Mindestordergröße der Börse (ca. 5 USDT),
- nur Long, eine Position, kein Nachkaufen."""

SELF_QUESTION = "Was braucht man hier noch, um den meisten Gewinn zu erzielen, und was spricht dagegen?"

CHECK_STEPS = (
    "Marktlage (Seitwärts oder Trend, letzte Kerzen)",
    "Trend (Preis über oder unter EMA 200)",
    "ATR und Spread (ist die Bewegung groß genug für die Kosten?)",
    "offene Position (besteht schon eine? nur eine Position, kein Nachkaufen)",
    "Tagesverlust und Trade-Limits (ist Handel überhaupt erlaubt?)",
    "letzte Ergebnisse (Verlustserie? Lektionen aus dem Journal?)",
)

NO_LESSONS_TEXT = "Noch keine Lektionen – es gibt noch zu wenige Trades oder Prognosen."


def build_system_prompt(base_prompt: str, lessons: list[str] | None = None) -> str:
    """System-Prompt = Basis + festes Grundwissen + Prüfschritt + Selbstfrage + Lektionen."""
    steps = "\n".join(f"{i + 1}. {step}" for i, step in enumerate(CHECK_STEPS))
    lesson_lines = "\n".join(f"- {item}" for item in (lessons or []) if str(item).strip())
    if not lesson_lines:
        lesson_lines = "- " + NO_LESSONS_TEXT
    return (
        f"{base_prompt}\n\n"
        f"=== FESTES GRUNDWISSEN ===\n{KNOWLEDGE_BLOCK}\n\n"
        f"=== PRÜFSCHRITT VOR JEDER ANTWORT (in dieser Reihenfolge) ===\n{steps}\n\n"
        f"=== SELBSTFRAGE VOR JEDER ANTWORT ===\n{SELF_QUESTION}\n"
        "Beantworte sie still für dich, bevor du das JSON lieferst.\n\n"
        f"=== LEKTIONEN AUS BISHERIGEN TRADES UND PROGNOSEN ===\n{lesson_lines}\n\n"
        "Antworte weiterhin ausschließlich mit dem geforderten JSON-Objekt."
    )


def prompt_summary(lessons: list[str] | None = None) -> str:
    """Kurze Zusammenfassung für die Oberfläche: was die KI weiß und gelernt hat."""
    lines = [
        "Die KI kennt fest: Kosten 0,25–0,35 % pro Roundtrip, enge Stops und kurze Zeitrahmen verlieren, "
        "4h-Donchian-Breakout mit ATR-Stop/Trailing ist die einzige belegte aktive Chance, Halten/DCA mit "
        "EMA-200-Filter ist für kleine Konten am besten, ein LLM ist Veto und Begründung – keine Renditequelle.",
        "Anfängerfehler: zu oft handeln, zu enge Stops, Verluste nachkaufen, Hebel, Grid, Martingale, "
        "Rache-Trades, Gebühren ignorieren, Signale ohne Kontext.",
        "Vor jeder Antwort prüft sie: Marktlage, Trend (EMA 200), ATR/Spread, offene Position, Tagesverlust, "
        "letzte Ergebnisse – und fragt sich: „" + SELF_QUESTION + "“",
        "Regeln „nicht handeln“: Chop/ATR zu niedrig, unter EMA 200, Spread zu hoch, 2–5 Uhr UTC, "
        "Verlustserie, Modellwechsel, ungültige KI-Antwort.",
    ]
    items = [str(x) for x in (lessons or []) if str(x).strip()]
    if items:
        lines.append("Aktuell gelernt:")
        lines.extend("• " + item for item in items)
    else:
        lines.append("Aktuell gelernt: noch nichts – es gibt noch zu wenige Trades oder Prognosen.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------- Journal
@dataclass
class JournalEntry:
    id: str = ""
    time_ms: int = 0
    mode: str = "test"          # "test" | "live"
    kind: str = "trade"         # trade | reject | veto | veto_result | ai_decision | prediction | pretrain_lesson
    strategy: str = ""
    symbol: str = ""
    timeframe: str = ""
    action: str = ""            # buy | sell | hold | up | down | sideways
    reason: str = ""
    outcome: str = ""           # win | loss | neutral | blocked | right | wrong | correct | incorrect | invalid | open
    result_eur: float | None = None
    result_pct: float | None = None
    duration_ms: int | None = None
    confidence: float | None = None
    context: dict = field(default_factory=dict)
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "time_ms": int(self.time_ms),
            "mode": self.mode,
            "kind": self.kind,
            "strategy": self.strategy,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "action": self.action,
            "reason": self.reason,
            "outcome": self.outcome,
            "result_eur": self.result_eur,
            "result_pct": self.result_pct,
            "duration_ms": self.duration_ms,
            "confidence": self.confidence,
            "context": dict(self.context or {}),
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "JournalEntry":
        def _float(value):
            try:
                return None if value is None else float(value)
            except (TypeError, ValueError):
                return None

        def _int(value):
            try:
                return None if value is None else int(value)
            except (TypeError, ValueError):
                return None

        return cls(
            id=str(data.get("id") or ""),
            time_ms=_int(data.get("time_ms")) or 0,
            mode="live" if str(data.get("mode")) == "live" else "test",
            kind=str(data.get("kind") or "trade"),
            strategy=str(data.get("strategy") or ""),
            symbol=str(data.get("symbol") or ""),
            timeframe=str(data.get("timeframe") or ""),
            action=str(data.get("action") or ""),
            reason=str(data.get("reason") or "")[:600],
            outcome=str(data.get("outcome") or ""),
            result_eur=_float(data.get("result_eur")),
            result_pct=_float(data.get("result_pct")),
            duration_ms=_int(data.get("duration_ms")),
            confidence=_float(data.get("confidence")),
            context=dict(data.get("context") or {}) if isinstance(data.get("context"), dict) else {},
            note=str(data.get("note") or "")[:600],
        )


class Journal:
    """Journal als JSON-Zeilen-Datei (append) mit Filter, Aktualisierung und Lektionsberechnung."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def add(self, entry: JournalEntry | dict) -> JournalEntry:
        item = entry if isinstance(entry, JournalEntry) else JournalEntry.from_dict(entry)
        if not item.id:
            item.id = uuid.uuid4().hex[:12]
        if not item.time_ms:
            item.time_ms = int(time.time() * 1000)
        line = json.dumps(item.to_dict(), ensure_ascii=False)
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
        except OSError:
            pass  # Journal-Fehler dürfen den Handel nicht unterbrechen
        return item

    def read(self, limit: int | None = None) -> list[dict]:
        items: list[dict] = []
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                for raw in fh:
                    raw = raw.strip()
                    if not raw:
                        continue
                    try:
                        data = json.loads(raw)
                    except ValueError:
                        continue  # kaputte Zeile überspringen
                    if isinstance(data, dict):
                        items.append(data)
        except OSError:
            return []
        if limit is not None and limit >= 0:
            return items[-int(limit):]
        return items

    def filter(self, strategy: str | None = None, outcome: str | None = None, kind: str | None = None) -> list[dict]:
        result = []
        for item in self.read():
            if strategy and str(item.get("strategy", "")) != strategy:
                continue
            if outcome and str(item.get("outcome", "")) != outcome:
                continue
            if kind and str(item.get("kind", "")) != kind:
                continue
            result.append(item)
        return result

    def update(self, entry_id: str, **changes) -> bool:
        """Aktualisiert einen Eintrag (z. B. Veto-Auswertung) und schreibt die Datei atomar neu."""
        with self._lock:
            items = self.read()
            changed = False
            for item in items:
                if str(item.get("id", "")) == str(entry_id):
                    item.update(changes)
                    changed = True
                    break
            if changed:
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = self.path.with_name(self.path.name + ".tmp")
                    with open(tmp, "w", encoding="utf-8") as fh:
                        for item in items:
                            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
                    tmp.replace(self.path)
                except OSError:
                    return False
            return changed

    def size(self) -> int:
        try:
            return self.path.stat().st_size
        except OSError:
            return 0


# ---------------------------------------------------------------------------- Lektionen
def _utc_hour(ms: int) -> int:
    return datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc).hour


def _profit_factor(pnls: list[float]) -> float | None:
    gross_profit = sum(p for p in pnls if p > 0)
    gross_loss = sum(p for p in pnls if p < 0)
    if gross_loss < 0:
        return gross_profit / abs(gross_loss)
    if gross_profit > 0:
        return float("inf")
    return None


def compute_lessons(entries: list[dict], max_lessons: int = 6) -> list[str]:
    """Berechnet aus dem Journal höchstens ``max_lessons`` kurze, ehrliche Lektionen."""
    lessons: list[str] = []

    # 1. Lektionen aus dem KI-Vortraining: konkrete Fehlerbilder zuerst (neueste zuerst),
    #    die Gesamt-Trefferquote nur, wenn noch Platz ist – höchstens 2 Vortraining-Lektionen.
    pretrain = [str(e.get("note") or "").strip() for e in entries if e.get("kind") == "pretrain_lesson"]
    notes: list[str] = []
    for text in reversed(pretrain):
        if text and text not in notes:
            notes.append(text)
    specific = [n for n in notes if not n.startswith("Vortraining:")]
    summary = [n for n in notes if n.startswith("Vortraining:")]
    for text in (specific[:2] + summary[:1])[:2]:
        lessons.append(text)

    # 2. Veto-Auswertung: richtig (Kurs fiel) oder falsch (Kurs stieg)
    veto_results = [e for e in entries if e.get("kind") == "veto_result" and e.get("outcome") in ("right", "wrong")]
    if veto_results:
        right = sum(1 for e in veto_results if e.get("outcome") == "right")
        wrong = len(veto_results) - right
        total = len(veto_results)
        lessons.append(
            f"KI-Veto: in {right} Fällen richtig (Kurs fiel danach), in {wrong} Fällen falsch "
            f"(Kurs stieg danach) – Trefferquote {right / total * 100:.0f} % bei {total} geprüften Fällen."
        )

    # 3. Ausgeführte KI-Trades (Strategie enthält „KI“)
    trades = [
        e for e in entries
        if e.get("kind") == "trade" and e.get("outcome") in ("win", "loss") and e.get("result_eur") is not None
    ]
    ai_trades = [e for e in trades if "KI" in str(e.get("strategy", ""))]
    if len(ai_trades) >= 3:
        recent_ai = ai_trades[-10:]
        wins = sum(1 for e in recent_ai if e.get("outcome") == "win")
        lessons.append(
            f"KI-Trades: {wins} von {len(recent_ai)} Gewinne in den letzten {len(recent_ai)} Trades "
            f"({wins / len(recent_ai) * 100:.0f} % Trefferquote)."
        )

    # 4. Nach 2 Verlusten in Folge
    after_two_losses = 0
    wins_after = 0
    for i in range(2, len(trades)):
        if trades[i - 1].get("outcome") == "loss" and trades[i - 2].get("outcome") == "loss":
            after_two_losses += 1
            if trades[i].get("outcome") == "win":
                wins_after += 1
    if after_two_losses >= 2:
        lessons.append(
            f"Nach 2 Verlusten in Folge: Trefferquote {wins_after / after_two_losses * 100:.0f} % "
            f"in {after_two_losses} Fällen."
        )

    # 5. Beste/schwächste Uhrzeit (UTC) mit mindestens 3 Trades
    by_hour: dict[int, list[bool]] = {}
    for e in trades:
        hour = _utc_hour(int(e.get("time_ms") or 0))
        by_hour.setdefault(hour, []).append(e.get("outcome") == "win")
    hours = [(h, sum(v) / len(v), len(v)) for h, v in by_hour.items() if len(v) >= 3]
    if len(hours) >= 2:
        best = max(hours, key=lambda x: (x[1], x[2]))
        worst = min(hours, key=lambda x: (x[1], -x[2]))
        if best[0] != worst[0]:
            lessons.append(
                f"Uhrzeiten (UTC): beste {best[0]:02d} Uhr mit {best[1] * 100:.0f} % Trefferquote ({best[2]} Trades), "
                f"schwächste {worst[0]:02d} Uhr mit {worst[1] * 100:.0f} % ({worst[2]} Trades)."
            )

    # 6. Profitfaktor je Strategie (mindestens 2 Trades)
    by_strategy: dict[str, list[float]] = {}
    for e in trades:
        by_strategy.setdefault(str(e.get("strategy") or "unbekannt"), []).append(float(e.get("result_eur") or 0.0))
    for name, pnls in sorted(by_strategy.items(), key=lambda kv: -len(kv[1])):
        if len(pnls) < 2:
            continue
        pf = _profit_factor(pnls)
        pf_text = "∞ (keine Verluste)" if pf == float("inf") else ("–" if pf is None else f"{pf:.2f}")
        lessons.append(f"Strategie {name}: Profitfaktor {pf_text} bei {len(pnls)} Trades.")
        break

    # 7. Letzte 20 Trades
    if len(trades) >= 3:
        recent = trades[-20:]
        wins = sum(1 for e in recent if e.get("outcome") == "win")
        lessons.append(
            f"Letzte {len(recent)} Trades: Trefferquote {wins / len(recent) * 100:.0f} % "
            f"({wins} Gewinne, {len(recent) - wins} Verluste)."
        )

    # Reihenfolge: Vortraining, Veto, KI-Trades, Verlustserie, Uhrzeiten, Strategie, letzte 20
    return lessons[:max(1, int(max_lessons))]


def ai_caution(entries: list[dict]) -> tuple[bool, str]:
    """Sagt, ob die App vorsichtiger sein soll, weil die KI oft falsch lag.

    Liefert (Vorsicht aktiv, Begründung). Regeln:
    - Veto-Auswertung: mindestens 3 Fälle und mindestens die Hälfte falsch (Kurs stieg nach Veto).
    - KI-Trades: mindestens 5 Trades und Trefferquote unter 35 % in den letzten 10.
    """
    veto_results = [e for e in entries if e.get("kind") == "veto_result" and e.get("outcome") in ("right", "wrong")]
    if len(veto_results) >= 3:
        wrong = sum(1 for e in veto_results if e.get("outcome") == "wrong")
        if wrong / len(veto_results) >= 0.5:
            return True, (
                f"KI-Veto lag in {wrong} von {len(veto_results)} Fällen falsch (Kurs stieg danach) – "
                "Freigabe nur noch mit hoher KI-Konfidenz."
            )
    ai_trades = [
        e for e in entries
        if e.get("kind") == "trade" and e.get("outcome") in ("win", "loss") and "KI" in str(e.get("strategy", ""))
    ]
    recent = ai_trades[-10:]
    if len(recent) >= 5:
        wins = sum(1 for e in recent if e.get("outcome") == "win")
        if wins / len(recent) < 0.35:
            return True, (
                f"KI-Trades: nur {wins} von {len(recent)} Gewinnen in den letzten {len(recent)} Trades – "
                "Freigabe nur noch mit hoher KI-Konfidenz."
            )
    return False, ""


def journal_lessons(journal: Journal | None, max_lessons: int = 6) -> list[str]:
    if journal is None:
        return []
    return compute_lessons(journal.read(), max_lessons=max_lessons)
