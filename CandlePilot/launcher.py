"""CandlePilot-Launcher: startet die Version, auf die ``current.json`` zeigt.

Ohne ``current.json`` (Entwicklung) wird direkt ``main.py`` im Projektordner gestartet.
Stürzt die aktuelle Version innerhalb von 30 Sekunden mit einem Fehler ab, startet der
Launcher **einmal** die vorherige Version und schaltet den Zeiger dorthin um. Danach ist
kein weiterer automatischer Rückwechsel möglich (kein Endlos-Wechseln).

Aufruf: ``python launcher.py`` (run_windows.bat nutzt diesen Weg).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

FAIL_WINDOW_SECONDS = 30.0


def read_pointer(root: Path) -> dict:
    try:
        with open(Path(root) / "current.json", "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_pointer(root: Path, data: dict) -> None:
    path = Path(root) / "current.json"
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def version_dir(root: Path, rel: str) -> Path | None:
    """Zielordner zu einem Zeiger-Eintrag; None bei ungültigem/fehlendem Eintrag."""
    root = Path(root).resolve()
    rel = str(rel or "").strip()
    if not rel or rel == ".":
        candidate = root
    else:
        try:
            candidate = (root / rel).resolve()
        except OSError:
            return None
        if not candidate.is_relative_to(root) or candidate == root:
            return None
        # Nur Ordner unterhalb von app-versions/ sind erlaubt.
        try:
            candidate.relative_to(root / "app-versions")
        except ValueError:
            return None
    return candidate if (candidate / "main.py").is_file() else None


def fallback_pointer(root: Path, pointer: dict, exit_code: int, elapsed: float, fail_window: float = FAIL_WINDOW_SECONDS) -> dict | None:
    """Liefert einen neuen Zeiger für den einmaligen Rückfall – oder None, wenn keiner erlaubt ist."""
    if exit_code == 0 or elapsed >= fail_window:
        return None
    if pointer.get("fallback_used"):
        return None  # Rückfall schon einmal passiert: kein Endlos-Wechseln
    current = str(pointer.get("current") or "")
    previous = str(pointer.get("previous") or "")
    if not previous or previous == current:
        return None
    if version_dir(root, previous) is None:
        return None
    return {
        "current": previous,
        "version": str(pointer.get("previous_version") or Path(previous).name),
        "previous": "",
        "previous_version": "",
        "fallback_used": True,
        "fallback_from": current or ".",
        "fallback_from_version": str(pointer.get("version") or ""),
        "fallback_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def pick_python(root: Path) -> str:
    root = Path(root)
    if os.name == "nt":
        venv = root / ".venv" / "Scripts" / "python.exe"
    else:
        venv = root / ".venv" / "bin" / "python"
    return str(venv) if venv.is_file() else sys.executable


def _force_utf8_stdio() -> None:
    """Launcher-Ausgabe fest auf UTF-8 stellen (Windows-Konsole oft cp1252)."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdio()
    root = Path(__file__).resolve().parent
    args = list(sys.argv[1:] if argv is None else argv)
    pointer = read_pointer(root)
    current_rel = str(pointer.get("current") or "")
    current_dir = version_dir(root, current_rel) if current_rel else root
    if current_dir is None:
        current_dir = root
        pointer = {}
    py = pick_python(root)

    child_env = os.environ.copy()
    child_env["PYTHONIOENCODING"] = "utf-8"
    child_env["PYTHONUTF8"] = "1"

    def run(app_dir: Path) -> tuple[int, float]:
        started = time.monotonic()
        try:
            code = subprocess.call(
                [py, str(app_dir / "main.py"), *args], cwd=str(app_dir), env=child_env
            )
        except OSError as exc:
            print(f"Start fehlgeschlagen: {exc}")
            code = 1
        return int(code), time.monotonic() - started

    code, elapsed = run(current_dir)
    new_pointer = fallback_pointer(root, pointer, code, elapsed)
    if new_pointer is not None:
        print(
            "CandlePilot wurde unerwartet beendet. Es wird einmal auf die vorherige Version "
            f"zurückgeschaltet ({new_pointer.get('version')})."
        )
        try:
            write_pointer(root, new_pointer)
        except OSError as exc:
            print(f"Rückfall konnte nicht gespeichert werden: {exc}")
            return code
        prev_dir = version_dir(root, str(new_pointer["current"]))
        if prev_dir is None:
            return code
        code2, _ = run(prev_dir)
        return code2
    return code


if __name__ == "__main__":
    raise SystemExit(main())
