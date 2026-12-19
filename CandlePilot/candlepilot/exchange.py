"""Börsen-Client für echte Spot-Market-Orders (Binance Spot, OKX Spot).

Nur Standardbibliothek (urllib, hmac, hashlib). Schlüssel werden nur in den Anfrage-Headern
verwendet und nie in Fehlermeldungen, Logs oder Ausnahmen geschrieben.
Kein automatischer Wiederholungsversuch: Bei Fehler oder Zeitüberschreitung meldet der Client
den Fehler, die Position bleibt unverändert und der Abgleich mit der Börse klärt den Stand.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

BINANCE_BASE = "https://api.binance.com"
OKX_BASE = "https://www.okx.com"


class ExchangeError(Exception):
    """Fehler bei der Börsen-Anfrage. ``kind``: rejected, timeout, connection, bad_response, not_filled."""

    def __init__(self, message: str, kind: str = "error") -> None:
        super().__init__(message)
        self.message = str(message)
        self.kind = kind


@dataclass(frozen=True)
class Fill:
    order_id: str
    filled_qty: float          # Menge in Basiswährung (z. B. BTC)
    avg_price: float           # Durchschnittspreis in Quote (z. B. USDT)
    quote_amount: float        # gezahlter (Kauf) bzw. erhaltener (Verkauf) Quote-Betrag ohne Gebühr
    fee_quote: float = 0.0     # Gebühr in Quote-Währung, falls die Börse sie so abrechnet
    status: str = "FILLED"
    partial: bool = False


def _fmt(value: float, decimals: int = 8) -> str:
    text = f"{float(value):.{decimals}f}".rstrip("0").rstrip(".")
    return text or "0"


def _split_symbol(symbol: str) -> tuple[str, str]:
    """'BTC/USDT' oder 'BTCUSDT' → ('BTC', 'USDT')."""
    text = str(symbol or "").upper().replace("-", "/")
    if "/" in text:
        base, quote = text.split("/", 1)
        return base.strip(), quote.strip()
    for quote in ("USDT", "USDC", "BUSD", "EUR", "BTC", "ETH"):
        if text.endswith(quote) and len(text) > len(quote):
            return text[: -len(quote)], quote
    return text, "USDT"


class BaseExchange:
    name = ""
    label = ""
    key = ""

    def __init__(self, api_key: str, api_secret: str, passphrase: str = "", base_url: str | None = None, timeout: float = 10.0) -> None:
        if not api_key or not api_secret:
            raise ValueError("API-Schlüssel fehlen")
        self._api_key = str(api_key)
        self._api_secret = str(api_secret)
        self._passphrase = str(passphrase or "")
        self.base_url = (base_url or self.default_base_url).rstrip("/")
        self.timeout = float(timeout)
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    default_base_url = ""
    DEFAULT_MIN_NOTIONAL = 5.0  # USDT – typische Mindestordergröße (Binance/OKX Spot)

    def min_order_info(self, symbol: str) -> dict:
        """Mindestmenge/-notional und Lot-Size der Börse. Standard: 5 USDT Mindestnotional."""
        return {"min_notional": self.DEFAULT_MIN_NOTIONAL, "min_qty": 0.0, "qty_step": 0.0}

    def __repr__(self) -> str:  # Schlüssel nie in Ausgaben
        return f"<{type(self).__name__} base_url={self.base_url!r}>"

    def _send(self, method: str, url: str, headers: dict, body: bytes | None = None) -> dict:
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                payload = json.loads(exc.read().decode("utf-8", errors="replace"))
                detail = self._error_text(payload)
            except Exception:
                detail = ""
            message = f"Börse lehnt die Anfrage ab (HTTP {exc.code})"
            if detail:
                message += f": {detail}"
            raise ExchangeError(message, kind="rejected") from None
        except (socket.timeout, TimeoutError):
            raise ExchangeError(
                f"Börse nicht erreichbar oder Zeitüberschreitung (keine Antwort nach {self.timeout:g} s)",
                kind="timeout",
            ) from None
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise ExchangeError(
                    f"Börse nicht erreichbar oder Zeitüberschreitung (keine Antwort nach {self.timeout:g} s)",
                    kind="timeout",
                ) from None
            raise ExchangeError(
                "Börse nicht erreichbar oder Zeitüberschreitung (Verbindung fehlgeschlagen)",
                kind="connection",
            ) from None
        except OSError:
            raise ExchangeError(
                "Börse nicht erreichbar oder Zeitüberschreitung (Verbindung fehlgeschlagen)",
                kind="connection",
            ) from None
        try:
            payload = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            raise ExchangeError("Unerwartete Antwort der Börse (kein JSON)", kind="bad_response") from None
        if not isinstance(payload, dict):
            raise ExchangeError("Unerwartete Antwort der Börse", kind="bad_response")
        return payload

    def _error_text(self, payload: dict) -> str:
        return ""

    def market_buy(self, symbol: str, quote_amount: float) -> Fill:
        raise NotImplementedError

    def market_sell(self, symbol: str, base_qty: float) -> Fill:
        raise NotImplementedError

    def base_balance(self, symbol: str) -> float:
        raise NotImplementedError


class BinanceExchange(BaseExchange):
    name = "binance"
    label = "Binance Spot"
    key = "binance"
    default_base_url = BINANCE_BASE

    def _error_text(self, payload: dict) -> str:
        msg = payload.get("msg")
        code = payload.get("code")
        if msg:
            return f"{msg}" + (f" (Code {code})" if code is not None else "")
        return ""

    def _signed(self, method: str, path: str, params: dict | None = None) -> dict:
        query_params = dict(params or {})
        query_params["recvWindow"] = 5000
        query_params["timestamp"] = int(time.time() * 1000)
        query = urllib.parse.urlencode(query_params)
        signature = hmac.new(self._api_secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()
        url = f"{self.base_url}{path}?{query}&signature={signature}"
        headers = {"X-MBX-APIKEY": self._api_key, "Accept": "application/json"}
        return self._send(method, url, headers)

    def _parse_order(self, data: dict) -> Fill:
        status = str(data.get("status", "") or "").upper()
        try:
            filled_qty = float(data.get("executedQty", 0) or 0)
            quote = float(data.get("cummulativeQuoteQty", 0) or 0)
        except (TypeError, ValueError):
            raise ExchangeError("Unerwartete Order-Antwort der Börse", kind="bad_response") from None
        if filled_qty <= 0:
            raise ExchangeError(f"Börse hat die Order nicht ausgeführt (Status {status or 'unbekannt'})", kind="not_filled")
        avg_price = quote / filled_qty if quote > 0 else 0.0
        base, quote_asset = _split_symbol(data.get("symbol", "BTCUSDT"))
        fee_quote = 0.0
        for item in data.get("fills", []) or []:
            try:
                if str(item.get("commissionAsset", "")).upper() == quote_asset:
                    fee_quote += abs(float(item.get("commission", 0) or 0))
            except (TypeError, ValueError):
                continue
        partial = status != "FILLED"
        return Fill(
            order_id=str(data.get("orderId", "")),
            filled_qty=filled_qty,
            avg_price=avg_price,
            quote_amount=quote,
            fee_quote=fee_quote,
            status=status or "FILLED",
            partial=partial,
        )

    def market_buy(self, symbol: str, quote_amount: float) -> Fill:
        base, quote = _split_symbol(symbol)
        data = self._signed(
            "POST",
            "/api/v3/order",
            {
                "symbol": f"{base}{quote}",
                "side": "BUY",
                "type": "MARKET",
                "quoteOrderQty": _fmt(quote_amount, 8),
                "newOrderRespType": "FULL",
            },
        )
        return self._parse_order(data)

    def market_sell(self, symbol: str, base_qty: float) -> Fill:
        base, quote = _split_symbol(symbol)
        data = self._signed(
            "POST",
            "/api/v3/order",
            {
                "symbol": f"{base}{quote}",
                "side": "SELL",
                "type": "MARKET",
                "quantity": _fmt(base_qty, 8),
                "newOrderRespType": "FULL",
            },
        )
        return self._parse_order(data)

    def min_order_info(self, symbol: str) -> dict:
        """Liest LOT_SIZE (Mindestmenge, Schrittweite) und NOTIONAL (Mindestbetrag) aus exchangeInfo."""
        base, quote = _split_symbol(symbol)
        url = f"{self.base_url}/api/v3/exchangeInfo?symbol={base}{quote}"
        data = self._send("GET", url, {"Accept": "application/json"})
        info = {"min_notional": self.DEFAULT_MIN_NOTIONAL, "min_qty": 0.0, "qty_step": 0.0}
        rows = data.get("symbols") if isinstance(data, dict) else None
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            for flt in rows[0].get("filters", []) or []:
                if not isinstance(flt, dict):
                    continue
                kind = str(flt.get("filterType", "")).upper()
                try:
                    if kind == "LOT_SIZE":
                        info["min_qty"] = float(flt.get("minQty", 0) or 0)
                        info["qty_step"] = float(flt.get("stepSize", 0) or 0)
                    elif kind in ("NOTIONAL", "MIN_NOTIONAL"):
                        value = flt.get("minNotional", flt.get("notional", 0))
                        if float(value or 0) > 0:
                            info["min_notional"] = float(value)
                except (TypeError, ValueError):
                    continue
        return info

    def base_balance(self, symbol: str) -> float:
        base, _quote = _split_symbol(symbol)
        data = self._signed("GET", "/api/v3/account")
        for item in data.get("balances", []) or []:
            if str(item.get("asset", "")).upper() == base:
                try:
                    return float(item.get("free", 0) or 0)
                except (TypeError, ValueError):
                    return 0.0
        return 0.0


class OkxExchange(BaseExchange):
    name = "okx"
    label = "OKX Spot"
    key = "okx"
    default_base_url = OKX_BASE

    def _error_text(self, payload: dict) -> str:
        msg = payload.get("msg")
        data = payload.get("data")
        if isinstance(data, list) and data and isinstance(data[0], dict) and data[0].get("sMsg"):
            msg = data[0].get("sMsg")
        code = payload.get("code")
        if msg:
            return f"{msg}" + (f" (Code {code})" if code not in (None, "", "0") else "")
        return ""

    @staticmethod
    def _inst_id(symbol: str) -> str:
        base, quote = _split_symbol(symbol)
        return f"{base}-{quote}"

    def _signed(self, method: str, path: str, params: dict | None = None, body: dict | None = None) -> dict:
        query = ("?" + urllib.parse.urlencode(params)) if params else ""
        request_path = path + query
        body_text = json.dumps(body, separators=(",", ":")) if body is not None else ""
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{datetime.now(timezone.utc).microsecond // 1000:03d}Z"
        message = timestamp + method.upper() + request_path + body_text
        signature = base64.b64encode(
            hmac.new(self._api_secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).digest()
        ).decode("ascii")
        headers = {
            "OK-ACCESS-KEY": self._api_key,
            "OK-ACCESS-SIGN": signature,
            "OK-ACCESS-TIMESTAMP": timestamp,
            "OK-ACCESS-PASSPHRASE": self._passphrase,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        data = body_text.encode("utf-8") if body is not None else None
        payload = self._send(method, f"{self.base_url}{request_path}", headers, data)
        if str(payload.get("code", "0")) != "0":
            raise ExchangeError(f"Börse lehnt die Anfrage ab: {self._error_text(payload) or payload.get('code')}", kind="rejected")
        return payload

    def _order_detail(self, inst_id: str, order_id: str) -> dict:
        payload = self._signed("GET", "/api/v5/trade/order", {"instId": inst_id, "ordId": order_id})
        rows = payload.get("data")
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            raise ExchangeError("Unerwartete Order-Antwort der Börse", kind="bad_response")
        return rows[0]

    def _place(self, symbol: str, side: str, size: float) -> Fill:
        inst_id = self._inst_id(symbol)
        payload = self._signed(
            "POST",
            "/api/v5/trade/order",
            body={"instId": inst_id, "tdMode": "cash", "side": side, "ordType": "market", "sz": _fmt(size, 8)},
        )
        rows = payload.get("data")
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            raise ExchangeError("Unerwartete Order-Antwort der Börse", kind="bad_response")
        first = rows[0]
        if str(first.get("sCode", "0")) != "0":
            raise ExchangeError(f"Börse hat die Order abgelehnt: {first.get('sMsg') or first.get('sCode')}", kind="rejected")
        order_id = str(first.get("ordId", ""))
        detail = self._order_detail(inst_id, order_id)
        state = str(detail.get("state", "") or "").lower()
        try:
            filled_qty = float(detail.get("accFillSz", 0) or 0)
            avg_price = float(detail.get("avgPx", 0) or detail.get("fillPx", 0) or 0)
        except (TypeError, ValueError):
            raise ExchangeError("Unerwartete Order-Antwort der Börse", kind="bad_response") from None
        if filled_qty <= 0:
            raise ExchangeError(f"Börse hat die Order nicht ausgeführt (Status {state or 'unbekannt'})", kind="not_filled")
        _base, quote_asset = _split_symbol(symbol)
        fee_quote = 0.0
        try:
            fee = abs(float(detail.get("fee", 0) or 0))
            if str(detail.get("feeCcy", "")).upper() == quote_asset:
                fee_quote = fee
        except (TypeError, ValueError):
            fee_quote = 0.0
        quote_amount = filled_qty * avg_price if avg_price > 0 else 0.0
        partial = state == "partially_filled"
        return Fill(
            order_id=order_id,
            filled_qty=filled_qty,
            avg_price=avg_price,
            quote_amount=quote_amount,
            fee_quote=fee_quote,
            status=state.upper() or "FILLED",
            partial=partial,
        )

    def market_buy(self, symbol: str, quote_amount: float) -> Fill:
        # OKX Spot Market-Buy: sz ist der Quote-Betrag (z. B. USDT)
        return self._place(symbol, "buy", quote_amount)

    def market_sell(self, symbol: str, base_qty: float) -> Fill:
        # OKX Spot Market-Sell: sz ist die Basis-Menge (z. B. BTC)
        return self._place(symbol, "sell", base_qty)

    def min_order_info(self, symbol: str) -> dict:
        """Liest Mindestmenge (minSz) und Lot-Size (lotSz) aus den OKX-Spot-Instrumenten."""
        inst = self._inst_id(symbol)
        url = f"{self.base_url}/api/v5/public/instruments?instType=SPOT&instId={inst}"
        payload = self._send("GET", url, {"Accept": "application/json"})
        info = {"min_notional": self.DEFAULT_MIN_NOTIONAL, "min_qty": 0.0, "qty_step": 0.0}
        rows = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            row = rows[0]
            try:
                info["min_qty"] = float(row.get("minSz", 0) or 0)
                info["qty_step"] = float(row.get("lotSz", 0) or 0)
                value = float(row.get("minNotional", 0) or 0)
                if value > 0:
                    info["min_notional"] = value
            except (TypeError, ValueError):
                pass
        return info

    def base_balance(self, symbol: str) -> float:
        base, _quote = _split_symbol(symbol)
        payload = self._signed("GET", "/api/v5/account/balance")
        rows = payload.get("data")
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            return 0.0
        for item in rows[0].get("details", []) or []:
            if str(item.get("ccy", "")).upper() == base:
                try:
                    return float(item.get("availBal", 0) or item.get("eq", 0) or 0)
                except (TypeError, ValueError):
                    return 0.0
        return 0.0


def make_exchange(name: str, api_key: str, api_secret: str, passphrase: str = "", base_url: str | None = None, timeout: float = 10.0) -> BaseExchange:
    key = str(name or "").lower()
    if key == "binance":
        return BinanceExchange(api_key, api_secret, passphrase, base_url=base_url, timeout=timeout)
    if key == "okx":
        return OkxExchange(api_key, api_secret, passphrase, base_url=base_url, timeout=timeout)
    raise ValueError("Unbekannte Börse")
