"""Kleine Hilfsfunktionen für Zeit und deutsche Zahlenformatierung."""

from __future__ import annotations

import re
import urllib.parse
from datetime import date, datetime


def lm_url_problem(url: str | None) -> str:
    """Prüft eine LM-Studio-Adresse. Liefert "" wenn sie brauchbar ist, sonst eine klare Meldung."""
    raw = str(url or "").strip()
    if not raw:
        return "Bitte eine Adresse eintragen (z. B. http://127.0.0.1:1234/v1)."
    if len(raw) > 300:
        return "Die Adresse ist zu lang (höchstens 300 Zeichen)."
    if any(ch.isspace() or ord(ch) < 32 for ch in raw):
        return "Die Adresse darf keine Leerzeichen oder Steuerzeichen enthalten."
    value = raw.rstrip("/")
    scheme = re.match(r"^([a-z][a-z0-9+.-]*)://", value, re.IGNORECASE)
    if scheme and scheme.group(1).lower() not in ("http", "https"):
        return "Die Adresse muss mit http:// oder https:// beginnen (z. B. http://127.0.0.1:1234/v1)."
    if re.fullmatch(r"https?:/?", value, re.IGNORECASE):
        return "Die Adresse braucht einen Host, z. B. http://127.0.0.1:1234/v1."
    if not re.match(r"^https?://", value, re.IGNORECASE):
        value = "http://" + value
    if not re.search(r"/v\d+$", value):
        value += "/v1"
    try:
        parts = urllib.parse.urlsplit(value)
        port = parts.port
    except ValueError:
        return "Die Adresse ist ungültig (z. B. http://127.0.0.1:1234/v1)."
    if parts.scheme.lower() not in ("http", "https"):
        return "Die Adresse muss mit http:// oder https:// beginnen (z. B. http://127.0.0.1:1234/v1)."
    if not parts.hostname:
        return "Die Adresse braucht einen Host, z. B. http://127.0.0.1:1234/v1."
    if port is not None and not (1 <= port <= 65535):
        return "Der Port in der Adresse muss zwischen 1 und 65535 liegen."
    return ""


def local_dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000.0)


def local_date(ms: int) -> date:
    return local_dt(ms).date()


def _de_int(value: int) -> str:
    return f"{value:,}".replace(",", ".")


def fmt_eur(value: float, signed: bool = False) -> str:
    """Euro mit deutschem Format, z. B. ``-1.234,56 €``."""
    if round(value, 2) == 0:
        value = 0.0
    number = f"{abs(value):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    if value < 0:
        return f"-{number} €"
    if signed and value > 0:
        return f"+{number} €"
    return f"{number} €"


def fmt_fee(value: float) -> str:
    """Gebühren mit vier Nachkommastellen, weil sie bei 1 € Einsatz sehr klein sind."""
    if abs(value) >= 10:
        return fmt_eur(value)
    if round(value, 4) == 0:
        value = 0.0
    number = f"{abs(value):.4f}".replace(".", ",")
    return ("-" if value < 0 else "") + number + " €"


def fmt_number(value: float, decimals: int = 2, signed: bool = False) -> str:
    if round(value, decimals) == 0:
        value = 0.0
    text = f"{abs(value):,.{decimals}f}".replace(",", "_").replace(".", ",").replace("_", ".")
    if value < 0:
        return f"-{text}"
    if signed and value > 0:
        return f"+{text}"
    return text


def price_decimals(price: float) -> int:
    ap = abs(price)
    if ap >= 100:
        return 2
    if ap >= 1:
        return 4
    return 5


def fmt_price(price: float) -> str:
    return fmt_number(price, price_decimals(price))


def fmt_qty(qty: float) -> str:
    text = f"{qty:.6f}".rstrip("0").rstrip(".")
    if "." not in text:
        text += ".00"
    return text.replace(".", ",")


def fmt_pct(value: float, signed: bool = False) -> str:
    return fmt_number(value, 2, signed=signed) + " %"


def fmt_time(ms: int) -> str:
    return local_dt(ms).strftime("%H:%M:%S")


def fmt_datetime(ms: int) -> str:
    return local_dt(ms).strftime("%d.%m.%Y %H:%M:%S")


def fmt_daytime(ms: int) -> str:
    return local_dt(ms).strftime("%d.%m. %H:%M:%S")


def fmt_short(ms: int) -> str:
    return local_dt(ms).strftime("%d.%m. %H:%M")


def fmt_date(ms: int) -> str:
    return local_dt(ms).strftime("%d.%m.%Y")


def fmt_clock(ts_seconds: float) -> str:
    return datetime.fromtimestamp(ts_seconds).strftime("%H:%M:%S")
