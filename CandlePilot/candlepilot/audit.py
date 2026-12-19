"""Audit-Protokoll: jede KI-Entscheidung, Risiko-Ablehnung, Order und jeder Moduswechsel.

Format: eine JSON-Zeile pro Ereignis in ``audit.jsonl`` im Datenordner.
Einträge enthalten Zeit, Modus (test/live), Ereignis, Ergebnis, Begründung und optionale Details.
Schlüssel und Geheimnisse werden hier nie aufgenommen; verdächtige Detail-Felder werden ersetzt.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

_SECRET_HINTS = ("key", "secret", "passphrase", "password", "token")
_EVENT_LABELS = {
    "ai_decision": "KI-Entscheidung",
    "risk_reject": "Risiko-Ablehnung",
    "order": "Order",
    "mode_change": "Moduswechsel",
    "not_aus": "Not-Aus",
    "reconcile": "Börsen-Abgleich",
    "keys": "Schlüssel",
    "backtest": "Backtest",
    "update": "Update",
}


def event_label(event: str) -> str:
    return _EVENT_LABELS.get(event, event)


def _clean_details(details: dict | None) -> dict:
    if not isinstance(details, dict):
        return {}
    cleaned: dict = {}
    for key, value in details.items():
        name = str(key)
        if any(hint in name.lower() for hint in _SECRET_HINTS):
            cleaned[name] = "•••"
        elif isinstance(value, (str, int, float, bool)) or value is None:
            cleaned[name] = value
    return cleaned


class AuditLog:
    """Schreibt JSON-Zeilen (append) und liest sie für die Anzeige in der App."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def log(self, event: str, mode: str, result: str, reason: str = "", details: dict | None = None) -> None:
        entry = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "ts_ms": int(time.time() * 1000),
            "mode": "live" if mode == "live" else "test",
            "event": str(event),
            "result": str(result),
            "reason": " ".join(str(reason or "").split())[:600],
        }
        cleaned = _clean_details(details)
        if cleaned:
            entry["details"] = cleaned
        line = json.dumps(entry, ensure_ascii=False)
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
        except OSError:
            pass  # Audit-Fehler dürfen den Handel nicht unterbrechen

    def size(self) -> int:
        try:
            return self.path.stat().st_size
        except OSError:
            return 0

    def read(self, limit: int = 60) -> list[dict]:
        """Neueste Einträge zuerst; kaputte Zeilen werden übersprungen."""
        try:
            with open(self.path, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
        except OSError:
            return []
        entries: list[dict] = []
        for line in reversed(lines):
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                entries.append(item)
            if len(entries) >= max(1, int(limit)):
                break
        return entries
