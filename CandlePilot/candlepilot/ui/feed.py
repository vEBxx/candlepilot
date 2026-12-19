"""Hintergrund-Threads für Netzwerk (Live-Kerzen und KI-Verbindungstest; blockiert nie die Oberfläche)."""

from __future__ import annotations

import threading
import time

from PySide6.QtCore import QThread, Signal as QtSignal

from ..backtest import BacktestCancelled, BacktestError, run_backtest
from ..lmstudio import LmStudioClient
from ..market_data import MarketDataClient, MarketDataError
from ..updater import (
    UpdateCancelled,
    UpdateError,
    check_for_update,
    download_package,
    install_package,
)


class FeedWorker(QThread):
    candlesReady = QtSignal(str, str, object, str)   # symbol, timeframe, kerzen, quelle
    failed = QtSignal(str, str, str)                  # symbol, timeframe, fehlermeldung

    def __init__(self, client: MarketDataClient, poll_seconds: float = 2.0, parent=None) -> None:
        super().__init__(parent)
        self._client = client
        self._poll = max(0.5, float(poll_seconds))
        self._lock = threading.Lock()
        self._symbol = ""
        self._timeframe = ""
        self._stop = False
        self._wake = threading.Event()

    def request(self, symbol: str, timeframe: str) -> None:
        with self._lock:
            self._symbol = symbol
            self._timeframe = timeframe
        self._wake.set()

    def stop(self) -> None:
        self._stop = True
        self._wake.set()

    def run(self) -> None:  # noqa: D401
        while not self._stop:
            with self._lock:
                symbol, timeframe = self._symbol, self._timeframe
            if symbol and timeframe:
                try:
                    candles, label = self._client.fetch(symbol, timeframe, 300)
                    if not self._stop:
                        self.candlesReady.emit(symbol, timeframe, candles, label)
                except Exception as exc:  # Fehler melden, Schleife läuft weiter
                    if not self._stop:
                        self.failed.emit(symbol, timeframe, str(exc))
            self._wake.wait(self._poll)
            self._wake.clear()


class LmTestWorker(QThread):
    """Prüft im Hintergrund, ob LM Studio erreichbar ist und welches Modell antwortet."""

    done = QtSignal(bool, str, str)  # ok, Meldung, Modell

    def __init__(self, base_url: str, model: str, timeout: float, parent=None) -> None:
        super().__init__(parent)
        self._base_url = base_url
        self._model = model
        self._timeout = timeout

    def run(self) -> None:  # noqa: D401
        try:
            result = LmStudioClient(self._base_url, self._model, self._timeout).check()
            self.done.emit(result.ok, result.message, result.model)
        except Exception as exc:  # Absturzschutz: Fehler nur als Meldung anzeigen
            self.done.emit(False, f"Unerwarteter Fehler beim Verbindungstest: {exc}", "")


class BacktestWorker(QThread):
    """Holt historische Kerzen und rechnet den Backtest im Hintergrund (Oberfläche bleibt bedienbar)."""

    progress = QtSignal(int, str)   # Prozent 0..100, Text
    done = QtSignal(object)         # BacktestReport
    failed = QtSignal(str)
    cancelled = QtSignal()

    def __init__(
        self,
        client: MarketDataClient,
        config,
        symbol: str,
        timeframe: str,
        start_ms: int,
        end_ms: int,
        slippage_pct: float,
        folds: int,
        ai_check_limit: int,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._config = config
        self._symbol = symbol
        self._timeframe = timeframe
        self._start_ms = int(start_ms)
        self._end_ms = int(end_ms)
        self._slippage_pct = float(slippage_pct)
        self._folds = int(folds)
        self._ai_limit = int(ai_check_limit)
        self._cancel = threading.Event()
        self._last_pct = -1
        self._last_text = ""
        self._last_emit = 0.0
        self._t0 = 0.0

    def cancel(self) -> None:
        self._cancel.set()

    def _emit(self, pct: int, text: str, force: bool = False) -> None:
        now = time.monotonic()
        if force or pct != self._last_pct or (text != self._last_text and now - self._last_emit > 0.15) or now - self._last_emit > 0.5:
            self._last_pct = pct
            self._last_text = text
            self._last_emit = now
            self.progress.emit(int(pct), text)

    def run(self) -> None:  # noqa: D401
        self._t0 = time.monotonic()
        try:
            self._emit(2, "Verbinde mit der Börse …", force=True)

            def fetch_progress(frac: float) -> None:
                value = max(0.0, min(1.0, float(frac)))
                self._emit(4 + int(value * 26), "Lade historische Kerzen …")

            candles, label = self._client.fetch_history(
                self._symbol, self._timeframe, self._start_ms, self._end_ms,
                progress=fetch_progress, cancel=self._cancel,
            )
            if self._cancel.is_set():
                self.cancelled.emit()
                return
            if not candles:
                self.failed.emit("Die Börse hat keine historischen Kerzen für diesen Zeitraum geliefert.")
                return
            self._emit(30, f"{len(candles)} Kerzen geladen ({label}) – simuliere …", force=True)

            def sim_progress(frac: float, text: str) -> None:
                value = max(0.0, min(1.0, float(frac)))
                self._emit(30 + int(value * 69), text)

            report = run_backtest(
                candles, self._config, self._symbol, self._timeframe,
                slippage_pct=self._slippage_pct, provider=label, folds=self._folds,
                ai_check_limit=self._ai_limit, cancel=self._cancel, progress=sim_progress,
            )
            if self._cancel.is_set():
                self.cancelled.emit()
                return
            self._emit(100, "Fertig", force=True)
            self.done.emit(report)
        except BacktestCancelled:
            self.cancelled.emit()
        except MarketDataError as exc:
            self.failed.emit(f"Börse nicht erreichbar: {exc}")
        except BacktestError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # Absturzschutz: Meldung statt Absturz
            self.failed.emit(f"Unerwarteter Fehler beim Backtest: {exc}")


class UpdateCheckWorker(QThread):
    """Prüft im Hintergrund die Update-Quelle (Oberfläche bleibt bedienbar)."""

    done = QtSignal(object)  # UpdateCheckResult

    def __init__(self, source: str, current_version: str, timeout: float = 15.0, parent=None) -> None:
        super().__init__(parent)
        self._source = source
        self._current = current_version
        self._timeout = timeout

    def run(self) -> None:  # noqa: D401
        try:
            result = check_for_update(self._source, self._current, timeout=self._timeout)
        except Exception as exc:  # Absturzschutz
            from ..updater import UpdateCheckResult

            result = UpdateCheckResult("error", f"Unerwarteter Fehler bei der Update-Prüfung: {exc}", self._current)
        self.done.emit(result)


class UpdateDownloadWorker(QThread):
    """Lädt das Update-Paket mit Fortschritt; abbrechbar über ``cancel()``."""

    progress = QtSignal(int)   # Prozent 0..100
    done = QtSignal(str)       # Pfad der Datei
    failed = QtSignal(str)
    cancelled = QtSignal()

    def __init__(self, manifest: dict, manifest_url: str, source: str, dest_path, timeout: float = 15.0, parent=None) -> None:
        super().__init__(parent)
        self._manifest = manifest
        self._manifest_url = manifest_url
        self._source = source
        self._dest = dest_path
        self._timeout = timeout
        self._cancel = threading.Event()
        self._last_pct = -1

    def cancel(self) -> None:
        self._cancel.set()

    def _on_progress(self, done: int, total: int) -> None:
        pct = min(100, int(done * 100 / total)) if total and total > 0 else 0
        if pct != self._last_pct:
            self._last_pct = pct
            self.progress.emit(pct)

    def run(self) -> None:  # noqa: D401
        try:
            path = download_package(
                self._manifest, self._manifest_url, self._source, self._dest,
                progress=self._on_progress, cancel=self._cancel, timeout=self._timeout,
            )
            if self._cancel.is_set():
                self.cancelled.emit()
                return
            self.progress.emit(100)
            self.done.emit(str(path))
        except UpdateCancelled:
            self.cancelled.emit()
        except UpdateError as exc:
            self.failed.emit(exc.message)
        except Exception as exc:  # Absturzschutz
            self.failed.emit(f"Unerwarteter Fehler beim Download: {exc}")


class UpdateInstallWorker(QThread):
    """Entpackt das Paket, führt den Health-Check aus und schaltet den Zeiger um."""

    done = QtSignal(object)   # Ergebnis-Dict aus install_package
    failed = QtSignal(str)

    def __init__(self, zip_path: str, version: str, install_root, python_exe: str | None = None, parent=None) -> None:
        super().__init__(parent)
        self._zip = zip_path
        self._version = version
        self._root = install_root
        self._py = python_exe

    def run(self) -> None:  # noqa: D401
        try:
            result = install_package(self._zip, self._version, self._root, python_exe=self._py)
            self.done.emit(result)
        except UpdateError as exc:
            self.failed.emit(exc.message)
        except Exception as exc:  # Absturzschutz
            self.failed.emit(f"Unerwarteter Fehler bei der Installation: {exc}")


class PretrainWorker(QThread):
    """KI-Vortraining im Hintergrund: lädt alte Kerzen, fragt das Modell, speichert Fortschritt."""

    progress = QtSignal(int, int, object)   # fertig, gesamt, Kennzahlen
    done = QtSignal(object)                 # Kennzahlen
    failed = QtSignal(str)
    cancelled = QtSignal()

    def __init__(
        self,
        client: MarketDataClient,
        config,
        symbol: str,
        timeframe: str,
        start_ms: int,
        end_ms: int,
        state_path,
        journal_path,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._config = config
        self._symbol = symbol
        self._timeframe = timeframe
        self._start_ms = int(start_ms)
        self._end_ms = int(end_ms)
        self._state_path = state_path
        self._journal_path = journal_path
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:  # noqa: D401
        from pathlib import Path

        from ..learning import Journal
        from ..pretrain import Pretrainer

        try:
            candles, _label = self._client.fetch_history(
                self._symbol, self._timeframe, self._start_ms, self._end_ms, cancel=self._cancel
            )
            if self._cancel.is_set():
                self.cancelled.emit()
                return
            if len(candles) < 80:
                self.failed.emit(
                    f"Zu wenige historische Kerzen für das Vortraining ({len(candles)} erhalten, mindestens 80 nötig)."
                )
                return
            lm = LmStudioClient(
                self._config.lm_base_url,
                self._config.lm_model,
                max(5.0, min(float(self._config.lm_timeout), 60.0)),
            )
            journal = Journal(Path(self._journal_path))
            pretrainer = Pretrainer(
                candles,
                self._config,
                lm,
                Path(self._state_path),
                journal=journal,
                symbol=self._symbol,
                timeframe=self._timeframe,
                progress=lambda done, total, stats: self.progress.emit(int(done), int(total), stats),
                cancel=self._cancel,
            )
            stats = pretrainer.run()
            if self._cancel.is_set():
                self.cancelled.emit()
            else:
                self.done.emit(stats)
        except Exception as exc:  # Absturzschutz: Oberfläche bleibt bedienbar
            self.failed.emit(str(exc))


class ModelStatusWorker(QThread):
    """Prüft im Hintergrund LM Studio, Modelle und Speicher (für Karte und Banner)."""

    done = QtSignal(object)  # Zustands-Dict aus quick_status

    def __init__(self, config, parent=None) -> None:
        super().__init__(parent)
        self._config = config

    def run(self) -> None:  # noqa: D401
        from ..model_auto import LmsCli, find_lms_cli, quick_status

        try:
            cli_path = find_lms_cli()
            cli = LmsCli(cli_path, timeout=8.0) if cli_path is not None else None
            status = quick_status(self._config, cli=cli)
            status["cli_path"] = str(cli_path or "")
        except Exception as exc:  # Absturzschutz
            status = {"reachable": False, "loaded": [], "suitable": [], "chosen": None,
                      "message": f"Statusprüfung fehlgeschlagen: {exc}", "reason": "", "cli": False,
                      "cli_path": "", "models": [], "source": ""}
        self.done.emit(status)


class ModelSetupWorker(QThread):
    """Automatische Einrichtung / Modell laden / Server starten im Hintergrund (abbrechbar)."""

    progress = QtSignal(int, str)   # Prozent, Text
    done = QtSignal(object)         # SetupOutcome

    def __init__(self, config, action: str = "auto", model_id: str = "", parent=None) -> None:
        super().__init__(parent)
        self._config = config
        self._action = action
        self._model_id = model_id
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:  # noqa: D401
        from ..model_auto import LmsCli, ModelManager, SetupOutcome, find_lms_cli

        try:
            cli_path = find_lms_cli()
            cli = LmsCli(cli_path, timeout=30.0) if cli_path is not None else None
            if self._action == "server":
                if cli is None:
                    self.done.emit(SetupOutcome("error", "Die lms-CLI wurde nicht gefunden. Starte den Server in LM Studio (Reiter „Developer“ → „Start Server“)."))
                    return
                self.progress.emit(20, "Starte LM Studio Server …")
                ok, msg = cli.server_start()
                self.done.emit(SetupOutcome("ready" if ok else "error", msg if ok else f"Server-Start fehlgeschlagen: {msg}"))
                return
            if self._action == "load":
                if self._model_id and cli is not None:
                    self.progress.emit(10, f"Lade Modell {self._model_id} …")
                    ok, msg = cli.load(self._model_id, progress=lambda pct, text: self.progress.emit(10 + int(pct * 0.8), text or f"Laden {pct} %"), cancel=self._cancel)
                    if self._cancel.is_set():
                        self.done.emit(SetupOutcome("cancelled", "Laden abgebrochen."))
                        return
                    if not ok:
                        self.done.emit(SetupOutcome("error", f"Modell „{self._model_id}“ konnte nicht geladen werden: {msg[:300]}"))
                        return
                    self.progress.emit(95, "Prüfe geladenes Modell …")
                    outcome = ModelManager(self._config, cli=cli).auto_setup(
                        progress=lambda pct, text: self.progress.emit(95, text), cancel=self._cancel
                    )
                    if outcome.status == "ready" and not outcome.model:
                        outcome = SetupOutcome("ready", msg, self._model_id)
                    self.done.emit(outcome)
                    return
                # Ohne CLI: nur Zustand melden (Modell wird in LM Studio geladen)
                outcome = ModelManager(self._config, cli=cli).auto_setup(
                    progress=lambda pct, text: self.progress.emit(pct, text), cancel=self._cancel
                )
                self.done.emit(outcome)
                return
            manager = ModelManager(self._config, cli=cli)
            outcome = manager.auto_setup(
                progress=lambda pct, text: self.progress.emit(int(pct), text), cancel=self._cancel
            )
            self.done.emit(outcome)
        except Exception as exc:  # Absturzschutz
            self.done.emit(SetupOutcome("error", f"Unerwarteter Fehler bei der Einrichtung: {exc}"))
