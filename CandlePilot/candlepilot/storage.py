"""Speicherung von Einstellungen, Kontostand und Handelsprotokoll als JSON."""

from __future__ import annotations

import json
from pathlib import Path

from .config import AppConfig, _atomic_write_json, default_data_dir
from .models import Signal, Trade


class Storage:
    """Dateien im Datenordner: config.json, state.json, trades.json."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else default_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.data_dir / "config.json"
        self.state_path = self.data_dir / "state.json"
        self.trades_path = self.data_dir / "trades.json"
        self.audit_path = self.data_dir / "audit.jsonl"
        self.journal_path = self.data_dir / "journal.jsonl"
        self.pretrain_path = self.data_dir / "pretrain.json"

    # --- Einstellungen ----------------------------------------------------
    def load_config(self) -> AppConfig:
        return AppConfig.load(self.config_path)

    def save_config(self, config: AppConfig) -> None:
        config.save(self.config_path)

    # --- Konto-Zustand ----------------------------------------------------
    def load_state(self) -> dict:
        try:
            with open(self.state_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_state(self, state: dict) -> None:
        _atomic_write_json(self.state_path, state)

    # --- Trades -----------------------------------------------------------
    def load_trades(self) -> list[Trade]:
        try:
            with open(self.trades_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        trades: list[Trade] = []
        for item in data:
            if isinstance(item, dict):
                try:
                    trades.append(Trade.from_dict(item))
                except (TypeError, ValueError):
                    continue
        return trades

    def save_trades(self, trades: list[Trade]) -> None:
        _atomic_write_json(self.trades_path, [t.to_dict() for t in trades])

    # --- Signale (nur für die Chart-Markierungen) --------------------------
    @staticmethod
    def signals_to_list(signals: list[Signal]) -> list[dict]:
        return [s.to_dict() for s in signals]

    @staticmethod
    def signals_from_list(items) -> list[Signal]:
        result: list[Signal] = []
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    try:
                        result.append(Signal.from_dict(item))
                    except (TypeError, ValueError):
                        continue
        return result
