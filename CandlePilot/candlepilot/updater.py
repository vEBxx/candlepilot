"""Update-Funktion: veröffentlichte GitHub-Releases finden, prüfen, laden und installieren.

Ablauf (jede Stufe prüft erneut, nichts wird stillschweigend installiert):

1. ``check_for_update`` fragt die neueste **veröffentlichte** Release ab (Entwürfe und
   Vorabversionen werden ignoriert), vergleicht Versionen (1.10.0 > 1.9.0) und liest die
   Update-Beschreibung ``candlepilot-update.json`` (Version, Download-Adresse, SHA-256, Größe).
2. ``download_package`` lädt das ZIP mit Fortschritt und Abbruch-Möglichkeit.
3. ``verify_package_file`` prüft Größe und SHA-256, ``inspect_update_package`` prüft
   Version (kein Downgrade), ZIP-Struktur (keine Pfad-Ausbrüche, keine Links), Pflichtdateien
   und die Version im Paket.
4. ``install_package`` entpackt in einen neuen Ordner ``app-versions/<version>/`` neben der App,
   führt den Health-Check aus und schaltet dann atomar den Zeiger ``current.json`` um.
   Schlägt der Health-Check fehl, bleibt der Zeiger auf der alten Version.
5. ``stage_pending_update`` / ``apply_pending_update`` merken ein Update vor (z. B. bei
   aktivem Live-Handel oder offener Position) und installieren es beim nächsten Start.

Der Datenordner des Nutzers (Einstellungen, Schlüssel, Audit, Trades) bleibt unberührt.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .version import APP_NAME, __version__

DEFAULT_UPDATE_SOURCE = "https://github.com/vEBxx/candlepilot"
UPDATE_ASSET_NAME = "candlepilot-update.json"
SIGNATURE_ASSET_NAME = "candlepilot-update.json.sig"
MAX_MANIFEST_BYTES = 64 * 1024
MAX_PACKAGE_BYTES = 50 * 1024 * 1024          # größtes erlaubtes Update-ZIP
MAX_UNPACKED_BYTES = 200 * 1024 * 1024        # größte erlaubte entpackte Größe
MAX_ZIP_FILES = 500
HTTP_TIMEOUT = 15.0
HEALTH_TIMEOUT = 25.0
ALLOWED_GITHUB_HOSTS = {
    "github.com",
    "api.github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "codeload.github.com",
}
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
REQUIRED_FILES = (
    "main.py",
    "candlepilot/__init__.py",
    "candlepilot/version.py",
    "candlepilot/health.py",
    "candlepilot/app.py",
)


class UpdateError(Exception):
    """Update-Fehler mit klarer, deutscher Meldung für den Nutzer."""

    def __init__(self, message: str, kind: str = "error") -> None:
        super().__init__(message)
        self.message = message
        self.kind = kind


class UpdateCancelled(Exception):
    """Der Nutzer hat den Download abgebrochen."""


# --------------------------------------------------------------------------- Versionen
def parse_version(text) -> tuple[int, int, int] | None:
    """``v1.10.0`` oder ``1.10.0`` → (1, 10, 0); ungültig → None."""
    match = re.fullmatch(r"[vV]?(\d{1,6})\.(\d{1,6})\.(\d{1,6})", str(text or "").strip())
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def normalize_version(text) -> str:
    parsed = parse_version(text)
    return f"{parsed[0]}.{parsed[1]}.{parsed[2]}" if parsed else ""


def is_newer(candidate, current) -> bool:
    """True, wenn ``candidate`` eine höhere Version als ``current`` ist."""
    a, b = parse_version(candidate), parse_version(current)
    return bool(a and b and a > b)


# --------------------------------------------------------------------------- Quelle / URLs
def normalize_update_source(text) -> str:
    raw = str(text or "").strip().rstrip("/")
    if not raw:
        return ""
    if re.match(r"^[a-z][a-z0-9+.-]*://", raw, re.IGNORECASE):
        return raw
    host = raw.split("/")[0].split(":")[0].lower()
    if raw == "github.com" or raw.startswith("github.com/"):
        return "https://" + raw
    if host in LOOPBACK_HOSTS:
        return "http://" + raw
    return raw


def update_source_problem(text) -> str:
    """Prüft die Update-Quelle. Liefert "" wenn sie brauchbar ist, sonst eine klare Meldung."""
    raw = str(text or "").strip()
    if not raw:
        return "Bitte eine Update-Quelle eintragen (Standard: https://github.com/vEBxx/candlepilot)."
    if len(raw) > 300:
        return "Die Update-Quelle ist zu lang (höchstens 300 Zeichen)."
    if any(ch.isspace() or ord(ch) < 32 for ch in raw):
        return "Die Update-Quelle darf keine Leerzeichen oder Steuerzeichen enthalten."
    try:
        parts = urllib.parse.urlsplit(raw)
        port = parts.port
    except ValueError:
        return "Die Update-Quelle ist ungültig (z. B. https://github.com/vEBxx/candlepilot)."
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return "Die Update-Quelle muss mit https:// beginnen (z. B. https://github.com/vEBxx/candlepilot)."
    if parts.username or parts.password:
        return "Die Update-Quelle darf keine Zugangsdaten enthalten."
    if not parts.hostname:
        return "Die Update-Quelle braucht einen Host (z. B. https://github.com/vEBxx/candlepilot)."
    if port is not None and not (1 <= port <= 65535):
        return "Der Port in der Update-Quelle muss zwischen 1 und 65535 liegen."
    if scheme == "http" and parts.hostname.lower() not in LOOPBACK_HOSTS:
        return (
            "Die Update-Quelle muss mit https:// beginnen. Nur lokale Test-Server auf "
            "127.0.0.1 oder localhost dürfen http:// nutzen."
        )
    return ""


def api_latest_url(source: str) -> str:
    """Adresse der neuesten Release: GitHub-API für github.com/owner/repo, sonst <Quelle>/releases/latest."""
    parts = urllib.parse.urlsplit(source)
    host = (parts.hostname or "").lower()
    segments = [s for s in parts.path.split("/") if s]
    if host == "github.com" and len(segments) >= 2:
        return f"https://api.github.com/repos/{segments[0]}/{segments[1]}/releases/latest"
    return source.rstrip("/") + "/releases/latest"


def url_allowed(url: str, source: str) -> bool:
    """Nur https://github.com/… (inkl. GitHub-Download-Hosts) oder die eingestellte Quelle.

    http:// ist nur zwischen lokalen Test-Servern (127.0.0.1 / localhost) erlaubt.
    """
    try:
        target = urllib.parse.urlsplit(str(url or ""))
        src = urllib.parse.urlsplit(str(source or ""))
    except ValueError:
        return False
    host = (target.hostname or "").lower()
    scheme = target.scheme.lower()
    src_host = (src.hostname or "").lower()
    src_scheme = src.scheme.lower()
    if not host:
        return False
    if scheme == "https":
        return host in ALLOWED_GITHUB_HOSTS or (host == src_host and host != "")
    if scheme == "http":
        try:
            target_port = target.port or 80
            src_port = src.port or 80
        except ValueError:
            return False
        return (
            host in LOOPBACK_HOSTS
            and host == src_host
            and src_scheme in ("http", "https")
            and target_port == src_port
        )
    return False


# --------------------------------------------------------------------------- Ergebnis-Typen
@dataclass
class UpdateCheckResult:
    status: str                 # "available" | "up_to_date" | "none" | "error"
    message: str
    current_version: str
    version: str = ""
    tag: str = ""
    notes: str = ""
    html_url: str = ""
    manifest: dict | None = None
    manifest_url: str = ""
    error_kind: str = ""
    signature_checked: bool = False

    @property
    def available(self) -> bool:
        return self.status == "available" and self.manifest is not None


# --------------------------------------------------------------------------- HTTP
def _friendly_http_error(exc: Exception, what: str) -> UpdateError:
    if isinstance(exc, UpdateError):
        return exc
    if isinstance(exc, urllib.error.HTTPError):
        code = exc.code
        headers = exc.headers or {}
        remaining = ""
        try:
            remaining = str(headers.get("X-RateLimit-Remaining", "") or "")
        except Exception:  # noqa: BLE001
            remaining = ""
        if code == 404:
            return UpdateError(
                f"{what}: nichts gefunden (404). Es gibt unter dieser Adresse keine veröffentlichte Release.",
                "not_found",
            )
        if code == 429 or (code in (403, 429) and remaining.strip() == "0"):
            return UpdateError(
                f"{what}: Die Update-Quelle begrenzt gerade die Anfragen (Rate-Limit). Bitte in einigen Minuten erneut versuchen.",
                "rate_limit",
            )
        return UpdateError(f"{what}: Die Update-Quelle hat mit Fehler {code} geantwortet.", "http")
    if isinstance(exc, (TimeoutError, OSError)) and "timed out" in str(exc).lower():
        return UpdateError(
            f"{what}: Update-Quelle nicht erreichbar oder Zeitüberschreitung (Zeitüberschreitung). "
            "Bitte Internetverbindung prüfen.",
            "timeout",
        )
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, (TimeoutError,)) or "timed out" in str(reason).lower():
        return UpdateError(
            f"{what}: Update-Quelle nicht erreichbar oder Zeitüberschreitung (Zeitüberschreitung). "
            "Bitte Internetverbindung prüfen.",
            "timeout",
        )
    return UpdateError(
        f"{what}: Update-Quelle nicht erreichbar oder Zeitüberschreitung (keine Verbindung). "
        "Bitte Internetverbindung prüfen.",
        "connection",
    )


def _open_url(url: str, timeout: float, opener=None):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"{APP_NAME}/{__version__}",
            "Accept": "application/json, application/octet-stream, */*",
        },
    )
    fn = opener or urllib.request.urlopen
    return fn(request, timeout=timeout)


def fetch_bytes(url: str, max_bytes: int, timeout: float = HTTP_TIMEOUT, opener=None, what: str = "Update") -> bytes:
    try:
        with _open_url(url, timeout, opener) as response:
            data = response.read(max_bytes + 1)
    except Exception as exc:  # noqa: BLE001 – in freundliche Meldung übersetzen
        raise _friendly_http_error(exc, what) from exc
    if len(data) > max_bytes:
        raise UpdateError(f"{what}: Die Antwort ist zu groß (mehr als {max_bytes} Bytes).", "security")
    return data


def _fetch_json(url: str, timeout: float, opener, what: str, max_bytes: int = MAX_MANIFEST_BYTES):
    data = fetch_bytes(url, max_bytes=max_bytes, timeout=timeout, opener=opener, what=what)
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise UpdateError(f"{what}: Die Antwort ist unlesbar (kein gültiges JSON).", "bad_json") from exc


# --------------------------------------------------------------------------- Release prüfen
def _short_notes(text, limit: int = 500) -> str:
    lines = [" ".join(str(text or "").split())]
    notes = " ".join(line for line in lines if line)
    if len(notes) > limit:
        notes = notes[: limit - 1].rstrip() + "…"
    return notes


def _parse_manifest(data, release_version: str, current_version: str, source: str) -> dict:
    if not isinstance(data, dict):
        raise UpdateError("Die Update-Beschreibung ist ungültig (kein JSON-Objekt).", "manifest")
    version = normalize_version(data.get("version"))
    if not version:
        raise UpdateError("Die Update-Beschreibung enthält keine gültige Version.", "manifest")
    if version != release_version:
        raise UpdateError(
            f"Die Update-Beschreibung passt nicht zur Release (Version {version} statt {release_version}).",
            "manifest",
        )
    if not is_newer(version, current_version):
        raise UpdateError(
            f"Kein Downgrade: Version {version} ist nicht neuer als die installierte Version {current_version}.",
            "security",
        )
    url = str(data.get("url") or "").strip()
    if not url_allowed(url, source):
        raise UpdateError(
            "Die Download-Adresse des Updates ist nicht erlaubt. Erlaubt sind nur https://github.com/… "
            "oder die eingestellte Update-Quelle.",
            "security",
        )
    sha = str(data.get("sha256") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise UpdateError("Die Update-Beschreibung enthält keine gültige SHA-256-Prüfsumme.", "manifest")
    try:
        size = int(data.get("size"))
    except (TypeError, ValueError):
        raise UpdateError("Die Update-Beschreibung enthält keine gültige Größe.", "manifest") from None
    if size <= 0 or size > MAX_PACKAGE_BYTES:
        raise UpdateError(
            f"Das Update-Paket hat eine ungültige Größe ({size} Bytes; erlaubt sind höchstens {MAX_PACKAGE_BYTES // (1024 * 1024)} MB).",
            "security",
        )
    return {
        "version": version,
        "url": url,
        "sha256": sha,
        "size": size,
        "notes": _short_notes(data.get("notes", "")),
    }


def check_for_update(
    source: str,
    current_version: str | None = None,
    timeout: float = HTTP_TIMEOUT,
    opener=None,
) -> UpdateCheckResult:
    """Holt die neueste veröffentlichte Release und vergleicht sie mit der eigenen Version.

    Wirft nie eine Ausnahme: Netzwerk-, 404- und Rate-Limit-Fehler werden zu ``status="error"``
    mit freundlicher Meldung.
    """
    current = normalize_version(current_version or __version__) or str(current_version or __version__)
    try:
        problem = update_source_problem(source)
        if problem:
            return UpdateCheckResult("error", problem, current, error_kind="source")
        source = normalize_update_source(source)
        what = "Update-Prüfung"
        try:
            release = _fetch_json(api_latest_url(source), timeout, opener, what, max_bytes=512 * 1024)
        except UpdateError as exc:
            return UpdateCheckResult("error", exc.message, current, error_kind=exc.kind)
        if not isinstance(release, dict):
            return UpdateCheckResult(
                "error", "Die Update-Antwort ist unlesbar (keine Release-Daten gefunden).", current, error_kind="bad_json"
            )

        tag = str(release.get("tag_name") or release.get("name") or "").strip()
        version = normalize_version(tag)
        html_url = str(release.get("html_url") or source)
        notes = _short_notes(release.get("body") or "")

        # Entwürfe und Vorabversionen werden ignoriert (nie installiert).
        if release.get("draft") or release.get("prerelease"):
            return UpdateCheckResult(
                "none",
                "Die neueste Release ist noch nicht freigegeben (Entwurf oder Vorabversion). "
                f"Es wird nichts installiert. Installiert ist Version {current}.",
                current,
                tag=tag,
                html_url=html_url,
                error_kind="unpublished",
            )
        if not version:
            return UpdateCheckResult(
                "error",
                f"Die neueste Release hat keine gültige Versionsnummer (Tag „{tag or '?'}“). Es wird nichts installiert.",
                current,
                tag=tag,
                html_url=html_url,
                error_kind="version",
            )
        if not is_newer(version, current):
            return UpdateCheckResult(
                "up_to_date",
                f"Alles aktuell (Version {current}).",
                current,
                version=version,
                tag=tag,
                html_url=html_url,
                notes=notes,
            )

        assets = release.get("assets") if isinstance(release.get("assets"), list) else []
        manifest_url = ""
        signature_url = ""
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "")
            url = str(asset.get("browser_download_url") or "")
            if name == UPDATE_ASSET_NAME and url:
                manifest_url = url
            elif name == SIGNATURE_ASSET_NAME and url:
                signature_url = url
        if not manifest_url:
            return UpdateCheckResult(
                "error",
                f"Update {version} ist verfügbar, aber die Release enthält keine Update-Beschreibung "
                f"({UPDATE_ASSET_NAME}). Es wird nichts installiert.",
                current,
                version=version,
                tag=tag,
                html_url=html_url,
                notes=notes,
                error_kind="manifest",
            )
        if not url_allowed(manifest_url, source):
            return UpdateCheckResult(
                "error",
                "Die Adresse der Update-Beschreibung ist nicht erlaubt (nur https://github.com/… oder die "
                "eingestellte Update-Quelle).",
                current,
                version=version,
                tag=tag,
                html_url=html_url,
                error_kind="security",
            )
        try:
            raw = fetch_bytes(manifest_url, max_bytes=MAX_MANIFEST_BYTES, timeout=timeout, opener=opener, what="Update-Beschreibung")
        except UpdateError as exc:
            return UpdateCheckResult(
                "error", exc.message, current, version=version, tag=tag, html_url=html_url,
                error_kind=exc.kind,
            )
        signature_checked = False
        if signature_url:
            if not url_allowed(signature_url, source):
                return UpdateCheckResult(
                    "error", "Die Adresse der Signaturdatei ist nicht erlaubt.", current,
                    version=version, tag=tag, html_url=html_url, error_kind="security",
                )
            try:
                sig_raw = fetch_bytes(signature_url, max_bytes=256, timeout=timeout, opener=opener, what="Signaturdatei")
            except UpdateError as exc:
                return UpdateCheckResult(
                    "error", exc.message, current, version=version, tag=tag, html_url=html_url,
                    error_kind=exc.kind,
                )
            expected_sig = hashlib.sha256(raw).hexdigest()
            got_sig = sig_raw.decode("ascii", errors="replace").strip().split()[0].lower() if sig_raw.strip() else ""
            if got_sig != expected_sig:
                return UpdateCheckResult(
                    "error",
                    "Die Signaturdatei passt nicht zur Update-Beschreibung. Installation abgebrochen "
                    "(möglicherweise wurde die Beschreibung verändert).",
                    current, version=version, tag=tag, html_url=html_url, error_kind="security",
                )
            signature_checked = True
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return UpdateCheckResult(
                "error", "Die Update-Beschreibung ist unlesbar (kein gültiges JSON).", current,
                version=version, tag=tag, html_url=html_url, error_kind="manifest",
            )
        try:
            manifest = _parse_manifest(parsed, version, current, source)
        except UpdateError as exc:
            return UpdateCheckResult(
                "error", exc.message, current, version=version, tag=tag, html_url=html_url,
                notes=notes, error_kind=exc.kind,
            )
        manifest["notes"] = manifest.get("notes") or notes
        return UpdateCheckResult(
            "available",
            f"Update verfügbar: {current} → {version}",
            current,
            version=version,
            tag=tag,
            notes=manifest["notes"],
            html_url=html_url,
            manifest=manifest,
            manifest_url=manifest_url,
            signature_checked=signature_checked,
        )
    except Exception as exc:  # noqa: BLE001 – nie abstürzen
        return UpdateCheckResult("error", f"Unerwarteter Fehler bei der Update-Prüfung: {exc}", current, error_kind="unexpected")


# --------------------------------------------------------------------------- Download
def download_package(
    manifest: dict,
    manifest_url: str,
    source: str,
    dest_path: Path,
    progress=None,
    cancel=None,
    timeout: float = HTTP_TIMEOUT,
    opener=None,
) -> Path:
    """Lädt das Update-ZIP mit Fortschritt (Bytes) und Abbruch-Möglichkeit (``cancel`` = Event)."""
    url = str(manifest.get("url") or "")
    if not url_allowed(url, source):
        raise UpdateError(
            "Die Download-Adresse des Updates ist nicht erlaubt (nur https://github.com/… oder die "
            "eingestellte Update-Quelle).",
            "security",
        )
    expected = int(manifest.get("size") or 0)
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    part = dest_path.with_name(dest_path.name + ".part")
    done = 0
    try:
        try:
            response = _open_url(url, timeout, opener)
        except Exception as exc:  # noqa: BLE001
            raise _friendly_http_error(exc, "Update-Download") from exc
        with response:
            final_url = response.geturl() if hasattr(response, "geturl") else url
            if final_url and not url_allowed(final_url, source):
                raise UpdateError("Der Download wurde auf eine nicht erlaubte Adresse umgeleitet. Abbruch.", "security")
            with open(part, "wb") as out:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise UpdateCancelled()
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    done += len(chunk)
                    if done > MAX_PACKAGE_BYTES:
                        raise UpdateError(
                            f"Das Update-Paket ist größer als erlaubt (höchstens {MAX_PACKAGE_BYTES // (1024 * 1024)} MB). "
                            "Download abgebrochen.",
                            "security",
                        )
                    if expected > 0 and done > expected:
                        raise UpdateError(
                            "Das Update-Paket ist größer als angegeben. Download abgebrochen (Sicherheitsprüfung).",
                            "security",
                        )
                    out.write(chunk)
                    if progress is not None:
                        try:
                            progress(done, expected)
                        except Exception:  # noqa: BLE001 – Fortschritt darf nicht stören
                            pass
        if cancel is not None and cancel.is_set():
            raise UpdateCancelled()
        if expected > 0 and done != expected:
            raise UpdateError(
                f"Der Download ist unvollständig ({done} von {expected} Bytes). Bitte erneut versuchen.",
                "download",
            )
        os.replace(part, dest_path)
        return dest_path
    except BaseException:
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------- Sicherheitsprüfung
def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def verify_package_file(path: Path, manifest: dict) -> Path:
    """Größe und SHA-256 des heruntergeladenen Pakets müssen exakt stimmen."""
    path = Path(path)
    if not path.is_file():
        raise UpdateError("Das Update-Paket fehlt auf der Festplatte. Installation abgebrochen.", "package")
    expected_size = int(manifest.get("size") or 0)
    size = path.stat().st_size
    if expected_size > 0 and size != expected_size:
        raise UpdateError(
            f"Die Größe des Update-Pakets stimmt nicht ({size} statt {expected_size} Bytes). Installation abgebrochen.",
            "security",
        )
    expected_sha = str(manifest.get("sha256") or "").lower()
    actual = sha256_file(path)
    if not expected_sha or actual != expected_sha:
        raise UpdateError(
            "Die Prüfsumme (SHA-256) des Update-Pakets stimmt nicht überein. Installation abgebrochen.",
            "security",
        )
    return path


def _entry_problem(name: str) -> str:
    """Prüft einen ZIP-Eintrag auf gefährliche Pfade. "" = in Ordnung."""
    if not name or "\x00" in name:
        return "leerer oder ungültiger Dateiname"
    if "\\" in name:
        return "Backslash im Pfad"
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        return "absoluter Pfad"
    clean = name[:-1] if name.endswith("/") else name
    parts = clean.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return "Pfad mit .. oder leerem Namen"
    return ""


def inspect_update_package(zip_path: Path, manifest: dict, current_version: str | None = None) -> dict:
    """Prüft das ZIP vor der Installation: Version neuer, sichere Struktur, Pflichtdateien, Version im Paket."""
    current = normalize_version(current_version or __version__) or str(current_version or __version__)
    version = normalize_version(manifest.get("version"))
    if not version:
        raise UpdateError("Die Update-Beschreibung enthält keine gültige Version.", "manifest")
    if not is_newer(version, current):
        raise UpdateError(
            f"Kein Downgrade: Version {version} ist nicht neuer als die installierte Version {current}.",
            "security",
        )
    try:
        with zipfile.ZipFile(zip_path) as zf:
            infos = zf.infolist()
            if not infos:
                raise UpdateError("Das Update-Paket ist leer. Installation abgebrochen.", "package")
            files: dict[str, zipfile.ZipInfo] = {}
            total = 0
            for info in infos:
                problem = _entry_problem(info.filename)
                if problem:
                    raise UpdateError(
                        f"Das Update-Paket enthält einen unsicheren Pfad ({info.filename!r}: {problem}). Installation abgebrochen.",
                        "security",
                    )
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise UpdateError(
                        f"Das Update-Paket enthält einen symbolischen Link ({info.filename!r}). Installation abgebrochen.",
                        "security",
                    )
                if info.is_dir():
                    continue
                files[info.filename] = info
                if len(files) > MAX_ZIP_FILES:
                    raise UpdateError(
                        f"Das Update-Paket enthält zu viele Dateien (mehr als {MAX_ZIP_FILES}). Installation abgebrochen.",
                        "security",
                    )
                total += int(info.file_size or 0)
                if total > MAX_UNPACKED_BYTES:
                    raise UpdateError(
                        f"Das Update-Paket ist entpackt zu groß (mehr als {MAX_UNPACKED_BYTES // (1024 * 1024)} MB). "
                        "Installation abgebrochen.",
                        "security",
                    )
            missing = [name for name in REQUIRED_FILES if name not in files]
            if missing:
                raise UpdateError(
                    f"Das Update-Paket ist unvollständig: {missing[0]} fehlt. Installation abgebrochen.",
                    "package",
                )
            version_src = zf.read("candlepilot/version.py").decode("utf-8", errors="replace")
            match = re.search(r"__version__\s*=\s*[\"']([^\"']+)[\"']", version_src)
            inside = normalize_version(match.group(1)) if match else ""
            if inside != version:
                raise UpdateError(
                    f"Das Update-Paket enthält Version {inside or '?'} statt der angekündigten Version {version}. "
                    "Installation abgebrochen.",
                    "package",
                )
    except UpdateError:
        raise
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise UpdateError(
            "Das Update-Paket ist kein gültiges ZIP-Archiv (beschädigt oder unvollständig). Installation abgebrochen.",
            "package",
        ) from exc
    return {"version": version, "files": len(files), "unpacked_bytes": total}


def _safe_extract(zip_path: Path, dest: Path) -> None:
    dest = Path(dest).resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            problem = _entry_problem(info.filename)
            if problem:
                raise UpdateError(f"Unsichere Datei im Update-Paket ({info.filename!r}: {problem}).", "security")
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise UpdateError(f"Symbolischer Link im Update-Paket ({info.filename!r}).", "security")
            rel = info.filename[:-1] if info.is_dir() else info.filename
            target = (dest / rel).resolve()
            if not target.is_relative_to(dest):
                raise UpdateError(f"Unsichere Datei im Update-Paket ({info.filename!r}).", "security")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            total = 0
            with zf.open(info) as src, open(target, "wb") as out:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_UNPACKED_BYTES:
                        raise UpdateError("Das Update-Paket ist entpackt zu groß. Installation abgebrochen.", "security")
                    out.write(chunk)


# --------------------------------------------------------------------------- Health-Check
def run_health_check(app_dir: Path, expected_version: str = "", python_exe: str | None = None, timeout: float = HEALTH_TIMEOUT) -> dict:
    """Startet die neue Version kurz im Selbsttest (``main.py --health-check``) und prüft ihre Meldung."""
    app_dir = Path(app_dir)
    py = python_exe or sys.executable
    env = dict(os.environ)
    env["CANDLEPILOT_HEALTH_CHECK"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        proc = subprocess.run(
            [py, str(app_dir / "main.py"), "--health-check"],
            cwd=str(app_dir),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired:
        raise UpdateError(
            f"Health-Check fehlgeschlagen: Die neue Version hat nicht innerhalb von {int(timeout)} s geantwortet. "
            "Die alte Version bleibt aktiv.",
            "health",
        ) from None
    except OSError as exc:
        raise UpdateError(
            f"Health-Check fehlgeschlagen: Die neue Version konnte nicht gestartet werden ({exc}). Die alte Version bleibt aktiv.",
            "health",
        ) from exc
    data: dict = {}
    for line in reversed([l.strip() for l in (proc.stdout or "").splitlines() if l.strip()]):
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            data = parsed
            break
    if proc.returncode != 0 or not data.get("ok"):
        detail = str(data.get("error") or (proc.stderr or "").strip().splitlines()[-1:] or f"Rückgabewert {proc.returncode}")[:300]
        raise UpdateError(
            f"Health-Check fehlgeschlagen: Die neue Version startet nicht ({detail}). Die alte Version bleibt aktiv.",
            "health",
        )
    reported = normalize_version(data.get("version"))
    if expected_version and reported != normalize_version(expected_version):
        raise UpdateError(
            f"Health-Check fehlgeschlagen: Die neue Version meldet Version {reported or '?'} statt {expected_version}. "
            "Die alte Version bleibt aktiv.",
            "health",
        )
    return data


# --------------------------------------------------------------------------- Zeiger (current.json)
def read_pointer(install_root: Path) -> dict:
    root = Path(install_root)
    candidates = [root / "current.json"]
    # Wenn eine installierte Version läuft, liegt der Zeiger im übergeordneten App-Ordner.
    if root.parent.name == "app-versions":
        candidates.append(root.parent.parent / "current.json")
    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            continue
    return {}


def _write_pointer(install_root: Path, pointer: dict) -> Path:
    root = Path(install_root)
    path = root / "current.json"
    tmp = path.with_suffix(".json.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(pointer, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError as exc:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise UpdateError(
            f"Der Versionszeiger konnte nicht geschrieben werden ({exc}). Die alte Version bleibt aktiv.",
            "install",
        ) from exc
    return path


def app_root_from_file(file_path: str | Path) -> Path:
    """App-Ordner aus ``candlepilot/app.py`` bestimmen (auch aus ``app-versions/<v>/candlepilot/app.py``)."""
    root = Path(file_path).resolve().parent.parent
    if root.parent.name == "app-versions":
        return root.parent.parent
    return root


def _relative_dir_ok(root: Path, rel: str) -> bool:
    if not rel or rel in (".", ""):
        return False
    try:
        target = (root / rel).resolve()
        return target.is_relative_to(root.resolve()) and (target / "main.py").is_file()
    except OSError:
        return False


def install_package(
    zip_path: Path,
    expected_version: str,
    install_root: Path,
    python_exe: str | None = None,
    health_runner=None,
    health_timeout: float = HEALTH_TIMEOUT,
) -> dict:
    """Entpackt die neue Version in ``app-versions/<version>/``, prüft sie und schaltet den Zeiger um."""
    version = normalize_version(expected_version)
    if not version:
        raise UpdateError("Ungültige Update-Version. Installation abgebrochen.", "package")
    root = Path(install_root)
    versions_dir = root / "app-versions"
    target = versions_dir / version
    try:
        versions_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise UpdateError(f"Der Update-Ordner konnte nicht angelegt werden ({exc}).", "install") from exc
    if target.exists():
        raise UpdateError(
            f"Version {version} ist bereits entpackt ({target}). Installation abgebrochen – die alte Version bleibt aktiv.",
            "install",
        )
    staging = versions_dir / f".staging-{version}-{os.getpid()}-{int(time.time() * 1000)}"
    try:
        staging.mkdir(parents=True, exist_ok=False)
        _safe_extract(Path(zip_path), staging)
        if not (staging / "main.py").is_file():
            raise UpdateError("Das Update-Paket enthält kein main.py. Installation abgebrochen.", "package")
        if health_runner is not None:
            health_runner(staging, version)
        else:
            run_health_check(staging, expected_version=version, python_exe=python_exe, timeout=health_timeout)
        os.replace(staging, target)
    except UpdateError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(staging, ignore_errors=True)
        raise UpdateError(f"Installation fehlgeschlagen: {exc}. Die alte Version bleibt aktiv.", "install") from exc

    old = read_pointer(root)
    old_current = str(old.get("current") or "")
    old_version = normalize_version(old.get("version") or "") or normalize_version(old.get("previous_version") or "")
    previous = ""
    previous_version = ""
    if old_current and old_current != f"app-versions/{version}" and _relative_dir_ok(root, old_current):
        previous = old_current
        previous_version = old_version or Path(old_current).name
    elif not old_current and (root / "main.py").is_file():
        # Erste Installation aus dem normalen App-Ordner: dieser Ordner bleibt der Rückfall.
        previous = "."
        previous_version = old_version or __version__
    pointer = {
        "current": f"app-versions/{version}",
        "version": version,
        "previous": previous,
        "previous_version": previous_version,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        pointer_path = _write_pointer(root, pointer)
    except UpdateError:
        # Neu entpackte Version wieder entfernen, alter Zeiger gilt weiter.
        shutil.rmtree(target, ignore_errors=True)
        raise
    return {
        "version": version,
        "app_dir": str(target),
        "previous": previous,
        "previous_version": previous_version,
        "pointer": str(pointer_path),
    }


# --------------------------------------------------------------------------- Vormerken (offene Position / Live-Handel)
def must_defer_install(trading_mode: str, has_open_position: bool, position_is_live: bool | None = None) -> str:
    """Grund, warum jetzt nicht installiert werden darf ("" = Installation ist jetzt in Ordnung)."""
    live = str(trading_mode or "").lower() == "live"
    if has_open_position:
        if position_is_live is None:
            position_is_live = live
        return "offene Live-Position" if position_is_live else "offene Papier-Position"
    if live:
        return "Live-Handel ist aktiv"
    return ""


def updates_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "updates"


def pending_zip_path(data_dir: Path) -> Path:
    return updates_dir(data_dir) / "pending.zip"


def pending_meta_path(data_dir: Path) -> Path:
    return updates_dir(data_dir) / "pending.json"


def load_pending_update(data_dir: Path) -> dict | None:
    """Liefert die vorgemerkte Update-Beschreibung (oder None)."""
    try:
        with open(pending_meta_path(data_dir), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if not normalize_version(data.get("version")) or not pending_zip_path(data_dir).is_file():
        return None
    return data


def discard_pending_update(data_dir: Path) -> None:
    for path in (pending_meta_path(data_dir), pending_zip_path(data_dir)):
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass


def stage_pending_update(data_dir: Path, zip_path: Path, manifest: dict, source: str) -> dict:
    """Merkt ein geprüftes Update für den nächsten Start vor (Kopie im Datenordner)."""
    version = normalize_version(manifest.get("version"))
    if not version:
        raise UpdateError("Ungültige Update-Beschreibung.", "manifest")
    folder = updates_dir(data_dir)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise UpdateError(f"Das Update konnte nicht vorgemerkt werden ({exc}).", "pending") from exc
    info = {
        "version": version,
        "url": str(manifest.get("url") or ""),
        "sha256": str(manifest.get("sha256") or ""),
        "size": int(manifest.get("size") or 0),
        "notes": _short_notes(manifest.get("notes", "")),
        "source": str(source or ""),
        "staged_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    tmp = pending_zip_path(data_dir).with_name("pending.zip.tmp")
    try:
        shutil.copyfile(zip_path, tmp)
        os.replace(tmp, pending_zip_path(data_dir))
        meta_tmp = pending_meta_path(data_dir).with_suffix(".json.tmp")
        with open(meta_tmp, "w", encoding="utf-8") as fh:
            json.dump(info, fh, ensure_ascii=False, indent=2)
        os.replace(meta_tmp, pending_meta_path(data_dir))
    except OSError as exc:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise UpdateError(f"Das Update konnte nicht vorgemerkt werden ({exc}).", "pending") from exc
    return info


def apply_pending_update(
    data_dir: Path,
    install_root: Path,
    current_version: str | None = None,
    python_exe: str | None = None,
    health_timeout: float = HEALTH_TIMEOUT,
) -> dict:
    """Installiert ein vorgemerktes Update beim Start. Wirft nie; liefert Status-Dict.

    ``{"status": "none"}`` | ``{"status": "installed", "version", "message"}`` |
    ``{"status": "error", "version", "message"}``
    """
    pending = load_pending_update(data_dir)
    if not pending:
        return {"status": "none"}
    version = normalize_version(pending.get("version"))
    zip_path = pending_zip_path(data_dir)
    try:
        manifest = {
            "version": version,
            "sha256": str(pending.get("sha256") or ""),
            "size": int(pending.get("size") or 0),
            "url": str(pending.get("url") or ""),
        }
        verify_package_file(zip_path, manifest)
        inspect_update_package(zip_path, manifest, current_version or __version__)
        result = install_package(
            zip_path, version, install_root, python_exe=python_exe, health_timeout=health_timeout
        )
    except UpdateError as exc:
        discard_pending_update(data_dir)
        return {"status": "error", "version": version, "message": f"Vorgemerktes Update auf Version {version} konnte nicht installiert werden: {exc.message}"}
    except Exception as exc:  # noqa: BLE001 – Start nie blockieren
        discard_pending_update(data_dir)
        return {"status": "error", "version": version, "message": f"Unerwarteter Fehler: {exc}"}
    discard_pending_update(data_dir)
    return {
        "status": "installed",
        "version": result["version"],
        "message": f"Update auf Version {result['version']} wurde installiert. Beim nächsten Start läuft die neue Version.",
    }
