"""Marktdaten von öffentlichen Börsen-APIs (ohne Anmeldung).

Unterstützt Binance, OKX und Bybit. ``MarketDataClient`` probiert die Quellen
der Reihe nach und fällt bei Fehlern automatisch auf die nächste zurück.
"""

from __future__ import annotations

import json
import math
from abc import ABC, abstractmethod
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .models import Candle

TIMEFRAME_MS = {"1m": 60_000, "5m": 300_000, "1h": 3_600_000, "4h": 14_400_000}
TIMEFRAME_SECONDS = {"1m": 60, "5m": 300, "1h": 3600, "4h": 14400}
# OKX erwartet für Stunden-Kerzen "1H"/"4H", Binance nutzt "1h"/"4h" direkt
_OKX_BAR = {"1m": "1m", "5m": "5m", "1h": "1H", "4h": "4H"}
ProgressFn = Callable[[float], None]


def _cancelled(cancel) -> bool:
    return cancel is not None and cancel.is_set()


class MarketDataError(Exception):
    """Fehler beim Abruf oder Auswerten der Marktdaten."""


def _http_get_json(url: str, timeout: float) -> Any:
    req = Request(url, headers={"User-Agent": "CandlePilot/1.0", "Accept": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except HTTPError as exc:
        raise MarketDataError(f"HTTP {exc.code}") from exc
    except URLError as exc:
        raise MarketDataError(f"Netzwerkfehler: {exc.reason}") from exc
    except (TimeoutError, OSError) as exc:
        raise MarketDataError(f"Zeitüberschreitung oder Netzwerkfehler: {exc}") from exc
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise MarketDataError("Ungültige Antwort der Börse") from exc


def _build_candles(rows: list[tuple[Any, Any, Any, Any, Any, Any]]) -> list[Candle]:
    """Wandelt Rohzeilen in Kerzen um: prüft Werte, sortiert aufsteigend, entfernt Doppelte."""
    by_time: dict[int, Candle] = {}
    for row in rows:
        try:
            t = int(row[0])
            o, h, l, c, v = (float(x) for x in row[1:6])
        except (TypeError, ValueError, IndexError) as exc:
            raise MarketDataError("Ungültige Kursdaten") from exc
        if not all(math.isfinite(x) and x > 0 for x in (o, h, l, c)):
            continue
        if h < l:
            continue
        if not math.isfinite(v) or v < 0:
            v = 0.0
        by_time[t] = Candle(time=t, open=o, high=h, low=l, close=c, volume=v)
    return [by_time[t] for t in sorted(by_time)]


class MarketDataProvider(ABC):
    key: str = ""
    label: str = ""

    def __init__(self, timeout: float = 8.0) -> None:
        self.timeout = timeout

    @abstractmethod
    def fetch(self, symbol: str, timeframe: str, limit: int = 300) -> list[Candle]:
        """Liefert Kerzen aufsteigend; die letzte Kerze ist die noch laufende."""

    def fetch_range(
        self,
        symbol: str,
        timeframe: str,
        start_ms: int,
        end_ms: int,
        progress: ProgressFn | None = None,
        cancel=None,
    ) -> list[Candle]:
        """Liefert abgeschlossene Kerzen in [start_ms, end_ms) seitenweise aufsteigend (Backtest)."""
        raise MarketDataError("Historie für diese Quelle nicht unterstützt")

    @staticmethod
    def _finish_range(
        collected: list[Candle] | dict[int, Candle],
        start_ms: int,
        step_ms: int,
        end_ms: int,
    ) -> list[Candle]:
        """Entfernt Doppelte, sortiert und wirft die noch laufende Kerze sowie Fremdzeiten heraus."""
        items = collected.values() if isinstance(collected, dict) else collected
        by_time = {c.time: c for c in items}
        return [
            by_time[t]
            for t in sorted(by_time)
            if start_ms <= t and t + step_ms <= end_ms
        ]


class BinanceProvider(MarketDataProvider):
    key = "binance"
    label = "Binance"
    base_url = "https://api.binance.com"

    def fetch(self, symbol: str, timeframe: str, limit: int = 300) -> list[Candle]:
        if timeframe not in TIMEFRAME_MS:
            raise MarketDataError(f"Zeitrahmen {timeframe} nicht unterstützt")
        market = symbol.replace("/", "").upper()
        limit = max(2, min(int(limit), 1000))
        url = f"{self.base_url}/api/v3/klines?symbol={market}&interval={timeframe}&limit={limit}"
        data = _http_get_json(url, self.timeout)
        if isinstance(data, dict):
            raise MarketDataError(str(data.get("msg") or "unerwartete Antwort"))
        if not isinstance(data, list):
            raise MarketDataError("unerwartete Antwort")
        rows = [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in data if isinstance(r, list) and len(r) >= 6]
        return _build_candles(rows)

    def fetch_range(
        self,
        symbol: str,
        timeframe: str,
        start_ms: int,
        end_ms: int,
        progress: ProgressFn | None = None,
        cancel=None,
    ) -> list[Candle]:
        if timeframe not in TIMEFRAME_MS:
            raise MarketDataError(f"Zeitrahmen {timeframe} nicht unterstützt")
        market = symbol.replace("/", "").upper()
        step = TIMEFRAME_MS[timeframe]
        start, end = int(start_ms), int(end_ms)
        total = max(1, (end - start) // step)
        collected: dict[int, Candle] = {}
        cursor = start
        for _ in range(300):  # Sicherheitsgrenze: 300 Seiten × 1000 Kerzen
            if _cancelled(cancel) or cursor >= end:
                break
            url = (
                f"{self.base_url}/api/v3/klines?symbol={market}&interval={timeframe}"
                f"&startTime={cursor}&endTime={end}&limit=1000"
            )
            data = _http_get_json(url, self.timeout)
            if isinstance(data, dict):
                raise MarketDataError(str(data.get("msg") or "unerwartete Antwort"))
            if not isinstance(data, list):
                raise MarketDataError("unerwartete Antwort")
            rows = [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in data if isinstance(r, list) and len(r) >= 6]
            page = _build_candles(rows)
            if not page:
                break
            for candle in page:
                collected[candle.time] = candle
            if progress is not None:
                progress(min(1.0, len(collected) / total))
            last_time = max(candle.time for candle in page)
            if last_time + step <= cursor or len(rows) < 1000:
                break
            cursor = last_time + 1
        return self._finish_range(collected, start, step, end)


class OkxProvider(MarketDataProvider):
    key = "okx"
    label = "OKX"
    base_url = "https://www.okx.com"

    def fetch(self, symbol: str, timeframe: str, limit: int = 300) -> list[Candle]:
        if timeframe not in TIMEFRAME_MS:
            raise MarketDataError(f"Zeitrahmen {timeframe} nicht unterstützt")
        inst = symbol.replace("/", "-").upper()
        limit = max(2, min(int(limit), 300))
        url = f"{self.base_url}/api/v5/market/candles?instId={inst}&bar={_OKX_BAR.get(timeframe, timeframe)}&limit={limit}"
        data = _http_get_json(url, self.timeout)
        if not isinstance(data, dict) or str(data.get("code")) != "0":
            msg = data.get("msg") if isinstance(data, dict) else ""
            raise MarketDataError(str(msg or "unerwartete Antwort"))
        raw = data.get("data")
        if not isinstance(raw, list):
            raise MarketDataError("unerwartete Antwort")
        # OKX liefert neueste Kerze zuerst
        rows = [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in reversed(raw) if isinstance(r, list) and len(r) >= 6]
        return _build_candles(rows)

    def fetch_range(
        self,
        symbol: str,
        timeframe: str,
        start_ms: int,
        end_ms: int,
        progress: ProgressFn | None = None,
        cancel=None,
    ) -> list[Candle]:
        if timeframe not in TIMEFRAME_MS:
            raise MarketDataError(f"Zeitrahmen {timeframe} nicht unterstützt")
        inst = symbol.replace("/", "-").upper()
        step = TIMEFRAME_MS[timeframe]
        start, end = int(start_ms), int(end_ms)
        total = max(1, (end - start) // step)
        collected: dict[int, Candle] = {}
        cursor: int | None = None
        for _ in range(1500):  # OKX liefert höchstens 100 Kerzen je Seite
            if _cancelled(cancel):
                break
            url = f"{self.base_url}/api/v5/market/history-candles?instId={inst}&bar={_OKX_BAR.get(timeframe, timeframe)}&limit=100"
            if cursor is not None:
                url += f"&after={cursor}"
            data = _http_get_json(url, self.timeout)
            if not isinstance(data, dict) or str(data.get("code")) != "0":
                msg = data.get("msg") if isinstance(data, dict) else ""
                raise MarketDataError(str(msg or "unerwartete Antwort"))
            raw = data.get("data")
            if not isinstance(raw, list):
                raise MarketDataError("unerwartete Antwort")
            rows = [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in reversed(raw) if isinstance(r, list) and len(r) >= 6]
            page = _build_candles(rows)
            if not page:
                break
            for candle in page:
                collected[candle.time] = candle
            if progress is not None:
                progress(min(1.0, len(collected) / total))
            oldest = min(candle.time for candle in page)
            if oldest <= start or (cursor is not None and oldest >= cursor):
                break
            cursor = oldest
        return self._finish_range(collected, start, step, end)


class BybitProvider(MarketDataProvider):
    key = "bybit"
    label = "Bybit"
    base_url = "https://api.bybit.com"
    _INTERVALS = {"1m": "1", "5m": "5", "1h": "60", "4h": "240"}

    def fetch(self, symbol: str, timeframe: str, limit: int = 300) -> list[Candle]:
        interval = self._INTERVALS.get(timeframe)
        if interval is None:
            raise MarketDataError(f"Zeitrahmen {timeframe} nicht unterstützt")
        market = symbol.replace("/", "").upper()
        limit = max(2, min(int(limit), 1000))
        url = (
            f"{self.base_url}/v5/market/kline?category=spot&symbol={market}"
            f"&interval={interval}&limit={limit}"
        )
        data = _http_get_json(url, self.timeout)
        if not isinstance(data, dict) or data.get("retCode") != 0:
            msg = data.get("retMsg") if isinstance(data, dict) else ""
            raise MarketDataError(str(msg or "unerwartete Antwort"))
        result = data.get("result") or {}
        raw = result.get("list") if isinstance(result, dict) else None
        if not isinstance(raw, list):
            raise MarketDataError("unerwartete Antwort")
        # Bybit liefert neueste Kerze zuerst
        rows = [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in reversed(raw) if isinstance(r, list) and len(r) >= 6]
        return _build_candles(rows)

    def fetch_range(
        self,
        symbol: str,
        timeframe: str,
        start_ms: int,
        end_ms: int,
        progress: ProgressFn | None = None,
        cancel=None,
    ) -> list[Candle]:
        interval = self._INTERVALS.get(timeframe)
        if interval is None:
            raise MarketDataError(f"Zeitrahmen {timeframe} nicht unterstützt")
        market = symbol.replace("/", "").upper()
        step = TIMEFRAME_MS[timeframe]
        start, end = int(start_ms), int(end_ms)
        total = max(1, (end - start) // step)
        collected: dict[int, Candle] = {}
        cursor = start
        for _ in range(300):
            if _cancelled(cancel) or cursor >= end:
                break
            url = (
                f"{self.base_url}/v5/market/kline?category=spot&symbol={market}"
                f"&interval={interval}&start={cursor}&end={end}&limit=1000"
            )
            data = _http_get_json(url, self.timeout)
            if not isinstance(data, dict) or data.get("retCode") != 0:
                msg = data.get("retMsg") if isinstance(data, dict) else ""
                raise MarketDataError(str(msg or "unerwartete Antwort"))
            result = data.get("result") or {}
            raw = result.get("list") if isinstance(result, dict) else None
            if not isinstance(raw, list):
                raise MarketDataError("unerwartete Antwort")
            rows = [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in reversed(raw) if isinstance(r, list) and len(r) >= 6]
            page = _build_candles(rows)
            if not page:
                break
            for candle in page:
                collected[candle.time] = candle
            if progress is not None:
                progress(min(1.0, len(collected) / total))
            last_time = max(candle.time for candle in page)
            if last_time + step <= cursor or len(rows) < 1000:
                break
            cursor = last_time + 1
        return self._finish_range(collected, start, step, end)


PROVIDERS: dict[str, type[MarketDataProvider]] = {
    BinanceProvider.key: BinanceProvider,
    OkxProvider.key: OkxProvider,
    BybitProvider.key: BybitProvider,
}


def build_providers(keys: list[str], timeout: float = 8.0) -> list[MarketDataProvider]:
    providers: list[MarketDataProvider] = []
    for key in keys:
        cls = PROVIDERS.get(str(key).lower())
        if cls is not None:
            providers.append(cls(timeout=timeout))
    if not providers:
        providers = [cls(timeout=timeout) for cls in (BinanceProvider, OkxProvider, BybitProvider)]
    return providers


class MarketDataClient:
    """Fragt die bevorzugte Quelle ab und wechselt bei Fehlern automatisch zur nächsten."""

    def __init__(self, providers: list[MarketDataProvider]) -> None:
        if not providers:
            raise ValueError("Mindestens eine Datenquelle nötig")
        self.providers = list(providers)
        self._preferred = 0

    def fetch(self, symbol: str, timeframe: str, limit: int = 300) -> tuple[list[Candle], str]:
        """Gibt (Kerzen, Name der Quelle) zurück oder wirft MarketDataError."""
        n = len(self.providers)
        order = [(self._preferred + i) % n for i in range(n)]
        errors: list[str] = []
        for idx in order:
            provider = self.providers[idx]
            try:
                candles = provider.fetch(symbol, timeframe, limit)
                if len(candles) < 2:
                    raise MarketDataError("zu wenige Kerzen erhalten")
                self._preferred = idx
                return candles, provider.label
            except Exception as exc:  # jede Quelle darf scheitern, die nächste übernimmt
                errors.append(f"{provider.label}: {exc}")
        raise MarketDataError(" | ".join(errors))

    def fetch_history(
        self,
        symbol: str,
        timeframe: str,
        start_ms: int,
        end_ms: int,
        progress: ProgressFn | None = None,
        cancel=None,
    ) -> tuple[list[Candle], str]:
        """Lädt historische, abgeschlossene Kerzen seitenweise; gibt (Kerzen, Name der Quelle) zurück."""
        n = len(self.providers)
        order = [(self._preferred + i) % n for i in range(n)]
        errors: list[str] = []
        for idx in order:
            if _cancelled(cancel):
                break
            provider = self.providers[idx]
            try:
                candles = provider.fetch_range(symbol, timeframe, start_ms, end_ms, progress=progress, cancel=cancel)
                if _cancelled(cancel):
                    return [], provider.label
                if len(candles) < 2:
                    raise MarketDataError("zu wenige Kerzen erhalten")
                self._preferred = idx
                return candles, provider.label
            except Exception as exc:  # jede Quelle darf scheitern, die nächste übernimmt
                errors.append(f"{provider.label}: {exc}")
        if _cancelled(cancel):
            return [], ""
        raise MarketDataError(" | ".join(errors))
