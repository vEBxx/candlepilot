"""Tests für die automatische LM-Studio-Einrichtung und Modellwahl.

Alle Tests laufen gegen lokale Fake-Server und eine Fake-lms-CLI (kein echtes LM Studio,
keine echten Modell- oder Börsenaufrufe).
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from candlepilot.config import AppConfig
from candlepilot.lmstudio import ConnectionResult, LmStudioError, LmVeto
from candlepilot.models import Signal
from candlepilot.model_auto import (
    CLI_MISSING_HINT,
    Discovery,
    LmsCli,
    LmsCliError,
    ModelInfo,
    ModelManager,
    build_cli_command,
    choose_model,
    discover_models,
    find_lms_cli,
    memory_budget_gb,
    parse_model_list,
    quick_status,
    recommended_model,
    test_veto_call as run_veto_test_call,
    veto_banner_needed,
)


# ---------------------------------------------------------------------------- Fake LM Studio
class FakeStudio:
    """Lokaler HTTP-Server, der LM Studio nachahmt (/api/v0/models, /v1/models, /v1/chat/completions)."""

    def __init__(self):
        self.api_v0 = {
            "data": [
                {"id": "qwen2.5-7b-instruct", "object": "model", "type": "llm", "publisher": "qwen",
                 "arch": "qwen2", "compatibility_type": "gguf", "quantization": "Q4_K_M",
                 "state": "not-loaded", "max_context_length": 32768},
            ]
        }
        self.v1 = {"object": "list", "data": [{"id": "qwen2.5-7b-instruct", "object": "model"}]}
        self.api_v0_status = 200
        self.api_v0_raw = None
        self.v1_status = 200
        self.v1_raw = None
        self.chat_script: list[dict] = []
        self.requests: list[str] = []
        self.chat_payloads: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _send(self, status, body):
                data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def do_GET(self):
                outer.requests.append(self.path)
                if self.path == "/api/v0/models":
                    if outer.api_v0_status != 200:
                        self._send(outer.api_v0_status, b'{"error": "kaputt"}')
                    elif outer.api_v0_raw is not None:
                        self._send(200, outer.api_v0_raw.encode("utf-8"))
                    else:
                        self._send(200, outer.api_v0)
                elif self.path in ("/v1/models", "/models"):
                    if outer.v1_status != 200:
                        self._send(outer.v1_status, b'{"error": "kaputt"}')
                    elif outer.v1_raw is not None:
                        self._send(200, outer.v1_raw.encode("utf-8"))
                    else:
                        self._send(200, outer.v1)
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8")
                outer.requests.append(self.path)
                try:
                    outer.chat_payloads.append(json.loads(raw))
                except ValueError:
                    outer.chat_payloads.append({})
                step = outer.chat_script.pop(0) if outer.chat_script else {"content": '{"allow": true, "confidence": 0.8, "reason": "ok"}'}
                if "raw" in step:
                    body = step["raw"].encode("utf-8")
                elif "body" in step:
                    body = json.dumps(step["body"]).encode("utf-8")
                else:
                    body = json.dumps({"choices": [{"message": {"role": "assistant", "content": step.get("content", "")}}]}).encode("utf-8")
                self._send(int(step.get("status", 200)), body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def model_dict(mid, type_="llm", state="not-loaded", quant="Q4_K_M", ctx=32768, size=None):
    item = {"id": mid, "object": "model", "type": type_, "quantization": quant, "state": state, "max_context_length": ctx}
    if size is not None:
        item["size_bytes"] = int(size * (1024 ** 3))
    return item


# ---------------------------------------------------------------------------- Fake lms-CLI
def make_fake_cli(directory: Path, script_body: str) -> Path:
    """Legt eine Fake-lms-CLI passend zum System an.

    Windows: ``lms.cmd`` (ruft Python mit dem Skript auf, wie eine echte .cmd-CLI).
    Linux/macOS: ausführbares Skript ``lms`` mit Shebang.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        script = directory / "lms_fake.py"
        script.write_text(script_body, encoding="utf-8")
        batch = directory / "lms.cmd"
        batch.write_text(
            f'@echo off\r\n"{sys.executable}" "%~dp0{script.name}" %*\r\n',
            encoding="utf-8",
        )
        return batch
    path = directory / "lms"
    path.write_text("#!/usr/bin/env python3\n" + script_body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


class FakeCli:
    """In-Memory-Ersatz für LmsCli in Manager-Tests (kein Prozess)."""

    def __init__(self, status_running=False, server_ok=True, load_ok=True, download_ok=True,
                 download_cancel=False, ls_models=None):
        self.status_running = status_running
        self.server_ok = server_ok
        self.load_ok = load_ok
        self.download_ok = download_ok
        self.download_cancel = download_cancel
        self.ls_models = list(ls_models or [])
        self.commands: list[list[str]] = []
        self.download_names: list[str] = []
        self.loaded: list[str] = []

    def is_server_running(self):
        return self.status_running

    def server_start(self):
        self.commands.append(["server", "start"])
        if self.server_ok:
            self.status_running = True
            return True, "Server gestartet"
        return False, "Port belegt"

    def list_models(self):
        return list(self.ls_models)

    def load(self, key, progress=None, cancel=None):
        self.commands.append(["load", key])
        if not self.load_ok:
            return False, "nicht genug Speicher"
        self.loaded.append(key)
        if progress:
            progress(50, "50 %")
            progress(100, "100 %")
        return True, "Modell geladen"

    def download(self, name, progress=None, cancel=None):
        self.commands.append(["get", name])
        self.download_names.append(name)
        for pct in (10, 40, 75):
            if self.download_cancel or (cancel is not None and cancel.is_set()):
                return False, "Abgebrochen.", True
            if progress:
                progress(pct, f"Download {pct} %")
        if not self.download_ok:
            return False, "Netzwerkfehler beim Download", False
        return True, "heruntergeladen", False


def info(mid, **kw):
    base = dict(id=mid, kind="llm", quantization="Q4_K_M", loaded=False, context=32768)
    base.update(kw)
    return ModelInfo(**base)


# ---------------------------------------------------------------------------- Auswahl
class ModelListTests(unittest.TestCase):
    def setUp(self):
        self.studio = FakeStudio()
        self.addCleanup(self.studio.close)

    def test_discover_uses_api_v0_with_details(self):
        self.studio.api_v0 = {"data": [
            model_dict("qwen2.5-14b-instruct", quant="Q4_K_M", state="loaded", ctx=32768, size=9.2),
            model_dict("text-embedding-nomic-embed-text-v1.5", type_="embeddings", state="loaded", quant="F16", ctx=2048),
        ]}
        disc = discover_models(self.studio.base_url)
        self.assertTrue(disc.reachable)
        self.assertEqual(disc.source, "api_v0")
        self.assertEqual(len(disc.models), 2)
        big, emb = disc.models
        self.assertTrue(big.loaded)
        self.assertEqual(big.quantization, "Q4_K_M")
        self.assertEqual(big.context, 32768)
        self.assertAlmostEqual(big.size_gb, 9.2, places=1)
        self.assertTrue(emb.embedding)
        self.assertTrue(any(p == "/api/v0/models" for p in self.studio.requests))

    def test_discover_falls_back_to_v1_models(self):
        self.studio.api_v0_status = 404
        disc = discover_models(self.studio.base_url)
        self.assertTrue(disc.reachable)
        self.assertEqual(disc.source, "v1")
        self.assertEqual([m.id for m in disc.models], ["qwen2.5-7b-instruct"])
        self.assertTrue(disc.models[0].loaded)  # v1 kennt nur geladene Modelle

    def test_discover_without_model_and_broken_answers(self):
        self.studio.api_v0 = {"data": []}
        disc = discover_models(self.studio.base_url)
        self.assertTrue(disc.reachable)
        self.assertEqual(disc.models, [])
        self.assertIn("kein Modell geladen", disc.message)
        # Kaputte Antworten in beiden Schnittstellen → nicht erreichbar, kein Absturz
        self.studio.api_v0_raw = "kein json"
        self.studio.v1_raw = "auch kein json"
        disc = discover_models(self.studio.base_url, timeout=1.0)
        self.assertFalse(disc.reachable)
        self.assertIn("nicht erreichbar", disc.message)

    def test_discover_unreachable_port(self):
        import socket

        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        disc = discover_models(f"http://127.0.0.1:{port}/v1", timeout=1.0)
        self.assertFalse(disc.reachable)
        self.assertIn("nicht erreichbar", disc.message)

    def test_parse_tolerates_missing_fields(self):
        data = {"data": [{"id": "mystery-model"}, {"bad": 1}, "text", {"id": "qwen3-8b", "type": "llm", "max_context_length": 4096}]}
        models = parse_model_list(data, "api_v0")
        self.assertEqual([m.id for m in models], ["mystery-model", "qwen3-8b"])
        self.assertFalse(models[0].loaded)
        self.assertFalse(models[0].embedding)
        self.assertTrue(models[1].reasoning)
        self.assertEqual(models[1].context, 4096)


class ChooseModelTests(unittest.TestCase):
    def test_embedding_and_small_context_are_excluded(self):
        models = [
            info("text-embedding-nomic", embedding=True, loaded=True),
            info("old-tiny-instruct", context=2048),
            info("qwen2.5-7b-instruct", size_gb=4.7),
        ]
        choice = choose_model(models, ram_gb=16, vram_gb=8)
        self.assertEqual(choice.model.id, "qwen2.5-7b-instruct")
        skipped = " | ".join(f"{mid}: {why}" for mid, why in choice.skipped)
        self.assertIn("text-embedding-nomic", skipped)
        self.assertIn("Embedding", skipped)
        self.assertIn("old-tiny-instruct", skipped)
        self.assertIn("Kontext zu klein", skipped)

    def test_only_embedding_gives_no_choice(self):
        models = [info("text-embedding-3-small", embedding=True, loaded=True)]
        choice = choose_model(models, 32, 16)
        self.assertIsNone(choice.model)
        self.assertIn("Kein geeignetes Modell", choice.reason)

    def test_loaded_model_is_preferred(self):
        models = [
            info("qwen2.5-14b-instruct", size_gb=9.2),
            info("qwen2.5-7b-instruct", size_gb=4.7, loaded=True),
        ]
        choice = choose_model(models, ram_gb=32, vram_gb=16)
        self.assertEqual(choice.model.id, "qwen2.5-7b-instruct")
        self.assertIn("Bereits geladen", choice.reason)

    def test_size_fits_memory(self):
        models = [
            info("qwen2.5-14b-instruct", size_gb=9.2),
            info("qwen2.5-7b-instruct", size_gb=4.7),
            info("qwen2.5-3b-instruct", size_gb=2.1),
        ]
        big = choose_model(models, ram_gb=32, vram_gb=16)
        self.assertEqual(big.model.id, "qwen2.5-14b-instruct")
        small = choose_model(models, ram_gb=16, vram_gb=8)
        self.assertEqual(small.model.id, "qwen2.5-7b-instruct")
        tiny = choose_model(models, ram_gb=8, vram_gb=0)
        self.assertEqual(tiny.model.id, "qwen2.5-3b-instruct")

    def test_instruct_non_reasoning_beats_reasoning(self):
        models = [info("deepseek-r1-distill-qwen-14b", size_gb=9.0, reasoning=True),
                  info("qwen2.5-7b-instruct", size_gb=4.7)]
        choice = choose_model(models, 32, 16)
        self.assertEqual(choice.model.id, "qwen2.5-7b-instruct")
        only_reasoning = choose_model([info("qwen3-8b", size_gb=5.0, reasoning=True)], 16, 8)
        self.assertEqual(only_reasoning.model.id, "qwen3-8b")
        self.assertIn("Reasoning-Modell", only_reasoning.reason)

    def test_memory_budget_and_recommendation_tiers(self):
        self.assertAlmostEqual(memory_budget_gb(32, 16), 14.4)
        self.assertAlmostEqual(memory_budget_gb(16, 0), 8.0)
        self.assertEqual(recommended_model(32, 16).display, "Qwen2.5-14B-Instruct-GGUF")
        self.assertEqual(recommended_model(16, 8).display, "Qwen2.5-7B-Instruct-GGUF")
        self.assertEqual(recommended_model(8, 0).display, "Qwen2.5-3B-Instruct-GGUF")


# ---------------------------------------------------------------------------- lms-CLI
class LmsCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_find_cli_in_paths(self):
        exe = make_fake_cli(self.dir, "print('ok')\n")
        self.assertEqual(find_lms_cli([self.dir / "gibt-es-nicht", exe]), exe)
        os.environ["CANDLEPILOT_LMS_CLI"] = str(exe)
        try:
            self.assertEqual(find_lms_cli(), exe)
        finally:
            del os.environ["CANDLEPILOT_LMS_CLI"]

    def test_fake_cli_status_ls_load_and_server(self):
        log = self.dir / "log.txt"
        exe = make_fake_cli(self.dir, f"""
import json, sys
args = sys.argv[1:]
with open({str(log)!r}, "a", encoding="utf-8") as fh:
    fh.write(" ".join(args) + "\\n")
if args[:1] == ["status"]:
    print("Server: Running on port 1234")
elif args[:1] == ["ls"]:
    print(json.dumps([{{"modelKey": "qwen2.5-7b-instruct", "sizeBytes": 4700000000}}]))
elif args[:1] == ["load"]:
    print("Loading model...")
    print("100 %")
    print("Model loaded:", args[1])
elif args[:1] == ["server"]:
    print("Server started")
else:
    sys.exit(2)
""")
        cli = LmsCli(exe)
        self.assertTrue(cli.is_server_running())
        self.assertEqual(cli.list_models()[0]["modelKey"], "qwen2.5-7b-instruct")
        seen = []
        ok, msg = cli.load("qwen2.5-7b-instruct", progress=lambda p, t: seen.append(p))
        self.assertTrue(ok)
        self.assertIn("Model loaded", msg)
        self.assertEqual(seen, [100])
        ok, msg = cli.server_start()
        self.assertTrue(ok)
        lines = log.read_text(encoding="utf-8").splitlines()
        self.assertIn("status", lines)
        self.assertIn("ls --json", lines)
        self.assertIn("load qwen2.5-7b-instruct --yes", lines)
        self.assertIn("server start", lines)

    def test_status_not_running(self):
        exe = make_fake_cli(self.dir, "print('Server: Stopped')\n")
        self.assertFalse(LmsCli(exe).is_server_running())
        exe2 = make_fake_cli(self.dir, "import sys; sys.exit(1)\n")
        cli = LmsCli(exe2)
        self.assertFalse(cli.is_server_running())
        with self.assertRaises(LmsCliError):
            cli.status()

    def test_download_progress_abort_and_error(self):
        exe = make_fake_cli(self.dir, """
import sys, time
if any("fail" in a for a in sys.argv[1:]):
    print("Download fehlgeschlagen: 404")
    sys.exit(1)
for pct in (10, 35, 60, 100):
    print(f"{pct} %")
    time.sleep(0.02)
print("Download complete")
""")
        cli = LmsCli(exe, timeout=10)
        seen = []
        ok, msg, cancelled = cli.download("Qwen2.5-7B-Instruct-GGUF", progress=lambda p, t: seen.append(p))
        self.assertTrue(ok)
        self.assertFalse(cancelled)
        self.assertEqual(seen, [10, 35, 60, 100])
        ok, msg, cancelled = cli.download("fail-model")
        self.assertFalse(ok)
        self.assertFalse(cancelled)
        self.assertIn("404", msg)
        # Abbruch während des Downloads
        cancel = threading.Event()
        exe_slow = make_fake_cli(self.dir, """
import sys, time
for pct in range(1, 100):
    print(f"{pct} %", flush=True)
    time.sleep(0.03)
""")
        slow = LmsCli(exe_slow, timeout=10)
        holder = {}

        def run():
            holder["result"] = slow.download("gross", progress=lambda p, t: cancel.set() if p >= 2 else None, cancel=cancel)

        t = threading.Thread(target=run)
        t.start()
        t.join(5)
        self.assertFalse(t.is_alive())
        ok, msg, cancelled = holder["result"]
        self.assertFalse(ok)
        self.assertTrue(cancelled)

    def test_cli_command_windows_and_direct(self):
        # Windows: .cmd/.bat werden über cmd /c aufgerufen, Pfad mit Leerzeichen bleibt heil.
        batch = build_cli_command(
            r"C:\Program Files\LM Studio\lms.cmd", ["get", "Qwen2.5-7B-Instruct-GGUF", "--yes"],
            platform_name="nt", comspec=r"C:\Windows\System32\cmd.exe",
        )
        self.assertIsInstance(batch, str)
        self.assertIn("/d /s /c", batch)
        self.assertIn('""C:\\Program Files\\LM Studio\\lms.cmd" get Qwen2.5-7B-Instruct-GGUF --yes"', batch)
        # .exe und Skripte unter Linux werden direkt als Liste gestartet.
        exe = build_cli_command(r"C:\Program Files\LM Studio\lms.exe", ["status"], platform_name="nt")
        self.assertEqual(exe, [r"C:\Program Files\LM Studio\lms.exe", "status"])
        posix = build_cli_command("/usr/local/bin/lms", ["ls", "--json"], platform_name="posix")
        self.assertEqual(posix, ["/usr/local/bin/lms", "ls", "--json"])
        if os.name != "nt":
            # .exe-nahes Verhalten: direkt ausführbares Skript mit .exe-Endung
            exe_dir = self.dir / "exe"
            exe_dir.mkdir()
            fake = exe_dir / "lms.exe"
            fake.write_text("#!/usr/bin/env python3\nprint('Server: Running on port 1234')\n", encoding="utf-8")
            fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
            self.assertTrue(LmsCli(fake).is_server_running())

    def test_missing_executable_is_clear(self):
        cli = LmsCli(self.dir / "fehlt" / "lms")
        ok, msg = cli.server_start()
        self.assertFalse(ok)
        self.assertIn("nicht gefunden", msg.lower())


# ---------------------------------------------------------------------------- Einrichtung
class FakeClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.messages = []
        self.model = "test"

    def chat(self, messages, **kwargs):
        self.messages.append(messages)
        reply = self.replies.pop(0) if self.replies else '{"allow": true, "confidence": 0.8, "reason": "ok"}'
        if isinstance(reply, Exception):
            raise reply
        return reply


class TestCallTests(unittest.TestCase):
    def test_valid_first_attempt(self):
        client = FakeClient(['{"allow": true, "confidence": 0.9, "reason": "Trend steigt."}'])
        ok, msg, attempts = run_veto_test_call(AppConfig(), "modell-a", client=client)
        self.assertTrue(ok)
        self.assertEqual(attempts, 1)
        self.assertIn("freigegeben", msg)
        system = client.messages[0][0]["content"]
        user = client.messages[0][1]["content"]
        self.assertIn("FESTES GRUNDWISSEN", system)
        self.assertIn("Soll dieser Kauf ausgeführt werden?", user)

    def test_invalid_then_second_attempt_with_stricter_prompt(self):
        client = FakeClient(["Das ist kein JSON", '{"allow": false, "confidence": 0.4, "reason": "zu unsicher"}'])
        ok, msg, attempts = run_veto_test_call(AppConfig(), "modell-a", client=client)
        self.assertTrue(ok)
        self.assertEqual(attempts, 2)
        self.assertIn("abgelehnt", msg)
        self.assertNotIn("WICHTIG: Gib ausschließlich", client.messages[0][1]["content"])
        self.assertIn("WICHTIG: Gib ausschließlich ein einzelnes gültiges JSON-Objekt", client.messages[1][1]["content"])

    def test_broken_twice_and_connection_error(self):
        client = FakeClient(["kaputt", '{"foo": 1}'])
        ok, msg, attempts = run_veto_test_call(AppConfig(), "modell-a", client=client)
        self.assertFalse(ok)
        self.assertEqual(attempts, 2)
        self.assertIn("ungültige KI-Antwort", msg)
        # Modell nicht erreichbar / kaputte Antwort vom Server → zählt als ungültig
        client2 = FakeClient([LmStudioError("Server weg", kind="connection"), "auch kaputt"])
        ok, msg, attempts = run_veto_test_call(AppConfig(), "modell-a", client=client2)
        self.assertFalse(ok)
        self.assertIn("ungültige KI-Antwort", msg)


class ManagerTests(unittest.TestCase):
    def make_manager(self, answers, cli=None, hardware=(16.0, 16.0)):
        """answers: Liste von (Discovery, tester_ok, detail) für aufeinanderfolgende discover-Aufrufe."""
        self.answers = list(answers)
        self.calls = []

        def discover(base_url, timeout=2.5, get_json=None):
            if len(self.answers) > 1:
                return self.answers.pop(0)[0]
            return self.answers[0][0]

        tester_state = {"n": 0}

        def tester(model_id):
            self.calls.append(("test", model_id))
            # tester-Ergebnis kommt aus den Antworten: (Discovery, {model: (ok, detail)})
            table = self.answers[0][1] if self.answers else {}
            if isinstance(table, dict):
                return table.get(model_id, (True, "gültige JSON-Antwort"))
            return bool(table), "gültige JSON-Antwort"

        self.tester_calls = []
        self.discover = discover
        self.tester = tester
        return ModelManager(
            AppConfig(lm_base_url="http://127.0.0.1:1234/v1"), cli=cli, tester=tester,
            hardware=lambda: hardware, sleep=lambda _s: None, discover=discover,
        )

    def test_loaded_good_model_ready(self):
        disc = Discovery(True, "api_v0", [info("qwen2.5-7b-instruct", loaded=True, size_gb=4.7)], "")
        mgr = self.make_manager([(disc, {"qwen2.5-7b-instruct": (True, "gültige JSON-Antwort (freigegeben: ok)")})])
        progress = []
        out = mgr.auto_setup(progress=lambda p, t: progress.append((p, t)))
        self.assertEqual(out.status, "ready")
        self.assertEqual(out.model, "qwen2.5-7b-instruct")
        self.assertIn("Bereits geladen", out.reason)
        self.assertTrue(progress)
        self.assertEqual(progress[-1][0], 100)

    def test_no_loaded_model_without_cli_gives_clear_hint(self):
        disc = Discovery(True, "api_v0", [info("qwen2.5-14b-instruct", size_gb=9.2)], "")
        mgr = self.make_manager([(disc, {})], cli=None, hardware=(32.0, 16.0))
        out = mgr.auto_setup()
        self.assertEqual(out.status, "no_model")
        self.assertIn("nicht geladen", out.message)
        self.assertIn("lms-Befehlszeile wurde nicht gefunden", out.message)
        self.assertIn("Qwen2.5-14B-Instruct-GGUF", out.message)
        self.assertIn(CLI_MISSING_HINT.split("{")[0][:30], out.message)

    def test_unloaded_model_loaded_via_cli(self):
        unloaded = Discovery(True, "api_v0", [info("qwen2.5-7b-instruct", size_gb=4.7)], "")
        loaded = Discovery(True, "api_v0", [info("qwen2.5-7b-instruct", loaded=True, size_gb=4.7)], "")
        cli = FakeCli()
        mgr = self.make_manager([(unloaded, {}), (loaded, {"qwen2.5-7b-instruct": (True, "ok")})], cli=cli)
        out = mgr.auto_setup()
        self.assertEqual(out.status, "ready")
        self.assertEqual(out.model, "qwen2.5-7b-instruct")
        self.assertIn(["load", "qwen2.5-7b-instruct"], cli.commands)
        self.assertIn("Bereits geladen", out.reason)

    def test_no_suitable_model_downloads_recommended_and_loads(self):
        only_emb = Discovery(True, "api_v0", [info("text-embedding-nomic", embedding=True, loaded=True, size_gb=0.3)], "")
        after_dl = Discovery(True, "api_v0", [info("Qwen2.5-14B-Instruct-GGUF", size_gb=9.2)], "")
        loaded = Discovery(True, "api_v0", [info("Qwen2.5-14B-Instruct-GGUF", loaded=True, size_gb=9.2)], "")
        cli = FakeCli(ls_models=[{"modelKey": "Qwen2.5-14B-Instruct-GGUF"}])
        mgr = self.make_manager(
            [(only_emb, {}), (after_dl, {}), (loaded, {"Qwen2.5-14B-Instruct-GGUF": (True, "ok")})],
            cli=cli, hardware=(32.0, 16.0),
        )
        progress = []
        out = mgr.auto_setup(progress=lambda p, t: progress.append((p, t)))
        self.assertEqual(out.status, "ready")
        self.assertEqual(out.model, "Qwen2.5-14B-Instruct-GGUF")
        self.assertEqual(cli.download_names, ["Qwen2.5-14B-Instruct-GGUF"])
        self.assertIn(["get", "Qwen2.5-14B-Instruct-GGUF"], cli.commands)
        self.assertIn(["load", "Qwen2.5-14B-Instruct-GGUF"], cli.commands)
        pcts = [p for p, _ in progress]
        self.assertTrue(any(10 < p < 68 for p in pcts))
        self.assertEqual(pcts[-1], 100)

    def test_download_cancel_and_failure(self):
        only_emb = Discovery(True, "api_v0", [info("text-embedding-nomic", embedding=True)], "")
        cli = FakeCli(download_cancel=True)
        mgr = self.make_manager([(only_emb, {})], cli=cli, hardware=(32.0, 16.0))
        out = mgr.auto_setup()
        self.assertEqual(out.status, "cancelled")
        self.assertIn("abgebrochen", out.message.lower())
        cli2 = FakeCli(download_ok=False)
        mgr2 = self.make_manager([(only_emb, {})], cli=cli2, hardware=(32.0, 16.0))
        out2 = mgr2.auto_setup()
        self.assertEqual(out2.status, "error")
        self.assertIn("fehlgeschlagen", out2.message)
        self.assertIn("Netzwerkfehler", out2.message)

    def test_no_suitable_model_without_cli_explains_download(self):
        only_emb = Discovery(True, "api_v0", [info("text-embedding-nomic", embedding=True)], "")
        mgr = self.make_manager([(only_emb, {})], cli=None, hardware=(16.0, 8.0))
        out = mgr.auto_setup()
        self.assertEqual(out.status, "no_model")
        self.assertIn("Qwen2.5-7B-Instruct-GGUF", out.message)
        self.assertIn("My Models", out.message)

    def test_unreachable_without_cli(self):
        down = Discovery(False, "", [], "LM Studio ist nicht erreichbar.")
        mgr = self.make_manager([(down, {})], cli=None)
        out = mgr.auto_setup()
        self.assertEqual(out.status, "unreachable")
        self.assertIn("nicht erreichbar", out.message)

    def test_unreachable_cli_starts_server_then_ready(self):
        down = Discovery(False, "", [], "LM Studio ist nicht erreichbar.")
        up = Discovery(True, "api_v0", [info("qwen2.5-7b-instruct", loaded=True)], "")
        cli = FakeCli()
        mgr = self.make_manager([(down, {}), (up, {"qwen2.5-7b-instruct": (True, "ok")})], cli=cli)
        out = mgr.auto_setup()
        self.assertEqual(out.status, "ready")
        self.assertIn(["server", "start"], cli.commands)
        self.assertTrue(any("Server" in s for s in out.steps))

    def test_unreachable_and_server_start_fails(self):
        down = Discovery(False, "", [], "LM Studio ist nicht erreichbar.")
        cli = FakeCli(server_ok=False)
        mgr = self.make_manager([(down, {})], cli=cli)
        out = mgr.auto_setup()
        self.assertEqual(out.status, "unreachable")
        self.assertIn("nicht erreichbar", out.message)

    def test_load_failure_is_reported(self):
        unloaded = Discovery(True, "api_v0", [info("qwen2.5-7b-instruct")], "")
        cli = FakeCli(load_ok=False)
        mgr = self.make_manager([(unloaded, {})], cli=cli)
        out = mgr.auto_setup()
        self.assertEqual(out.status, "error")
        self.assertIn("konnte nicht geladen werden", out.message)
        self.assertIn("nicht genug Speicher", out.message)

    def test_testcall_fails_then_next_model_wins(self):
        models = [info("modell-a", loaded=True, size_gb=9.0), info("modell-b", loaded=True, size_gb=4.0)]
        disc = Discovery(True, "api_v0", models, "")
        table = {"modell-a": (False, "ungültige KI-Antwort (kein gültiges JSON-Objekt)"), "modell-b": (True, "gültige JSON-Antwort")}
        mgr = self.make_manager([(disc, table)])
        out = mgr.auto_setup()
        self.assertEqual(out.status, "ready")
        self.assertEqual(out.model, "modell-b")
        self.assertIn("Ausweichmodell", out.reason)

    def test_all_testcalls_fail(self):
        models = [info("modell-a", loaded=True), info("modell-b", loaded=True)]
        disc = Discovery(True, "api_v0", models, "")
        table = {"modell-a": (False, "ungültig"), "modell-b": (False, "immer noch ungültig")}
        mgr = self.make_manager([(disc, table)])
        out = mgr.auto_setup()
        self.assertEqual(out.status, "test_failed")
        self.assertIn("modell-a", out.message)
        self.assertIn("modell-b", out.message)
        self.assertIn("Qwen2.5-14B-Instruct-GGUF", out.message)


# ---------------------------------------------------------------------------- Status/Banner
class StatusAndBannerTests(unittest.TestCase):
    def test_quick_status_reachable_loaded_and_unloaded(self):
        good = Discovery(True, "api_v0", [info("qwen2.5-7b-instruct", loaded=True)], "")
        status = quick_status(AppConfig(), discover=lambda *a, **k: good, hardware=lambda: (16, 8))
        self.assertTrue(status["reachable"])
        self.assertEqual(status["chosen"].id, "qwen2.5-7b-instruct")
        self.assertTrue(veto_banner_needed(AppConfig(ai_veto=True), status)[0] is False)

        loaded_emb = Discovery(True, "api_v0", [info("text-embedding-nomic", embedding=True, loaded=True)], "")
        status2 = quick_status(AppConfig(), discover=lambda *a, **k: loaded_emb, hardware=lambda: (16, 8))
        self.assertIn("nicht geeignet", status2["message"])
        needed, text = veto_banner_needed(AppConfig(ai_veto=True), status2)
        self.assertTrue(needed)
        self.assertIn("kein Handel, bis ein Modell geladen ist", text)

    def test_banner_states(self):
        down = {"reachable": False, "loaded": [], "suitable": [], "chosen": None, "message": ""}
        needed, text = veto_banner_needed(AppConfig(ai_veto=True), down)
        self.assertTrue(needed)
        self.assertTrue(text.startswith("KI nicht erreichbar: kein Handel, bis ein Modell geladen ist"))
        # Kein Veto und keine KI-Strategie → kein Banner
        self.assertFalse(veto_banner_needed(AppConfig(ai_veto=False, strategy_mode="trend_dca"), down)[0])
        # KI-Strategie aktiv → Banner auch ohne Veto
        self.assertTrue(veto_banner_needed(AppConfig(ai_veto=False, strategy_mode="lmstudio"), down)[0])
        loaded = {"reachable": True, "loaded": [info("qwen2.5-7b-instruct", loaded=True)], "suitable": [], "chosen": None, "message": ""}
        self.assertFalse(veto_banner_needed(AppConfig(ai_veto=True), loaded)[0])

    def test_quick_status_unreachable(self):
        down = Discovery(False, "", [], "LM Studio ist nicht erreichbar.")
        status = quick_status(AppConfig(), discover=lambda *a, **k: down)
        self.assertFalse(status["reachable"])
        self.assertIn("nicht erreichbar", status["message"])


class ModelSwitchRuleTests(unittest.TestCase):
    def test_model_switch_still_vetoes(self):
        class SwitchingClient:
            def __init__(self):
                self.model = "modell-a"

            def check(self):
                return ConnectionResult(True, f"Verbunden · Antwortendes Modell: {self.model}", model=self.model, models=(self.model,))

            def chat(self, messages, **kwargs):
                return '{"allow": true, "confidence": 0.9, "reason": "ok"}'

        cfg = AppConfig(ai_veto=True)
        client = SwitchingClient()
        veto = LmVeto(cfg, client=client)
        signal = Signal(action="buy", time=1_780_000_000_000, price=100.0, reason="Test")
        allowed, _ = veto.review(signal)
        self.assertTrue(allowed)
        client.model = "modell-b"
        allowed, reason = veto.review(signal)
        self.assertFalse(allowed)
        self.assertIn("Modellwechsel", reason)

    def test_config_auto_model_default_and_persistence(self):
        cfg = AppConfig()
        self.assertTrue(cfg.lm_auto_model)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            cfg.lm_auto_model = False
            cfg.save(path)
            self.assertFalse(AppConfig.load(path).lm_auto_model)
            path.write_text(json.dumps({"lm_auto_model": "kaputt", "lm_model": "  qwen  "}), encoding="utf-8")
            loaded = AppConfig.load(path)
            self.assertTrue(loaded.lm_auto_model)
            self.assertEqual(loaded.lm_model, "qwen")


if __name__ == "__main__":
    unittest.main()
