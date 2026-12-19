"""Konfiguration und Dateipfade."""

from __future__ import annotations

import json
import math
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from . import APP_NAME
from .updater import DEFAULT_UPDATE_SOURCE, normalize_update_source, update_source_problem
from .util import lm_url_problem

SYMBOLS = ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT"]
TIMEFRAMES = ["1m", "5m", "1h", "4h"]
DEFAULT_LM_URL = "http://127.0.0.1:1234/v1"
DEFAULT_PROVIDERS = ["binance", "okx", "bybit"]


def _clamp_num(value, low: float, high: float, default: float) -> float:
    """Zahl begrenzen; kaputte Werte (Text, NaN, unendlich) durch den Standard ersetzen."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(number):
        return float(default)
    return min(float(high), max(float(low), number))


def default_data_dir() -> Path:
    """Datenordner: unter Windows %APPDATA%\\CandlePilot, sonst ~/.local/share/candlepilot."""
    env = os.environ.get("CANDLEPILOT_DATA_DIR")
    if env:
        return Path(env)
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / APP_NAME
    return Path.home() / ".local" / "share" / "candlepilot"


def _atomic_write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


@dataclass
class AppConfig:
    """Alle Einstellungen. Wird als config.json im Datenordner gespeichert."""

    symbol: str = "BTC/USDT"
    timeframe: str = "4h"

    # Papierkonto
    starting_balance: float = 100.0      # virtuelles Startguthaben in Euro
    fee_rate_pct: float = 0.10           # Gebühr pro Seite in Prozent
    spread_pct: float = 0.05             # Gesamt-Spread in Prozent (je Seite die Hälfte)

    # Risiko-Regeln
    stake_eur: float = 1.00              # Einsatz pro Trade in Euro
    stop_loss_pct: float = 0.60          # Stop-Loss in Prozent vom Einstiegspreis
    take_profit_pct: float = 1.00        # Take-Profit in Prozent vom Einstiegspreis
    max_daily_loss_eur: float = 3.00     # Tagesverlust-Grenze in Euro
    max_trades_per_hour: int = 5
    max_trades_per_day: int = 20

    # Strategie: EMA-Kreuzung mit RSI-Filter
    ema_fast: int = 9
    ema_slow: int = 21
    ema_trend: int = 50                  # nur zur Anzeige im Chart (Trendlinie)
    rsi_period: int = 14
    rsi_buy_max: float = 70.0            # kein Kauf, wenn RSI darüber liegt
    rsi_sell_min: float = 80.0           # Verkaufssignal, wenn RSI darüber steigt

    # Strategie-Auswahl und lokale KI (LM Studio)
    # "trend_dca" = Trend/DCA mit EMA-200-Filter, "donchian" = 4h-Donchian-Breakout,
    # "rules" = EMA-Kreuzung mit RSI, "lmstudio" = lokale KI als Signalgeber
    strategy_mode: str = "trend_dca"
    lm_base_url: str = "http://127.0.0.1:1234/v1"
    lm_model: str = ""                     # leer = erstes geladenes Modell in LM Studio
    lm_timeout: float = 20.0               # Zeitlimit pro KI-Anfrage in Sekunden
    lm_min_confidence: float = 0.60        # darunter gilt die KI-Antwort als HOLD
    lm_auto_model: bool = True             # KI-Modell automatisch wählen/laden (empfohlen)

    # Schutzregeln (Trading-Gehirn): KI nur als Veto, klare Regeln "nicht handeln"
    ai_veto: bool = True                   # KI als Veto: darf geplante Käufe verhindern (Signale kommen aus den Regeln)
    trade_filters: bool = True             # Schutzfilter aktiv (dünne Stunden, Spread, Verlustserie, Chop, EMA 200)
    avoid_thin_hours: bool = True          # 2–5 Uhr UTC nicht kaufen
    loss_streak_pause: int = 2             # nach so vielen Verlusten in Folge pausieren (0 = aus)
    max_spread_pct: float = 0.20           # über diesem Spread nicht kaufen
    min_atr_pct: float = 0.20              # unter dieser ATR (% vom Kurs) nicht kaufen (Chop/Seitwärts)

    # Marktdaten
    poll_seconds: float = 2.0
    providers: list[str] = field(default_factory=lambda: ["binance", "okx", "bybit"])

    # Modus und Live-Handel (Phase 3a). Live ist ab Werk AUS und nur nach dem Sicherheits-Gate möglich.
    trading_mode: str = "test"            # "test" = Spielgeld, "live" = Echtgeld
    live_exchange: str = ""              # "binance" | "okx" (Spot); API-Schlüssel liegen NICHT hier
    risk_limits_confirmed: bool = False   # Haken: Risiko-Limits geprüft und gesetzt
    backtest_pass_signature: str = ""     # Signatur der Einstellungen mit bestandenem Backtest
    backtest_pass_time: int = 0           # Zeitpunkt des bestandenen Backtests (ms)
    backtest_pass_summary: str = ""      # kurze Zusammenfassung für die Anzeige

    # Update-Funktion: Quelle (Standard dieses GitHub-Repo; für Tests auch lokaler Server) und letzte Prüfung
    update_source: str = DEFAULT_UPDATE_SOURCE
    update_last_check: int = 0           # Zeitpunkt der letzten Update-Prüfung (ms)

    def to_dict(self) -> dict:
        return asdict(self)

    def apply_dict(self, data: dict) -> None:
        """Übernimmt bekannte Felder mit passendem Typ, ignoriert Unbekanntes."""
        for f in fields(self):
            if f.name not in data:
                continue
            value = data[f.name]
            current = getattr(self, f.name)
            try:
                if isinstance(current, bool):
                    if isinstance(value, bool):
                        setattr(self, f.name, value)
                elif isinstance(current, int):
                    setattr(self, f.name, int(value))
                elif isinstance(current, float):
                    setattr(self, f.name, float(value))
                elif isinstance(current, list):
                    if isinstance(value, list):
                        setattr(self, f.name, [str(v) for v in value])
                else:
                    setattr(self, f.name, str(value))
            except (TypeError, ValueError):
                continue

    def save(self, path: Path) -> None:
        _atomic_write_json(path, self.to_dict())

    @classmethod
    def load(cls, path: Path) -> "AppConfig":
        cfg = cls()
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                cfg.apply_dict(data)
        except (OSError, ValueError):
            pass
        cfg._sanitize()
        return cfg

    def _sanitize(self) -> None:
        """Repariert kaputte oder unsinnige Werte (z. B. aus einer von Hand geänderten config.json).

        Zahlen werden auf die Bereiche der Oberfläche begrenzt, Text, NaN und unendliche Werte
        durch sichere Standardwerte ersetzt. So kann eine kaputte Datei die App nicht zum
        Absturz bringen oder unsinnige Trades auslösen.
        """
        defaults = AppConfig()
        if self.symbol not in SYMBOLS:
            self.symbol = defaults.symbol
        if self.timeframe not in TIMEFRAMES:
            self.timeframe = defaults.timeframe
        if self.strategy_mode not in ("trend_dca", "donchian", "rules", "lmstudio"):
            self.strategy_mode = defaults.strategy_mode
        if self.trading_mode not in ("test", "live"):
            self.trading_mode = "test"
        if self.live_exchange not in ("", "binance", "okx"):
            self.live_exchange = ""

        # Papierkonto und Kosten
        self.starting_balance = _clamp_num(self.starting_balance, 1.0, 1_000_000.0, defaults.starting_balance)
        self.fee_rate_pct = _clamp_num(self.fee_rate_pct, 0.0, 5.0, defaults.fee_rate_pct)
        self.spread_pct = _clamp_num(self.spread_pct, 0.0, 5.0, defaults.spread_pct)

        # Risiko-Regeln (gleiche Bereiche wie die Eingabefelder in den Einstellungen)
        self.stake_eur = _clamp_num(self.stake_eur, 0.10, 50.0, defaults.stake_eur)
        self.stop_loss_pct = _clamp_num(self.stop_loss_pct, 0.05, 20.0, defaults.stop_loss_pct)
        self.take_profit_pct = _clamp_num(self.take_profit_pct, 0.05, 50.0, defaults.take_profit_pct)
        self.max_daily_loss_eur = _clamp_num(self.max_daily_loss_eur, 0.10, 1000.0, defaults.max_daily_loss_eur)
        self.max_trades_per_hour = int(_clamp_num(self.max_trades_per_hour, 1, 60, defaults.max_trades_per_hour))
        self.max_trades_per_day = int(_clamp_num(self.max_trades_per_day, 1, 200, defaults.max_trades_per_day))

        # Regelstrategie
        self.ema_fast = int(_clamp_num(self.ema_fast, 1, 200, defaults.ema_fast))
        self.ema_slow = int(_clamp_num(self.ema_slow, 2, 300, defaults.ema_slow))
        if self.ema_fast >= self.ema_slow:
            self.ema_fast, self.ema_slow = defaults.ema_fast, defaults.ema_slow
        self.ema_trend = int(_clamp_num(self.ema_trend, 2, 500, defaults.ema_trend))
        self.rsi_period = int(_clamp_num(self.rsi_period, 2, 100, defaults.rsi_period))
        self.rsi_buy_max = _clamp_num(self.rsi_buy_max, 0.0, 100.0, defaults.rsi_buy_max)
        self.rsi_sell_min = _clamp_num(self.rsi_sell_min, 0.0, 100.0, defaults.rsi_sell_min)

        # Lokale KI (LM Studio)
        self.lm_timeout = _clamp_num(self.lm_timeout, 1.0, 120.0, defaults.lm_timeout)
        self.lm_min_confidence = _clamp_num(self.lm_min_confidence, 0.0, 0.99, defaults.lm_min_confidence)
        self.lm_base_url = " ".join(str(self.lm_base_url or "").split())
        if lm_url_problem(self.lm_base_url):
            self.lm_base_url = DEFAULT_LM_URL
        self.lm_model = str(self.lm_model or "").strip()[:200]

        # Schutzregeln
        self.loss_streak_pause = int(_clamp_num(self.loss_streak_pause, 0, 10, defaults.loss_streak_pause))
        self.max_spread_pct = _clamp_num(self.max_spread_pct, 0.0, 5.0, defaults.max_spread_pct)
        self.min_atr_pct = _clamp_num(self.min_atr_pct, 0.0, 10.0, defaults.min_atr_pct)

        # Marktdaten
        self.poll_seconds = _clamp_num(self.poll_seconds, 0.5, 60.0, defaults.poll_seconds)
        cleaned = []
        for key in self.providers if isinstance(self.providers, list) else []:
            name = str(key).strip().lower()
            if name in DEFAULT_PROVIDERS and name not in cleaned:
                cleaned.append(name)
        self.providers = cleaned or list(DEFAULT_PROVIDERS)

        # Backtest-Nachweis für das Live-Gate
        sig = str(self.backtest_pass_signature or "").strip()
        self.backtest_pass_signature = sig if (len(sig) <= 64 and all(c in "0123456789abcdef" for c in sig)) else ""
        if not self.backtest_pass_signature:
            self.backtest_pass_time = 0
            self.backtest_pass_summary = ""
        self.backtest_pass_time = int(_clamp_num(self.backtest_pass_time, 0, 10**15, 0))
        self.backtest_pass_summary = " ".join(str(self.backtest_pass_summary or "").split())[:200]

        # Update-Funktion
        source = normalize_update_source(self.update_source)
        self.update_source = source if not update_source_problem(source) else DEFAULT_UPDATE_SOURCE
        self.update_last_check = int(_clamp_num(self.update_last_check, 0, 10**15, 0))
