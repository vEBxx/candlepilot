"""Sicherheits-Gate und Moduswechsel zwischen Testmodus (Spielgeld) und Live-Modus (Echtgeld).

Live ist ab Werk AUS und lässt sich nur einschalten, wenn ALLE Bedingungen erfüllt sind:
1. Börsenschlüssel (API Key + Secret, bei OKX zusätzlich Passphrase) sind sicher gespeichert.
2. Ein ehrlicher Backtest mit den aktuellen Einstellungen wurde bestanden
   (Testabschnitt nach Kosten positiv, nicht schlechter als Buy and Hold, keine Warnung).
3. Ausdrückliche Bestätigung durch den Nutzer (im Dialog „LIVE“ eintippen; ``confirmed=True``).
4. Die Risiko-Limits sind gesetzt und bestätigt.
Zusätzlich darf keine offene Papier-Position bestehen, sonst bleibt Live gesperrt.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from .backtest import backtest_signature
from .config import AppConfig
from .exchange import make_exchange
from .secrets import EXCHANGE_LABELS, SecretInfo, SecretStore

STAKE_MAX = 50.0
# Mindestordergröße (USDT) je Börse für Spot-Market-Orders – Richtwert, echter Wert kommt aus der Exchange-Info
MIN_NOTIONAL_BY_EXCHANGE = {"binance": 5.0, "okx": 5.0}


def order_size_problem(config: AppConfig, info: dict, price: float | None = None) -> tuple[bool, str]:
    """Prüft Einsatz gegen Mindestnotional und Mindestmenge der Börse.

    Liefert (ok, Problemtext). Bei zu kleinem Einsatz enthält der Text einen konkreten Vorschlag.
    """
    stake = float(config.stake_eur)
    min_notional = float(info.get("min_notional", 0.0) or 0.0)
    min_qty = float(info.get("min_qty", 0.0) or 0.0)
    if min_notional > 0 and stake + 1e-9 < min_notional:
        return False, (
            f"Einsatz {stake:.2f} € liegt unter der Mindestordergröße der Börse ({min_notional:.2f} USDT). "
            f"Für Live bitte Einsatz auf mindestens {min_notional:.2f} € erhöhen."
        )
    if min_qty > 0 and price is not None and price > 0:
        qty = stake / float(price)
        if qty + 1e-12 < min_qty:
            need = max(min_qty * float(price), min_notional)
            return False, (
                f"Einsatz {stake:.2f} € ergibt {qty:.8f} Einheiten und liegt unter der Mindestmenge "
                f"von {min_qty:.8f}. Für Live bitte Einsatz auf mindestens {need:.2f} € erhöhen."
            )
    return True, ""
STOP_LOSS_MAX = 20.0
TAKE_PROFIT_MAX = 50.0
DAILY_LOSS_MAX = 1000.0


def validate_risk_limits(config: AppConfig) -> tuple[bool, str]:
    """Prüft, ob die Risiko-Limits gesetzt und plausibel sind. Liefert (ok, Text)."""
    problems: list[str] = []
    if not (0.0 < config.stake_eur <= STAKE_MAX):
        problems.append(f"Einsatz muss zwischen 0 und {STAKE_MAX:g} € liegen")
    if not (0.0 < config.stop_loss_pct <= STOP_LOSS_MAX):
        problems.append(f"Stop-Loss muss zwischen 0 und {STOP_LOSS_MAX:g} % liegen")
    if not (0.0 < config.take_profit_pct <= TAKE_PROFIT_MAX):
        problems.append(f"Take-Profit muss zwischen 0 und {TAKE_PROFIT_MAX:g} % liegen")
    if not (0.0 < config.max_daily_loss_eur <= DAILY_LOSS_MAX):
        problems.append(f"Tagesverlust-Grenze muss zwischen 0 und {DAILY_LOSS_MAX:g} € liegen")
    if int(config.max_trades_per_hour) < 1:
        problems.append("Stundenlimit muss mindestens 1 sein")
    if int(config.max_trades_per_day) < 1:
        problems.append("Tageslimit muss mindestens 1 sein")
    if problems:
        return False, "Risiko-Limits fehlen oder sind ungültig: " + "; ".join(problems) + "."
    text = (
        f"Einsatz {config.stake_eur:.2f} € · Stop-Loss {config.stop_loss_pct:g} % · "
        f"Take-Profit {config.take_profit_pct:g} % · Tagesverlust {config.max_daily_loss_eur:.2f} € · "
        f"{int(config.max_trades_per_hour)}/Stunde · {int(config.max_trades_per_day)}/Tag"
    )
    return True, text


@dataclass(frozen=True)
class GateItem:
    key: str
    title: str
    ok: bool
    detail: str


@dataclass(frozen=True)
class LiveGateResult:
    ok: bool
    items: tuple[GateItem, ...]

    @property
    def missing(self) -> tuple[GateItem, ...]:
        return tuple(item for item in self.items if not item.ok)


def evaluate_live_gate(
    config: AppConfig,
    secret_store: SecretStore,
    *,
    confirmed: bool = False,
    open_paper_position: bool = False,
    exchange_info: dict | None = None,
) -> LiveGateResult:
    """Prüft alle Bedingungen für den Live-Modus und nennt genau, was fehlt."""
    items: list[GateItem] = []

    # 1. Börsenschlüssel
    exchange = str(config.live_exchange or "").lower()
    label = EXCHANGE_LABELS.get(exchange, exchange or "keine Börse gewählt")
    try:
        info: SecretInfo = secret_store.describe(exchange) if exchange in EXCHANGE_LABELS else SecretInfo(False)
    except Exception:
        info = SecretInfo(False)
    if exchange in EXCHANGE_LABELS and info.configured:
        parts = f"Key {info.key_masked} · Secret {info.secret_masked}"
        if exchange == "okx" and info.passphrase_masked:
            parts += f" · Passphrase {info.passphrase_masked}"
        items.append(GateItem("keys", "Börsenschlüssel", True, f"{label}: {parts} sicher gespeichert."))
    else:
        if exchange not in EXCHANGE_LABELS:
            detail = "Keine Börse gewählt – in den Einstellungen Binance Spot oder OKX Spot wählen und Schlüssel eintragen."
        elif exchange == "okx" and info.key_masked and not info.configured:
            detail = "OKX: API-Passphrase fehlt noch – in den Einstellungen eintragen."
        else:
            detail = f"{label}: keine Schlüssel gespeichert – API Key und Secret in den Einstellungen eintragen (nur Handelsrechte, keine Auszahlungsrechte)."
        items.append(GateItem("keys", "Börsenschlüssel", False, detail))

    # 2. Bestandener ehrlicher Backtest mit den aktuellen Einstellungen
    signature = backtest_signature(config)
    if config.backtest_pass_signature and config.backtest_pass_signature == signature and config.backtest_pass_time > 0:
        when = time.strftime("%d.%m.%Y %H:%M", time.localtime(config.backtest_pass_time / 1000.0))
        summary = f" – {config.backtest_pass_summary}" if config.backtest_pass_summary else ""
        items.append(GateItem("backtest", "Bestandener Backtest", True, f"Bestanden am {when} mit den aktuellen Einstellungen{summary}."))
    elif config.backtest_pass_signature:
        items.append(
            GateItem(
                "backtest", "Bestandener Backtest", False,
                "Die Einstellungen haben sich seit dem bestandenen Backtest geändert – bitte unter „Backtest“ mit den aktuellen Einstellungen neu starten.",
            )
        )
    else:
        items.append(
            GateItem(
                "backtest", "Bestandener Backtest", False,
                "Noch kein bestandener Backtest – unter „Backtest“ starten. Nötig: Testabschnitt nach Kosten positiv, nicht schlechter als Buy and Hold, keine Warnung.",
            )
        )

    # 3. Risiko-Limits
    limits_ok, limits_text = validate_risk_limits(config)
    if not limits_ok:
        items.append(GateItem("limits", "Risiko-Limits", False, limits_text))
    elif not config.risk_limits_confirmed:
        items.append(
            GateItem(
                "limits", "Risiko-Limits", False,
                f"{limits_text} – der Haken „Risiko-Limits geprüft und gesetzt“ in den Einstellungen fehlt noch.",
            )
        )
    else:
        items.append(GateItem("limits", "Risiko-Limits", True, f"{limits_text} – bestätigt."))

    # 3b. Mindestordergröße (nur wenn Börsen-Info vorliegt; UI/activate_live liefern sie)
    if exchange in EXCHANGE_LABELS and exchange_info is not None:
        order_info = {"min_notional": MIN_NOTIONAL_BY_EXCHANGE.get(exchange, 5.0)}
        for key, value in dict(exchange_info).items():
            if value:
                order_info[key] = value
        size_ok, problem = order_size_problem(config, order_info)
        if size_ok:
            items.append(
                GateItem(
                    "size", "Mindestordergröße", True,
                    f"Einsatz {config.stake_eur:.2f} € erfüllt die Mindestordergröße ({order_info['min_notional']:.2f} USDT).",
                )
            )
        else:
            items.append(GateItem("size", "Mindestordergröße", False, problem))

    # 4. Keine offene Papier-Position
    if open_paper_position:
        items.append(
            GateItem(
                "position", "Keine offene Papier-Position", False,
                "Es ist noch eine Papier-Position offen – bitte zuerst schließen (Position schliessen oder Not-Aus).",
            )
        )
    else:
        items.append(GateItem("position", "Keine offene Papier-Position", True, "Keine offene Papier-Position."))

    # 5. Ausdrückliche Bestätigung („LIVE“ eintippen)
    if confirmed:
        items.append(GateItem("confirm", "Bestätigung", True, "„LIVE“ wurde eingetippt – echtes Geld wird riskiert."))
    else:
        items.append(GateItem("confirm", "Bestätigung", False, "Beim Einschalten muss „LIVE“ eingetippt werden."))

    return LiveGateResult(ok=all(item.ok for item in items), items=tuple(items))


def _gate_text(gate: LiveGateResult) -> str:
    return "\n".join(f"• {item.title}: {item.detail}" for item in gate.missing)


def activate_live(
    config: AppConfig,
    secret_store: SecretStore,
    engine,
    audit,
    *,
    confirmed: bool,
    now_ms: int,
    exchange_factory=None,
    allow_existing_position: bool = False,
    defer_reconcile: bool = False,
) -> tuple[bool, str]:
    """Schaltet in den Live-Modus, wenn das Gate offen ist.

    Baut den Börsen-Client, gleicht die Position mit der Börse ab (außer ``defer_reconcile``)
    und setzt ``config.trading_mode = "live"``. Bei jedem Fehler bleibt der Testmodus aktiv.
    Gibt ``(ok, Meldung)`` zurück.
    """
    factory = exchange_factory or make_exchange
    open_paper = engine.open_trade is not None and engine.mode == "test" and not allow_existing_position
    gate = evaluate_live_gate(config, secret_store, confirmed=confirmed, open_paper_position=open_paper)
    if not gate.ok:
        message = "Live-Modus bleibt gesperrt. Es fehlt noch:\n" + _gate_text(gate)
        if audit is not None:
            missing = "; ".join(f"{item.title}: {item.detail}" for item in gate.missing)
            audit.log("mode_change", "test", "denied", f"Live-Modus gesperrt – {missing}")
        return False, message

    keys = secret_store.get_keys(config.live_exchange)
    if keys is None:
        message = "Live-Modus bleibt gesperrt: Die Schlüssel konnten nicht gelesen werden."
        if audit is not None:
            audit.log("mode_change", "test", "denied", message)
        return False, message
    try:
        exchange = factory(config.live_exchange, keys[0], keys[1], keys[2], timeout=10.0)
    except Exception as exc:
        message = f"Börsen-Client konnte nicht eingerichtet werden: {exc}"
        if audit is not None:
            audit.log("mode_change", "test", "error", message)
        return False, message

    # Mindestmenge/-notional der Börse beachten: keine Order, die die Börse ablehnen würde
    getter = getattr(exchange, "min_order_info", None)
    if callable(getter):
        try:
            order_info = getter(config.symbol)
        except Exception:
            order_info = {"min_notional": MIN_NOTIONAL_BY_EXCHANGE.get(str(config.live_exchange).lower(), 5.0)}
        if isinstance(order_info, dict):
            merged = {"min_notional": MIN_NOTIONAL_BY_EXCHANGE.get(str(config.live_exchange).lower(), 5.0)}
            for key, value in order_info.items():
                if value:
                    merged[key] = value
            size_ok, problem = order_size_problem(config, merged)
            if not size_ok:
                message = "Live-Modus bleibt gesperrt. Es fehlt noch:\n• Mindestordergröße: " + problem
                if audit is not None:
                    audit.log("mode_change", "test", "denied", f"Live-Modus gesperrt – {problem}")
                return False, message

    previous_mode, previous_exchange = engine.mode, engine.exchange
    engine.exchange = exchange
    engine.mode = "live"
    engine.last_live_error = ""
    engine._live_exit_blocked = False
    engine.live_needs_reconcile = True
    if defer_reconcile:
        config.trading_mode = "live"
        if audit is not None:
            audit.log(
                "mode_change", "live", "ok",
                f"Live-Modus beim Start wiederhergestellt ({EXCHANGE_LABELS.get(config.live_exchange, config.live_exchange)}); "
                "Abgleich mit der Börse läuft vor dem ersten Handel",
            )
        return True, "Abgleich mit der Börse läuft mit den ersten Kursdaten."

    ok, msg = engine.reconcile_live(int(now_ms))
    if not ok:
        engine.mode = previous_mode
        engine.exchange = previous_exchange
        engine.live_needs_reconcile = False
        engine.last_live_error = ""
        if audit is not None:
            audit.log("mode_change", "test", "error", f"Live-Modus nicht aktiviert: {msg}")
        return False, msg + "\n\nDer Modus bleibt Testmodus (Spielgeld)."

    config.trading_mode = "live"
    if audit is not None:
        audit.log(
            "mode_change", "live", "ok",
            f"Live-Modus eingeschaltet ({EXCHANGE_LABELS.get(config.live_exchange, config.live_exchange)}). {msg}",
        )
    return True, msg


def deactivate_live(config: AppConfig, engine, audit, *, now_ms: int | None = None) -> tuple[bool, str]:
    """Zurück in den Testmodus. Nur ohne offene Position, damit keine echte Position unbeaufsichtigt bleibt."""
    if engine.open_trade is not None:
        message = (
            "Es ist noch eine Live-Position offen. Bitte zuerst „Position schliessen“ drücken "
            "oder den Not-Aus nutzen – dann zurück in den Testmodus."
        )
        if audit is not None:
            audit.log("mode_change", "live", "denied", message)
        return False, message
    engine.exchange = None
    engine.mode = "test"
    engine.live_needs_reconcile = False
    engine.last_live_error = ""
    engine._live_exit_blocked = False
    config.trading_mode = "test"
    if audit is not None:
        audit.log("mode_change", "test", "ok", "Zurück in den Testmodus gewechselt (Spielgeld)")
    return True, "Testmodus aktiv – es wird nur Spielgeld verwendet."


def restore_live_on_startup(
    config: AppConfig,
    secret_store: SecretStore,
    engine,
    audit,
    *,
    now_ms: int,
    exchange_factory=None,
) -> tuple[bool, str]:
    """Stellt einen zuvor eingeschalteten Live-Modus beim Start wieder her.

    Das Gate wird erneut geprüft (Schlüssel, Backtest-Signatur, Risiko-Limits). Schlägt etwas
    fehl, bleibt der Testmodus aktiv und die Meldung nennt den Grund. Der Abgleich mit der Börse
    läuft vor dem ersten Handel, sobald Kursdaten da sind.
    """
    if config.trading_mode != "live":
        return False, ""
    ok, msg = activate_live(
        config, secret_store, engine, audit,
        confirmed=True, now_ms=now_ms, exchange_factory=exchange_factory,
        allow_existing_position=True, defer_reconcile=True,
    )
    if not ok:
        config.trading_mode = "test"
        return False, "Live-Modus beim Start nicht aktiviert – Testmodus bleibt aktiv.\n" + msg
    return True, msg
