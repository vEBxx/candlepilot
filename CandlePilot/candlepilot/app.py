"""Start der Anwendung: Konfiguration laden, Engine bauen, Fenster zeigen."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from . import APP_NAME, __version__
from .config import AppConfig
from .engine import build_engine
from .market_data import MarketDataClient, build_providers
from .storage import Storage
from .ui.main_window import MainWindow
from .ui.theme import build_palette, build_stylesheet
from .updater import app_root_from_file, apply_pending_update


def main(argv: list[str] | None = None) -> int:
    app = QApplication(sys.argv if argv is None else argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setStyle("Fusion")
    app.setPalette(build_palette())
    app.setStyleSheet(build_stylesheet())

    storage = Storage()
    # Vorgemerktes Update (z. B. bei offener Position) jetzt installieren; Fehler blockieren den Start nicht.
    pending_result = {"status": "none"}
    try:
        pending_result = apply_pending_update(
            storage.data_dir, app_root_from_file(__file__), __version__, python_exe=sys.executable
        )
    except Exception:  # noqa: BLE001 – Update-Fehler dürfen den Start nie verhindern
        pending_result = {"status": "none"}

    config = AppConfig.load(storage.config_path)
    engine = build_engine(config, storage)
    client = MarketDataClient(build_providers(config.providers))

    window = MainWindow(config, storage, engine, client)
    window.set_update_startup_result(pending_result)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
