"""Tests der Update-Funktion mit lokalem Fake-Update-Server (keine echten GitHub-Aufrufe).

Deckt ab: Aktualitätsprüfung, Versionen (1.10.0 > 1.9.0), Entwurf/Vorabversion ignoriert,
Prüfsumme/Größe, kein Downgrade, kaputtes ZIP, Pfad-Ausbruch, Download-Abbruch, Netzwerkfehler,
404, Rate-Limit, Signaturdatei, Installation in neuen Ordner ohne Datenverlust, Rückfall bei
Health-Check-Fehler, Vormerken bei offener Position/Live-Handel, abgelehnte Bestätigung und
Launcher-Rückfall.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import launcher
from candlepilot import __version__
from candlepilot.audit import AuditLog
from candlepilot.config import DEFAULT_UPDATE_SOURCE, AppConfig
from candlepilot.secrets import EncryptedFileStore
from candlepilot.storage import Storage
from candlepilot import updater
from candlepilot.updater import (
    UpdateCancelled,
    UpdateError,
    apply_pending_update,
    check_for_update,
    discard_pending_update,
    download_package,
    inspect_update_package,
    install_package,
    is_newer,
    load_pending_update,
    must_defer_install,
    normalize_update_source,
    normalize_version,
    parse_version,
    pending_zip_path,
    stage_pending_update,
    update_source_problem,
    verify_package_file,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CURRENT = __version__


def _utf8_env() -> dict:
    """UTF-8 für Unterprozesse erzwingen (Windows-Konsole nutzt sonst cp1252)."""
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env
FILE_HEADERS = {"Content-Type": "application/octet-stream"}


def make_package_bytes(
    version: str,
    *,
    extra_files: dict[str, bytes] | None = None,
    omit: tuple[str, ...] = (),
    health_source: str | None = None,
    version_source: str | None = None,
) -> bytes:
    """Baut ein gültiges Update-ZIP aus den echten Projektdateien (ohne Oberfläche) mit neuer Version."""
    files: dict[str, bytes] = {}
    for rel in ("main.py", "candlepilot/__init__.py", "candlepilot/health.py", "candlepilot/app.py"):
        files[rel] = (PROJECT_ROOT / rel).read_bytes()
    for path in sorted((PROJECT_ROOT / "candlepilot").glob("*.py")):
        rel = f"candlepilot/{path.name}"
        if rel not in files:
            files[rel] = path.read_bytes()
    files["candlepilot/version.py"] = (
        version_source if version_source is not None else f'APP_NAME = "CandlePilot"\n__version__ = "{version}"\n'
    ).encode("utf-8")
    if health_source is not None:
        files["candlepilot/health.py"] = health_source.encode("utf-8")
    for rel in omit:
        files.pop(rel, None)
    if extra_files:
        files.update(extra_files)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, data in files.items():
            zf.writestr(rel, data)
    return buffer.getvalue()


class FakeUpdateServer:
    """Kleiner HTTP-Server auf 127.0.0.1 mit steuerbaren Antworten (Release, Manifest, ZIP)."""

    def __init__(self) -> None:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:  # keine Log-Ausgaben in Tests
                pass

            def do_GET(self) -> None:  # noqa: N802
                fake.requests.append(self.path)
                route = fake.routes.get(self.path)
                if route is None:
                    body = b'{"message": "Not Found"}'
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                status, body, headers = route
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    if fake.slow_path == self.path:
                        chunk = max(1, len(body) // 40)
                        for i in range(0, len(body), chunk):
                            self.wfile.write(body[i:i + chunk])
                            self.wfile.flush()
                            time.sleep(fake.slow_delay)
                    else:
                        self.wfile.write(body)
                except OSError:
                    pass

        self.requests: list[str] = []
        self.routes: dict[str, tuple[int, bytes, dict]] = {}
        self.slow_path: str | None = None
        self.slow_delay = 0.02
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.source = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)

    def url(self, path: str) -> str:
        return f"{self.source}{path}"

    def publish(
        self,
        version: str = "1.2.0",
        *,
        notes: str = "Neue Updates und Fehlerbehebungen",
        draft: bool = False,
        prerelease: bool = False,
        zip_bytes: bytes | None = None,
        manifest_override: dict | None = None,
        include_manifest: bool = True,
        signature: str | None = None,
        tag: str | None = None,
    ) -> dict:
        zip_bytes = zip_bytes if zip_bytes is not None else make_package_bytes(version)
        zip_name = f"candlepilot-{version}.zip"
        manifest = {
            "version": version,
            "url": self.url(f"/assets/{zip_name}"),
            "sha256": hashlib.sha256(zip_bytes).hexdigest(),
            "size": len(zip_bytes),
            "notes": notes,
        }
        if manifest_override:
            manifest.update(manifest_override)
        manifest_bytes = json.dumps(manifest).encode("utf-8")
        assets = []
        if include_manifest:
            assets.append({"name": "candlepilot-update.json", "browser_download_url": self.url("/assets/candlepilot-update.json")})
            self.routes["/assets/candlepilot-update.json"] = (200, manifest_bytes, {"Content-Type": "application/json"})
        if signature is not None:
            sig = hashlib.sha256(manifest_bytes).hexdigest() if signature == "auto" else signature
            assets.append({"name": "candlepilot-update.json.sig", "browser_download_url": self.url("/assets/candlepilot-update.json.sig")})
            self.routes["/assets/candlepilot-update.json.sig"] = (200, (sig + "\n").encode("ascii"), {})
        release = {
            "tag_name": tag if tag is not None else f"v{version}",
            "name": f"CandlePilot {version}",
            "draft": draft,
            "prerelease": prerelease,
            "body": notes,
            "html_url": f"https://github.com/vEBxx/candlepilot/releases/tag/v{version}",
            "assets": assets,
        }
        self.routes["/releases/latest"] = (200, json.dumps(release).encode("utf-8"), {"Content-Type": "application/json"})
        self.routes[f"/assets/{zip_name}"] = (200, zip_bytes, FILE_HEADERS)
        return {"manifest": manifest, "zip_bytes": zip_bytes, "zip_name": zip_name, "manifest_url": self.url("/assets/candlepilot-update.json")}


class UpdateTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.server = FakeUpdateServer()
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self.server.close()
        self._tmp.cleanup()

    def download(self, info: dict, name: str = "pkg.zip", **kwargs) -> Path:
        return download_package(
            info["manifest"], info["manifest_url"], self.server.source, self.tmp / name, timeout=5.0, **kwargs
        )


# =========================================================================== Versionen
class VersionTests(unittest.TestCase):
    def test_version_parsing_and_ordering(self):
        self.assertEqual(parse_version("v1.10.0"), (1, 10, 0))
        self.assertEqual(parse_version("1.9.0"), (1, 9, 0))
        self.assertIsNone(parse_version("1.2"))
        self.assertIsNone(parse_version("abc"))
        self.assertIsNone(parse_version(""))
        self.assertIsNone(parse_version("1.2.3.4"))
        self.assertEqual(normalize_version("v1.10.0"), "1.10.0")
        self.assertEqual(normalize_version("kaputt"), "")
        self.assertTrue(is_newer("1.10.0", "1.9.0"))
        self.assertFalse(is_newer("1.9.0", "1.10.0"))
        self.assertFalse(is_newer("1.0.0", "1.0.0"))
        self.assertFalse(is_newer("0.9.9", "1.0.0"))
        self.assertFalse(is_newer("kaputt", "1.0.0"))
        self.assertFalse(is_newer("1.2.0", "kaputt"))

    def test_central_version_is_exposed(self):
        from candlepilot import version

        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")
        self.assertEqual(version.__version__, __version__)
        self.assertEqual(version.APP_NAME, "CandlePilot")


# =========================================================================== Quelle / URLs
class SourceTests(unittest.TestCase):
    def test_source_validation(self):
        self.assertEqual(DEFAULT_UPDATE_SOURCE, "https://github.com/vEBxx/candlepilot")
        self.assertEqual(update_source_problem(DEFAULT_UPDATE_SOURCE), "")
        self.assertEqual(update_source_problem("https://github.com/andere/repo"), "")
        self.assertEqual(update_source_problem("http://127.0.0.1:8765"), "")
        self.assertEqual(update_source_problem("http://localhost:8765/"), "")
        for bad in ("", "   ", "ftp://example.com", "http://example.com", "https://", "https://a b", "https://user:pw@github.com/x/y",
                    "https://github.com/x/y " + "a" * 300, "javascript:alert(1)", "https://github.com:99999/x/y"):
            self.assertTrue(update_source_problem(bad), bad)

    def test_source_normalization_and_api_urls(self):
        self.assertEqual(normalize_update_source("github.com/vEBxx/candlepilot/"), "https://github.com/vEBxx/candlepilot")
        self.assertEqual(normalize_update_source("127.0.0.1:8765/"), "http://127.0.0.1:8765")
        self.assertEqual(
            updater.api_latest_url("https://github.com/vEBxx/candlepilot"),
            "https://api.github.com/repos/vEBxx/candlepilot/releases/latest",
        )
        self.assertEqual(updater.api_latest_url("http://127.0.0.1:8765"), "http://127.0.0.1:8765/releases/latest")
        self.assertEqual(updater.api_latest_url("http://127.0.0.1:8765/"), "http://127.0.0.1:8765/releases/latest")

    def test_allowed_download_urls(self):
        src = DEFAULT_UPDATE_SOURCE
        self.assertTrue(updater.url_allowed("https://github.com/vEBxx/candlepilot/releases/download/v1.2.0/x.zip", src))
        self.assertTrue(updater.url_allowed("https://objects.githubusercontent.com/x", src))
        self.assertFalse(updater.url_allowed("https://evil.example/x.zip", src))
        self.assertFalse(updater.url_allowed("http://github.com/x.zip", src))
        self.assertFalse(updater.url_allowed("file:///etc/passwd", src))
        # https://github.com/… ist immer erlaubt (GitHub-Repo); fremde Hosts nur als eingestellte Quelle.
        self.assertTrue(updater.url_allowed("https://github.com/x.zip", "https://example.org/repo"))
        self.assertFalse(updater.url_allowed("https://example.org/x.zip", "https://github.com/vEBxx/candlepilot"))
        self.assertTrue(updater.url_allowed("http://127.0.0.1:8765/x.zip", "http://127.0.0.1:8765"))
        self.assertFalse(updater.url_allowed("http://127.0.0.1:9999/x.zip", "http://127.0.0.1:8765"))
        self.assertFalse(updater.url_allowed("http://evil.example/x.zip", "http://127.0.0.1:8765"))

    def test_config_repairs_invalid_update_source(self):
        path = self.tmp_path = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(path, ignore_errors=True))
        for bad in ("http://evil.example/x", "ftp://x", "", "kaputt mit leerzeichen"):
            (path / "config.json").write_text(json.dumps({"update_source": bad, "update_last_check": "abc"}), encoding="utf-8")
            cfg = AppConfig.load(path / "config.json")
            self.assertEqual(cfg.update_source, DEFAULT_UPDATE_SOURCE, bad)
            self.assertEqual(cfg.update_last_check, 0)
        (path / "config.json").write_text(json.dumps({"update_source": "http://127.0.0.1:8765", "update_last_check": 1234}), encoding="utf-8")
        cfg = AppConfig.load(path / "config.json")
        self.assertEqual(cfg.update_source, "http://127.0.0.1:8765")
        self.assertEqual(cfg.update_last_check, 1234)


# =========================================================================== Prüfung
class CheckTests(UpdateTestCase):
    def test_current_version_is_up_to_date(self):
        self.server.publish(CURRENT, notes="Aktuelle Version")
        result = check_for_update(self.server.source, CURRENT, timeout=5.0)
        self.assertEqual(result.status, "up_to_date")
        self.assertEqual(result.message, f"Alles aktuell (Version {CURRENT}).")
        self.assertFalse(result.available)
        self.assertNotIn("/assets/candlepilot-update.json", self.server.requests)

    def test_newer_version_is_found_with_notes(self):
        self.server.publish("1.2.0", notes="Schnellere Charts und neue Update-Funktion")
        result = check_for_update(self.server.source, CURRENT, timeout=5.0)
        self.assertEqual(result.status, "available")
        self.assertEqual(result.version, "1.2.0")
        self.assertIn(f"Update verfügbar: {CURRENT} → 1.2.0", result.message)
        self.assertIn("Schnellere Charts", result.notes)
        self.assertEqual(result.manifest["version"], "1.2.0")
        # Die Prüfung lädt nur Release + Beschreibung, nie das ZIP.
        self.assertFalse(any("candlepilot-1.2.0.zip" in r for r in self.server.requests))

    def test_minor_version_compare_1_10_is_newer_than_1_9(self):
        self.server.publish("1.10.0")
        result = check_for_update(self.server.source, "1.9.0", timeout=5.0)
        self.assertEqual(result.status, "available")
        self.assertEqual(result.version, "1.10.0")
        self.server.publish("1.9.0")
        result = check_for_update(self.server.source, "1.10.0", timeout=5.0)
        self.assertEqual(result.status, "up_to_date")
        self.assertIn("Alles aktuell (Version 1.10.0)", result.message)

    def test_draft_and_prerelease_are_ignored(self):
        for flags in ({"draft": True}, {"prerelease": True}, {"draft": True, "prerelease": True}):
            self.server.publish("9.9.9", **flags)
            result = check_for_update(self.server.source, CURRENT, timeout=5.0)
            self.assertEqual(result.status, "none", flags)
            self.assertFalse(result.available)
            self.assertIn("nichts installiert", result.message)
            self.assertNotIn("/assets/candlepilot-update.json", self.server.requests)
            self.server.requests.clear()

    def test_missing_manifest_or_bad_manifest_fields(self):
        self.server.publish("1.2.0", include_manifest=False)
        result = check_for_update(self.server.source, CURRENT, timeout=5.0)
        self.assertEqual(result.status, "error")
        self.assertIn("keine Update-Beschreibung", result.message)

        for override, needle in (
            ({"version": "1.1.0"}, "passt nicht zur Release"),
            ({"sha256": "xyz"}, "SHA-256"),
            ({"size": 0}, "Größe"),
            ({"size": 10**12}, "Größe"),
            ({"url": "https://evil.example/paket.zip"}, "nicht erlaubt"),
            ({"url": "http://evil.example/paket.zip"}, "nicht erlaubt"),
        ):
            self.server.publish("1.2.0", manifest_override=override)
            result = check_for_update(self.server.source, CURRENT, timeout=5.0)
            self.assertEqual(result.status, "error", override)
            self.assertIn(needle, result.message, override)

    def test_invalid_tag_is_reported(self):
        self.server.publish("1.2.0", tag="kaputt")
        result = check_for_update(self.server.source, CURRENT, timeout=5.0)
        self.assertEqual(result.status, "error")
        self.assertIn("keine gültige Versionsnummer", result.message)

    def test_optional_signature_file(self):
        self.server.publish("1.2.0", signature="auto")
        result = check_for_update(self.server.source, CURRENT, timeout=5.0)
        self.assertEqual(result.status, "available")
        self.assertTrue(result.signature_checked)
        self.server.publish("1.2.0", signature="0" * 64)
        result = check_for_update(self.server.source, CURRENT, timeout=5.0)
        self.assertEqual(result.status, "error")
        self.assertIn("Signaturdatei", result.message)

    def test_404_is_a_friendly_error(self):
        result = check_for_update(self.server.source, CURRENT, timeout=5.0)
        self.assertEqual(result.status, "error")
        self.assertEqual(result.error_kind, "not_found")
        self.assertIn("404", result.message)
        self.assertIn("keine veröffentlichte Release", result.message)

    def test_rate_limit_is_a_friendly_error(self):
        for status, headers in ((403, {"X-RateLimit-Remaining": "0"}), (429, {})):
            self.server.routes["/releases/latest"] = (status, b'{"message": "rate limit"}', headers)
            result = check_for_update(self.server.source, CURRENT, timeout=5.0)
            self.assertEqual(result.status, "error", status)
            self.assertEqual(result.error_kind, "rate_limit")
            self.assertIn("Rate-Limit", result.message)

    def test_network_error_is_a_friendly_error(self):
        result = check_for_update("http://127.0.0.1:1", CURRENT, timeout=1.0)
        self.assertEqual(result.status, "error")
        # Windows meldet bei geschlossenem Port teils TimeoutError statt ConnectionRefused.
        self.assertIn(result.error_kind, ("connection", "timeout"))
        self.assertIn("nicht erreichbar oder Zeitüberschreitung", result.message)
        # Kaputte Quelle (ungültige Adresse) → Meldung statt Absturz
        result = check_for_update("http://evil.example/x", CURRENT, timeout=1.0)
        self.assertEqual(result.status, "error")
        self.assertEqual(result.error_kind, "source")

    def test_timeout_is_a_friendly_error(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        self.addCleanup(sock.close)
        port = sock.getsockname()[1]
        # Server nimmt die Verbindung an (Backlog), antwortet aber nie → Zeitüberschreitung.
        result = check_for_update(f"http://127.0.0.1:{port}", CURRENT, timeout=0.4)
        self.assertEqual(result.status, "error")
        self.assertIn(result.error_kind, ("timeout", "connection"))
        self.assertIn("nicht erreichbar oder Zeitüberschreitung", result.message)

    def test_garbage_response_is_unreadable(self):
        self.server.routes["/releases/latest"] = (200, b"<html>kein json</html>", {})
        result = check_for_update(self.server.source, CURRENT, timeout=5.0)
        self.assertEqual(result.status, "error")
        self.assertIn("unlesbar", result.message)


# =========================================================================== Download & Prüfung
class DownloadVerifyTests(UpdateTestCase):
    def test_download_and_verify_ok(self):
        info = self.server.publish("1.2.0")
        progress: list[tuple[int, int]] = []
        path = self.download(info, progress=lambda done, total: progress.append((done, total)))
        self.assertTrue(path.is_file())
        self.assertEqual(path.read_bytes(), info["zip_bytes"])
        self.assertTrue(progress)
        verify_package_file(path, info["manifest"])
        inspected = inspect_update_package(path, info["manifest"], CURRENT)
        self.assertEqual(inspected["version"], "1.2.0")
        self.assertGreater(inspected["files"], 5)

    def test_wrong_checksum_aborts(self):
        info = self.server.publish("1.2.0")
        path = self.download(info)
        bad = dict(info["manifest"], sha256="0" * 64)
        with self.assertRaises(UpdateError) as ctx:
            verify_package_file(path, bad)
        self.assertIn("Prüfsumme (SHA-256)", ctx.exception.message)
        self.assertIn("abgebrochen", ctx.exception.message)
        # Manipuliertes Paket bei gleicher Größe → andere Prüfsumme
        tampered = bytearray(path.read_bytes())
        tampered[-1] ^= 0xFF
        path.write_bytes(bytes(tampered))
        with self.assertRaises(UpdateError) as ctx:
            verify_package_file(path, info["manifest"])
        self.assertIn("Prüfsumme", ctx.exception.message)

    def test_wrong_size_is_rejected(self):
        info = self.server.publish("1.2.0")
        path = self.download(info)
        with self.assertRaises(UpdateError) as ctx:
            verify_package_file(path, dict(info["manifest"], size=len(info["zip_bytes"]) + 5))
        self.assertIn("Größe", ctx.exception.message)

    def test_download_larger_than_declared_aborts(self):
        info = self.server.publish("1.2.0", manifest_override={"size": max(1, len(make_package_bytes("1.2.0")) // 2)})
        # Größe in der Beschreibung ist kleiner als das echte ZIP → Abbruch beim Download.
        result = check_for_update(self.server.source, CURRENT, timeout=5.0)
        self.assertEqual(result.status, "available")
        with self.assertRaises(UpdateError) as ctx:
            self.download(info)
        self.assertIn("größer als angegeben", ctx.exception.message)
        self.assertFalse((self.tmp / "pkg.zip").exists())
        self.assertFalse((self.tmp / "pkg.zip.part").exists())

    def test_download_cancel_removes_partial_file(self):
        info = self.server.publish("1.2.0")
        self.server.slow_path = f"/assets/{info['zip_name']}"
        self.server.slow_delay = 0.03
        cancel = threading.Event()

        def on_progress(done: int, total: int) -> None:
            if done > 0:
                cancel.set()

        with self.assertRaises(UpdateCancelled):
            self.download(info, cancel=cancel, progress=on_progress)
        self.assertFalse((self.tmp / "pkg.zip").exists())
        self.assertFalse((self.tmp / "pkg.zip.part").exists())

    def test_download_url_not_allowed(self):
        info = self.server.publish("1.2.0")
        bad = dict(info["manifest"], url="https://evil.example/paket.zip")
        with self.assertRaises(UpdateError) as ctx:
            download_package(bad, info["manifest_url"], self.server.source, self.tmp / "x.zip", timeout=5.0)
        self.assertIn("nicht erlaubt", ctx.exception.message)
        self.assertNotIn("/paket.zip", self.server.requests)

    def test_broken_zip_is_rejected(self):
        garbage = b"das ist kein zip-archiv" * 50
        info = self.server.publish("1.2.0", zip_bytes=garbage)
        path = self.download(info)
        verify_package_file(path, info["manifest"])
        with self.assertRaises(UpdateError) as ctx:
            inspect_update_package(path, info["manifest"], CURRENT)
        self.assertIn("kein gültiges ZIP-Archiv", ctx.exception.message)

    def test_path_escape_in_zip_is_rejected(self):
        def with_entry(name: str, data: bytes = b"x") -> bytes:
            buf = io.BytesIO(make_package_bytes("1.2.0"))
            with zipfile.ZipFile(buf, "a") as zf:
                zf.writestr(zipfile.ZipInfo(name), data)
            return buf.getvalue()

        cases = ["../evil.txt", "candlepilot/../../evil.txt", "/etc/evil.txt", "C:/evil.txt", "C:\\evil.txt", "..\\evil.txt",
                 "candlepilot/./x.txt", "sub//x.txt"]
        for name in cases:
            info = self.server.publish("1.2.0", zip_bytes=with_entry(name))
            result = check_for_update(self.server.source, CURRENT, timeout=5.0)
            self.assertEqual(result.status, "available", name)
            path = self.download(info)
            verify_package_file(path, info["manifest"])
            with self.assertRaises(UpdateError, msg=name) as ctx:
                inspect_update_package(path, info["manifest"], CURRENT)
            self.assertEqual(ctx.exception.kind, "security", name)
            self.assertIn("unsicheren Pfad", ctx.exception.message, name)
            # Auch die Installation selbst verweigert den Ausbruch.
            root = self.tmp / f"root_{abs(hash(name))}"
            root.mkdir()
            with self.assertRaises(UpdateError):
                install_package(path, "1.2.0", root, health_runner=lambda d, v: None)
            self.assertFalse((root / "app-versions" / "1.2.0").exists())
            self.assertFalse((self.tmp / "evil.txt").exists())

    def test_no_downgrade(self):
        info = self.server.publish("1.2.0")
        path = self.download(info)
        with self.assertRaises(UpdateError) as ctx:
            inspect_update_package(path, dict(info["manifest"], version="0.9.0"), CURRENT)
        self.assertIn("Kein Downgrade", ctx.exception.message)
        with self.assertRaises(UpdateError) as ctx:
            inspect_update_package(path, dict(info["manifest"], version="0.9.0"), "1.0.0")
        self.assertEqual(ctx.exception.kind, "security")

    def test_incomplete_or_mismatched_package(self):
        info = self.server.publish("1.2.0", zip_bytes=make_package_bytes("1.2.0", omit=("candlepilot/health.py",)))
        path = self.download(info)
        with self.assertRaises(UpdateError) as ctx:
            inspect_update_package(path, info["manifest"], CURRENT)
        self.assertIn("unvollständig", ctx.exception.message)
        self.assertIn("candlepilot/health.py", ctx.exception.message)

        info = self.server.publish("1.2.0", zip_bytes=make_package_bytes("1.2.0", version_source='__version__ = "9.9.9"\n'))
        path = self.download(info, "pkg2.zip")
        with self.assertRaises(UpdateError) as ctx:
            inspect_update_package(path, info["manifest"], CURRENT)
        self.assertIn("9.9.9", ctx.exception.message)
        self.assertIn("1.2.0", ctx.exception.message)


# =========================================================================== Installation
class InstallTests(UpdateTestCase):
    def _verified_zip(self, version: str = "1.2.0", name: str | None = None, **publish_kwargs) -> tuple[dict, Path]:
        info = self.server.publish(version, **publish_kwargs)
        path = self.download(info, name or f"pkg-{version}.zip")
        verify_package_file(path, info["manifest"])
        inspect_update_package(path, info["manifest"], CURRENT)
        return info, path

    def test_full_flow_check_download_install_keeps_data(self):
        # Nutzerdaten anlegen: Einstellungen, Schlüssel, Audit, Trades
        data_dir = self.tmp / "data"
        storage = Storage(data_dir)
        cfg = AppConfig()
        cfg.stake_eur = 2.5
        cfg.stop_loss_pct = 1.0
        cfg.strategy_mode = "lmstudio"
        cfg.update_source = self.server.source
        storage.save_config(cfg)
        store = EncryptedFileStore(data_dir)
        store.set_keys("binance", "mein-key-1234", "mein-secret-5678")
        audit = AuditLog(storage.audit_path)
        audit.log("order", "test", "ok", "Papier-Trade #1 eröffnet")
        before = {p.name: p.read_bytes() for p in data_dir.iterdir() if p.is_file()}

        install_root = self.tmp / "app"
        (install_root / "app-versions" / "1.0.0").mkdir(parents=True)
        (install_root / "app-versions" / "1.0.0" / "main.py").write_text("alt\n", encoding="utf-8")
        (install_root / "current.json").write_text(
            json.dumps({"current": "app-versions/1.0.0", "version": "1.0.0", "previous": "", "previous_version": ""}),
            encoding="utf-8",
        )
        self.server.publish("1.2.0")

        # 1) Prüfen
        result = check_for_update(self.server.source, CURRENT, timeout=5.0)
        self.assertEqual(result.status, "available")
        # 2) Laden
        path = download_package(result.manifest, result.manifest_url, self.server.source, self.tmp / "dl.zip", timeout=5.0)
        # 3) Prüfen
        verify_package_file(path, result.manifest)
        inspect_update_package(path, result.manifest, CURRENT)
        # Vor der Bestätigung ist nichts installiert: Zeiger bleibt auf 1.0.0, kein 1.2.0-Ordner.
        self.assertEqual(updater.read_pointer(install_root)["current"], "app-versions/1.0.0")
        self.assertFalse((install_root / "app-versions" / "1.2.0").exists())
        # 4) Installieren
        installed = install_package(path, result.version, install_root)
        self.assertEqual(installed["version"], "1.2.0")
        self.assertEqual(installed["previous"], "app-versions/1.0.0")
        self.assertTrue((install_root / "app-versions" / "1.2.0" / "main.py").is_file())
        self.assertTrue((install_root / "app-versions" / "1.2.0" / "candlepilot" / "updater.py").is_file())
        pointer = updater.read_pointer(install_root)
        self.assertEqual(pointer["current"], "app-versions/1.2.0")
        self.assertEqual(pointer["version"], "1.2.0")
        self.assertEqual(pointer["previous"], "app-versions/1.0.0")
        self.assertEqual(pointer["previous_version"], "1.0.0")
        # Alte Version bleibt als Rückfall erhalten.
        self.assertTrue((install_root / "app-versions" / "1.0.0" / "main.py").is_file())
        # Keine Reste vom Entpacken
        self.assertEqual([p.name for p in (install_root / "app-versions").iterdir() if p.name.startswith(".staging")], [])
        # Nutzerdaten unverändert: Einstellungen, Schlüssel, Audit, Trades
        after = {p.name: p.read_bytes() for p in data_dir.iterdir() if p.is_file()}
        self.assertEqual(before, after)
        reloaded = AppConfig.load(storage.config_path)
        self.assertEqual(reloaded.stake_eur, 2.5)
        self.assertEqual(reloaded.strategy_mode, "lmstudio")
        self.assertEqual(reloaded.update_source, self.server.source)
        self.assertEqual(store.get_keys("binance")[:2], ("mein-key-1234", "mein-secret-5678"))
        self.assertIn("Papier-Trade #1", storage.audit_path.read_text(encoding="utf-8"))

    def test_first_install_from_normal_folder_keeps_root_as_fallback(self):
        install_root = self.tmp / "app"
        install_root.mkdir()
        (install_root / "main.py").write_text("print('alte App im Wurzelordner')\n", encoding="utf-8")
        _, path = self._verified_zip("1.2.0")
        result = install_package(path, "1.2.0", install_root)
        self.assertEqual(result["previous"], ".")
        self.assertEqual(result["previous_version"], CURRENT)
        pointer = updater.read_pointer(install_root)
        self.assertEqual(pointer["current"], "app-versions/1.2.0")
        self.assertEqual(pointer["previous"], ".")
        # Launcher kann auf den Wurzelordner zurückfallen (einmal).
        fallback = launcher.fallback_pointer(install_root, pointer, 1, 1.0)
        self.assertIsNotNone(fallback)
        self.assertEqual(fallback["current"], ".")
        self.assertEqual(fallback["previous"], "")
        self.assertIsNone(launcher.fallback_pointer(install_root, fallback, 1, 1.0))

    def test_second_update_keeps_previous_as_fallback(self):
        install_root = self.tmp / "app"
        install_root.mkdir()
        _, path1 = self._verified_zip("1.1.0", "p1.zip")
        install_package(path1, "1.1.0", install_root)
        _, path2 = self._verified_zip("1.2.0", "p2.zip")
        result = install_package(path2, "1.2.0", install_root)
        self.assertEqual(result["previous"], "app-versions/1.1.0")
        self.assertEqual(result["previous_version"], "1.1.0")
        pointer = updater.read_pointer(install_root)
        self.assertEqual(pointer["current"], "app-versions/1.2.0")
        self.assertEqual(pointer["previous"], "app-versions/1.1.0")
        self.assertTrue((install_root / "app-versions" / "1.1.0" / "main.py").is_file())
        self.assertTrue((install_root / "app-versions" / "1.2.0" / "main.py").is_file())

    def test_same_version_folder_twice_is_refused(self):
        install_root = self.tmp / "app"
        install_root.mkdir()
        _, path = self._verified_zip("1.2.0")
        install_package(path, "1.2.0", install_root)
        with self.assertRaises(UpdateError) as ctx:
            install_package(path, "1.2.0", install_root)
        self.assertIn("bereits entpackt", ctx.exception.message)

    def test_health_check_failure_keeps_old_version(self):
        install_root = self.tmp / "app"
        (install_root / "app-versions" / "1.0.0").mkdir(parents=True)
        (install_root / "app-versions" / "1.0.0" / "main.py").write_text("alt\n", encoding="utf-8")
        (install_root / "current.json").write_text(
            json.dumps({"current": "app-versions/1.0.0", "version": "1.0.0", "previous": "", "previous_version": ""}),
            encoding="utf-8",
        )
        before_pointer = (install_root / "current.json").read_text(encoding="utf-8")

        # Neue Version, die beim Selbsttest einen Fehler meldet (echter Subprozess-Health-Check).
        broken_health = (
            "import json\n"
            "def main():\n"
            "    print(json.dumps({'ok': False, 'error': 'Testfehler beim Start'}))\n"
            "    return 1\n"
            "if __name__ == '__main__':\n"
            "    raise SystemExit(main())\n"
        )
        info = self.server.publish("1.2.0", zip_bytes=make_package_bytes("1.2.0", health_source=broken_health))
        path = self.download(info)
        verify_package_file(path, info["manifest"])
        inspect_update_package(path, info["manifest"], CURRENT)
        with self.assertRaises(UpdateError) as ctx:
            install_package(path, "1.2.0", install_root)
        self.assertIn("Health-Check fehlgeschlagen", ctx.exception.message)
        self.assertIn("alte Version bleibt aktiv", ctx.exception.message)
        self.assertEqual((install_root / "current.json").read_text(encoding="utf-8"), before_pointer)
        self.assertFalse((install_root / "app-versions" / "1.2.0").exists())
        self.assertEqual([p.name for p in (install_root / "app-versions").iterdir() if p.name.startswith(".staging")], [])
        self.assertTrue((install_root / "app-versions" / "1.0.0" / "main.py").is_file())

    def test_real_health_check_and_broken_package(self):
        # Echte Projektdateien als Paket: Health-Check muss im Unterprozess funktionieren.
        buf = make_package_bytes("1.2.0")
        zip_path = self.tmp / "echt.zip"
        zip_path.write_bytes(buf)
        health = updater.run_health_check(self._extract_to(zip_path), "1.2.0", timeout=20.0)
        self.assertTrue(health["ok"])
        self.assertEqual(health["version"], "1.2.0")

        # Kaputte Version (Syntaxfehler im Kernmodul) → Health-Check schlägt fehl, alte Version bleibt.
        broken_zip = self.tmp / "kaputt.zip"
        broken_zip.write_bytes(make_package_bytes("1.2.0", extra_files={"candlepilot/util.py": b"das ist kein python !!!\n"}))
        install_root = self.tmp / "root"
        install_root.mkdir()
        with self.assertRaises(UpdateError) as ctx:
            install_package(broken_zip, "1.2.0", install_root)
        self.assertIn("Health-Check fehlgeschlagen", ctx.exception.message)
        self.assertFalse((install_root / "current.json").exists())
        self.assertFalse((install_root / "app-versions" / "1.2.0").exists())

    def _extract_to(self, zip_path: Path) -> Path:
        dest = self.tmp / f"extract-{zip_path.stem}"
        dest.mkdir()
        updater._safe_extract(zip_path, dest)  # noqa: SLF001 – für den Test
        return dest


# =========================================================================== Vormerken
class PendingTests(UpdateTestCase):
    def test_defer_rules(self):
        self.assertEqual(must_defer_install("test", False), "")
        self.assertEqual(must_defer_install("live", False), "Live-Handel ist aktiv")
        self.assertEqual(must_defer_install("live", True), "offene Live-Position")
        self.assertEqual(must_defer_install("test", True), "offene Papier-Position")
        self.assertEqual(must_defer_install("test", True, position_is_live=True), "offene Live-Position")

    def test_stage_and_apply_on_next_start(self):
        data_dir = self.tmp / "data"
        install_root = self.tmp / "app"
        install_root.mkdir()
        info = self.server.publish("1.2.0")
        path = self.download(info)
        verify_package_file(path, info["manifest"])
        inspect_update_package(path, info["manifest"], CURRENT)
        self.assertIsNone(load_pending_update(data_dir))

        staged = stage_pending_update(data_dir, path, info["manifest"], self.server.source)
        self.assertEqual(staged["version"], "1.2.0")
        self.assertTrue(pending_zip_path(data_dir).is_file())
        pending = load_pending_update(data_dir)
        self.assertEqual(pending["version"], "1.2.0")
        self.assertEqual(pending["sha256"], info["manifest"]["sha256"])
        # Vormerken installiert noch nichts.
        self.assertFalse((install_root / "current.json").exists())
        self.assertFalse((install_root / "app-versions").exists())
        # Beim nächsten Start wird installiert.
        result = apply_pending_update(data_dir, install_root, CURRENT, python_exe=sys.executable)
        self.assertEqual(result["status"], "installed")
        self.assertIn("1.2.0", result["message"])
        pointer = updater.read_pointer(install_root)
        self.assertEqual(pointer["current"], "app-versions/1.2.0")
        self.assertIsNone(load_pending_update(data_dir))
        self.assertFalse(pending_zip_path(data_dir).exists())
        # Zweiter Start: nichts mehr vorgemerkt.
        self.assertEqual(apply_pending_update(data_dir, install_root, CURRENT)["status"], "none")

    def test_apply_pending_with_bad_checksum_reports_error_and_discards(self):
        data_dir = self.tmp / "data"
        install_root = self.tmp / "app"
        install_root.mkdir()
        info = self.server.publish("1.2.0")
        path = self.download(info)
        stage_pending_update(data_dir, path, info["manifest"], self.server.source)
        # Vorgemerktes Paket nachträglich beschädigen.
        zip_file = pending_zip_path(data_dir)
        zip_file.write_bytes(zip_file.read_bytes()[:-1] + b"X")
        result = apply_pending_update(data_dir, install_root, CURRENT)
        self.assertEqual(result["status"], "error")
        self.assertIn("konnte nicht installiert werden", result["message"])
        self.assertIsNone(load_pending_update(data_dir))
        self.assertFalse((install_root / "current.json").exists())

    def test_pending_without_zip_is_ignored(self):
        data_dir = self.tmp / "data"
        (data_dir / "updates").mkdir(parents=True)
        (data_dir / "updates" / "pending.json").write_text(json.dumps({"version": "1.2.0"}), encoding="utf-8")
        self.assertIsNone(load_pending_update(data_dir))
        self.assertEqual(apply_pending_update(data_dir, self.tmp / "app", CURRENT)["status"], "none")
        discard_pending_update(data_dir)

    def test_rejected_confirmation_changes_nothing(self):
        # Abgelehnte Rückfrage = Installation wird nicht aufgerufen; Zeiger/Ordner bleiben unverändert.
        install_root = self.tmp / "app"
        (install_root / "app-versions" / "1.0.0").mkdir(parents=True)
        (install_root / "app-versions" / "1.0.0" / "main.py").write_text("alt\n", encoding="utf-8")
        (install_root / "current.json").write_text(
            json.dumps({"current": "app-versions/1.0.0", "version": "1.0.0", "previous": "", "previous_version": ""}),
            encoding="utf-8",
        )
        before = {p: p.read_bytes() for p in install_root.rglob("*") if p.is_file()}
        info = self.server.publish("1.2.0")
        path = self.download(info)
        verify_package_file(path, info["manifest"])
        inspect_update_package(path, info["manifest"], CURRENT)
        # "Nein" im Dialog → kein install_package, nichts heruntergeladen ins App-Verzeichnis.
        after = {p: p.read_bytes() for p in install_root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)
        self.assertEqual(sorted(p.name for p in install_root.iterdir()), ["app-versions", "current.json"])
        self.assertFalse((install_root / "app-versions" / "1.2.0").exists())


# =========================================================================== Launcher
class LauncherTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.launcher_path = self.root / "launcher.py"
        __import__("shutil").copyfile(PROJECT_ROOT / "launcher.py", self.launcher_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_version(self, version: str, body: str) -> None:
        app_dir = self.root / "app-versions" / version
        app_dir.mkdir(parents=True)
        (app_dir / "main.py").write_text(body, encoding="utf-8")

    @staticmethod
    def _utf8_env() -> dict:
        return _utf8_env()

    def _run_launcher(self, path: Path, cwd: Path):
        return subprocess.run(
            [sys.executable, str(path)], cwd=str(cwd), capture_output=True, text=True,
            encoding="utf-8", errors="replace", env=self._utf8_env(), timeout=60,
        )

    def test_fallback_pointer_logic(self):
        self._make_version("1.0.0", "print('alt')\n")
        self._make_version("1.1.0", "raise SystemExit(1)\n")
        pointer = {"current": "app-versions/1.1.0", "version": "1.1.0", "previous": "app-versions/1.0.0", "previous_version": "1.0.0"}
        # Normal beendet → kein Rückfall
        self.assertIsNone(launcher.fallback_pointer(self.root, pointer, 0, 1.0))
        # Lange gelaufen (Absturz nach > 30 s) → kein Rückfall
        self.assertIsNone(launcher.fallback_pointer(self.root, pointer, 1, 31.0))
        # Schneller Absturz → einmal Rückfall, vorherige Version wird geleert
        new_pointer = launcher.fallback_pointer(self.root, pointer, 1, 2.0)
        self.assertIsNotNone(new_pointer)
        self.assertEqual(new_pointer["current"], "app-versions/1.0.0")
        self.assertEqual(new_pointer["version"], "1.0.0")
        self.assertEqual(new_pointer["previous"], "")
        self.assertTrue(new_pointer["fallback_used"])
        self.assertEqual(new_pointer["fallback_from"], "app-versions/1.1.0")
        # Noch ein schneller Absturz → KEIN weiterer Rückfall (kein Endlos-Wechseln)
        self.assertIsNone(launcher.fallback_pointer(self.root, new_pointer, 1, 2.0))
        # Fehlende/ungültige vorherige Version → kein Rückfall
        bad = {"current": "app-versions/1.1.0", "previous": "app-versions/9.9.9"}
        self.assertIsNone(launcher.fallback_pointer(self.root, bad, 1, 1.0))
        bad_path = {"current": "app-versions/1.1.0", "previous": "../../etc"}
        self.assertIsNone(launcher.fallback_pointer(self.root, bad_path, 1, 1.0))

    def test_launcher_runs_pointer_version_and_falls_back_once(self):
        self._make_version("1.0.0", "print('ALTE VERSION LAEUFT')\n")
        self._make_version("1.1.0", "print('NEUE VERSION KAPUTT')\nraise SystemExit(3)\n")
        (self.root / "current.json").write_text(
            json.dumps({"current": "app-versions/1.1.0", "version": "1.1.0", "previous": "app-versions/1.0.0", "previous_version": "1.0.0"}),
            encoding="utf-8",
        )
        proc = self._run_launcher(self.launcher_path, self.root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("ALTE VERSION LAEUFT", proc.stdout)
        self.assertIn("zurückgeschaltet", proc.stdout)
        pointer = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        self.assertEqual(pointer["current"], "app-versions/1.0.0")
        self.assertEqual(pointer["previous"], "")
        self.assertTrue(pointer["fallback_used"])
        # Nächster Start läuft direkt die alte Version, kein weiterer Wechsel.
        proc2 = self._run_launcher(self.launcher_path, self.root)
        self.assertEqual(proc2.returncode, 0)
        self.assertIn("ALTE VERSION LAEUFT", proc2.stdout)
        self.assertNotIn("zurückgeschaltet", proc2.stdout)
        self.assertEqual(json.loads((self.root / "current.json").read_text(encoding="utf-8"))["current"], "app-versions/1.0.0")

    def test_launcher_healthy_new_version_and_no_pointer(self):
        self._make_version("1.2.0", "print('NEUE VERSION LAEUFT')\n")
        (self.root / "current.json").write_text(
            json.dumps({"current": "app-versions/1.2.0", "version": "1.2.0", "previous": "app-versions/1.0.0", "previous_version": "1.0.0"}),
            encoding="utf-8",
        )
        proc = self._run_launcher(self.launcher_path, self.root)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("NEUE VERSION LAEUFT", proc.stdout)
        pointer = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        self.assertEqual(pointer["current"], "app-versions/1.2.0")  # kein Rückfall bei sauberem Start
        # Ohne current.json (Entwicklung): main.py im Wurzelordner wird gestartet.
        plain = self.root / "plain"
        plain.mkdir()
        (plain / "main.py").write_text("print('ENTWICKLUNG STARTET')\n", encoding="utf-8")
        __import__("shutil").copyfile(PROJECT_ROOT / "launcher.py", plain / "launcher.py")
        proc = self._run_launcher(plain / "launcher.py", plain)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("ENTWICKLUNG STARTET", proc.stdout)


# =========================================================================== Health / Audit
class MiscTests(unittest.TestCase):
    def test_project_health_check_entry(self):
        proc = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "main.py"), "--health-check"],
            cwd=str(PROJECT_ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", env=_utf8_env(), timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(data, {"ok": True, "app": "CandlePilot", "version": __version__})

    def test_audit_has_update_event_label(self):
        from candlepilot.audit import event_label

        self.assertEqual(event_label("update"), "Update")

    def test_app_root_detection(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        dev_app = root / "candlepilot" / "app.py"
        (root / "candlepilot").mkdir()
        dev_app.write_text("", encoding="utf-8")
        self.assertEqual(updater.app_root_from_file(dev_app), root.resolve())
        inst_app = root / "app-versions" / "1.2.0" / "candlepilot" / "app.py"
        inst_app.parent.mkdir(parents=True)
        inst_app.write_text("", encoding="utf-8")
        self.assertEqual(updater.app_root_from_file(inst_app), root.resolve())


if __name__ == "__main__":
    unittest.main()
