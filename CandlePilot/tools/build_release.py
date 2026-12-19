"""Release-Paket für CandlePilot bauen (für den Projektleiter, nicht für die App selbst).

Erzeugt im Zielordner (Standard: ``dist/``):
  - ``candlepilot-<version>.zip``          das Update-Paket (App-Code ohne Daten, ohne Tests)
  - ``candlepilot-update.json``            die Update-Beschreibung (Version, URL, SHA-256, Größe, Hinweise)
  - optional ``candlepilot-update.json.sig`` (SHA-256 der Beschreibung, wenn ``--signature`` gesetzt)

Aufruf:
    .venv/bin/python tools/build_release.py --notes "Was ist neu?"
    .venv/bin/python tools/build_release.py --version 1.1.0 --repo vEBxx/candlepilot

Veröffentlichen (nur nach bestandenem Test und Freigabe durch den Projektleiter):
  1. Auf GitHub unter https://github.com/vEBxx/candlepilot/releases eine neue Release anlegen,
     Tag ``v<version>`` (z. B. ``v1.1.0``), KEIN Entwurf (Draft) und KEIN Prerelease.
  2. ``candlepilot-<version>.zip``, ``candlepilot-update.json`` (und ggf. die .sig-Datei)
     als Assets anhängen. Die Release-Beschreibung wird als Hinweis in der App angezeigt.
  3. Veröffentlichen. Die App liest ``/releases/latest`` und ignoriert Entwürfe/Vorabversionen.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from candlepilot import __version__  # noqa: E402

INCLUDE_TOP = ("main.py", "launcher.py", "run_windows.bat", "requirements.txt")


def read_version() -> str:
    text = (ROOT / "candlepilot" / "version.py").read_text(encoding="utf-8")
    match = re.search(r"__version__\s*=\s*[\"']([^\"']+)[\"']", text)
    if not match:
        raise SystemExit("Version in candlepilot/version.py nicht gefunden.")
    return match.group(1)


def build(version: str, repo: str, notes: str, out_dir: Path, signature: bool) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_name = f"candlepilot-{version}.zip"
    zip_path = out_dir / zip_name
    files: list[tuple[str, Path]] = []
    for name in INCLUDE_TOP:
        path = ROOT / name
        if path.is_file():
            files.append((name, path))
    for path in sorted((ROOT / "candlepilot").rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix not in (".pyc", ".pyo"):
            files.append((path.relative_to(ROOT).as_posix(), path))
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for arcname, path in files:
            zf.write(path, arcname)
    data = zip_path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    url = f"https://github.com/{repo}/releases/download/v{version}/{zip_name}"
    manifest = {
        "version": version,
        "url": url,
        "sha256": sha,
        "size": len(data),
        "notes": notes,
    }
    manifest_path = out_dir / "candlepilot-update.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if signature:
        sig = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        (out_dir / "candlepilot-update.json.sig").write_text(sig + "\n", encoding="ascii")
    return {
        "zip": str(zip_path),
        "manifest": str(manifest_path),
        "version": version,
        "sha256": sha,
        "size": len(data),
        "files": len(files),
        "url": url,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CandlePilot Release-Paket bauen")
    parser.add_argument("--version", default=None, help="Version (Standard: Wert aus candlepilot/version.py)")
    parser.add_argument("--repo", default="vEBxx/candlepilot", help="GitHub-Repo (owner/name)")
    parser.add_argument("--notes", default="", help="Kurze Hinweise für die Update-Beschreibung")
    parser.add_argument("--out", default=str(ROOT / "dist"), help="Zielordner (Standard: dist/)")
    parser.add_argument("--signature", action="store_true", help="Optionale Signaturdatei (SHA-256 der Beschreibung) erzeugen")
    args = parser.parse_args(argv)

    file_version = read_version()
    version = args.version or file_version
    if version != file_version:
        raise SystemExit(
            f"Version {version} passt nicht zu candlepilot/version.py ({file_version}). "
            "Bitte zuerst die Version dort ändern."
        )
    result = build(version, args.repo, args.notes, Path(args.out), args.signature)
    print(f"Update-Paket:        {result['zip']}")
    print(f"Update-Beschreibung: {result['manifest']}")
    print(f"Version:             {result['version']}  ({result['files']} Dateien, {result['size']} Bytes)")
    print(f"SHA-256 (ZIP):       {result['sha256']}")
    print(f"Download-URL:        {result['url']}")
    print()
    print("Veröffentlichen (nur nach bestandenem Test und Freigabe):")
    print(f"  GitHub-Release mit Tag v{version} anlegen (weder Entwurf noch Prerelease) und")
    print(f"  candlepilot-{version}.zip, candlepilot-update.json" + (" und candlepilot-update.json.sig" if args.signature else "") + " anhängen.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
