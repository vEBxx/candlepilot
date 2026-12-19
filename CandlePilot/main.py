"""CandlePilot starten: ``python main.py``."""

import sys

if "--health-check" in sys.argv[1:]:
    # Kurzer Selbsttest ohne Oberfläche (wird von der Update-Installation und dem Launcher benutzt).
    from candlepilot.health import main as _health_main

    raise SystemExit(_health_main())

from candlepilot.app import main

if __name__ == "__main__":
    raise SystemExit(main())
