"""Health-Check: kurzer Selbsttest ohne Oberfläche (für Update-Installation und Launcher).

Aufruf: ``python main.py --health-check``. Gibt eine JSON-Zeile aus und beendet sich mit 0
(ok) oder 1 (Fehler). Lädt die Kernmodule, damit eine kaputte neue Version auffällt, bevor
sie zur aktiven Version wird.
"""

from __future__ import annotations

import json
import sys


def main() -> int:
    try:
        from . import APP_NAME, __version__
        from . import (  # Kernmodule laden (ohne Oberfläche)
            audit,
            backtest,
            config,
            engine,
            health,
            live,
            risk,
            secrets,
            storage,
            strategy,
            updater,
            util,
        )

        print(json.dumps({"ok": True, "app": APP_NAME, "version": __version__}))
        return 0
    except Exception as exc:  # noqa: BLE001 – jede Störung bedeutet: nicht gesund
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
