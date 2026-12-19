"""Automatische LM-Studio-Einrichtung und Modellwahl.

- Modelle erkennen über ``GET /api/v0/models`` (Typ, Quantisierung, geladen, Kontext) mit
  Rückfall auf ``GET /v1/models``.
- Geeignetes Instruct-Modell passend zu RAM/VRAM wählen (Embedding-Modelle ausgeschlossen,
  mindestens ca. 8k Kontext). Bereits geladene gute Modelle werden bevorzugt.
- Fehlt ein Modell, über die ``lms``-CLI herunterladen (``lms get``), laden (``lms load``) und
  den Server starten (``lms server start``), wenn die CLI vorhanden ist. Sonst klare Anleitung.
- Zum Schluss ein echter Veto-Testaufruf; bei ungültiger Antwort ein zweiter Versuch mit
  klarerer Aufforderung, danach das nächste geeignete Modell.

Keine echten Modell- oder Börsenaufrufe in Tests: Server und CLI werden im Test ersetzt.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace
from pathlib import Path

from .lmstudio import ConnectionResult, LmStudioClient, LmStudioError, LmVeto
from .models import Candle, Signal

MIN_CONTEXT = 8192
LM_NOT_RUNNING_HINT = (
    "Starte LM Studio auf diesem PC (Reiter „Developer“ → „Start Server“) und drücke erneut auf "
    "„Automatisch einrichten“."
)
CLI_MISSING_HINT = (
    "Die lms-Befehlszeile wurde nicht gefunden. Öffne LM Studio, gehe auf „My Models“ und lade ein "
    "Instruct-Modell (z. B. {model}); aktiviere danach im Reiter „Developer“ den lokalen Server."
)


# ---------------------------------------------------------------------------- Hardware
def detect_hardware() -> tuple[float, float]:
    """Liefert (RAM in GB, GPU-Speicher in GB). Unbekannt = 0.0. Überschreibbar per Umgebung."""
    env_ram = os.environ.get("CANDLEPILOT_RAM_GB")
    env_vram = os.environ.get("CANDLEPILOT_VRAM_GB")
    if env_ram is not None and env_vram is not None:
        try:
            return max(0.0, float(env_ram)), max(0.0, float(env_vram))
        except ValueError:
            pass
    ram = 0.0
    vram = 0.0
    try:
        if sys.platform == "win32":
            import ctypes

            class _MemStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = _MemStatus()
            status.dwLength = ctypes.sizeof(_MemStatus)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
            ram = float(status.ullTotalPhys) / (1024 ** 3)
        else:
            with open("/proc/meminfo", "r", encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("MemTotal:"):
                        ram = float(line.split()[1]) / (1024 * 1024)
                        break
    except Exception:
        ram = 0.0
    try:
        nvidia = shutil.which("nvidia-smi")
        if nvidia:
            out = subprocess.run(
                [nvidia, "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=4,
            )
            if out.returncode == 0 and out.stdout.strip():
                first = out.stdout.strip().splitlines()[0].split(",")[0].strip()
                vram = float(first) / 1024.0
    except Exception:
        vram = 0.0
    return round(ram, 1), round(vram, 1)


def memory_budget_gb(ram_gb: float, vram_gb: float) -> float:
    """Wie viel Modellgröße passt? GPU-Speicher zuerst, sonst ein Teil des RAM."""
    if vram_gb and vram_gb >= 4.0:
        return vram_gb * 0.9
    if ram_gb and ram_gb >= 4.0:
        return ram_gb * 0.5
    return 6.0


# ---------------------------------------------------------------------------- Modelle
@dataclass
class ModelInfo:
    id: str
    kind: str = ""
    quantization: str = ""
    loaded: bool = False
    context: int = 0
    size_gb: float | None = None
    embedding: bool = False
    reasoning: bool = False

    def label(self) -> str:
        parts = [self.id]
        meta = []
        if self.quantization:
            meta.append(str(self.quantization))
        if self.size_gb:
            meta.append(f"{self.size_gb:.1f} GB")
        if self.context:
            meta.append(f"Kontext {self.context}")
        if meta:
            parts.append("(" + ", ".join(meta) + ")")
        if self.loaded:
            parts.append("· geladen")
        return " ".join(parts)


def _is_embedding_id(model_id: str) -> bool:
    low = model_id.lower()
    return any(tok in low for tok in ("embed", "bge-", "e5-", "nomic", "gte-", "text-similarity", "reranker"))


def _is_reasoning_id(model_id: str) -> bool:
    low = model_id.lower()
    return any(tok in low for tok in ("deepseek-r1", "qwq", "magistral", "reasoning", "thinking", "qwen3", "-r1"))


def _is_instruct_id(model_id: str) -> bool:
    low = model_id.lower()
    if any(tok in low for tok in ("instruct", "-it", "chat", "qwen", "llama", "mistral", "gemma", "phi-", "deepseek")):
        return True
    return False


def _params_from_id(model_id: str) -> float | None:
    m = re.search(r"(\d+(?:\.\d+)?)\s*b(?:\b|[-_])", model_id.lower())
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def parse_model_list(data, source: str = "api_v0") -> list[ModelInfo]:
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    models: list[ModelInfo] = []
    for item in items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        model_id = str(item["id"])
        kind = str(item.get("type") or "").lower()
        quantization = str(item.get("quantization") or "")
        state = str(item.get("state") or "").lower()
        loaded = state == "loaded" if state else (source == "v1")
        context = 0
        for key in ("loaded_context_length", "max_context_length", "context_length"):
            try:
                val = int(item.get(key) or 0)
            except (TypeError, ValueError):
                val = 0
            if val > context:
                context = val
        size_gb = None
        try:
            if item.get("size_bytes"):
                size_gb = float(item["size_bytes"]) / (1024 ** 3)
        except (TypeError, ValueError):
            size_gb = None
        if size_gb is None:
            params = _params_from_id(model_id)
            if params:
                size_gb = round(params * 0.65, 1)
        embedding = kind in ("embeddings", "embedding") or _is_embedding_id(model_id)
        models.append(
            ModelInfo(
                id=model_id, kind=kind, quantization=quantization, loaded=loaded, context=context,
                size_gb=size_gb, embedding=embedding, reasoning=_is_reasoning_id(model_id),
            )
        )
    return models


def _root_url(base_url: str) -> str:
    root = (base_url or "http://127.0.0.1:1234/v1").strip().rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]
    return root


def _get_json(url: str, timeout: float):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


@dataclass
class Discovery:
    reachable: bool = False
    source: str = ""
    models: list[ModelInfo] = field(default_factory=list)
    message: str = ""


def discover_models(base_url: str = "http://127.0.0.1:1234/v1", timeout: float = 2.5, get_json=None) -> Discovery:
    """Fragt LM Studio ab: zuerst /api/v0/models, dann /v1/models."""
    get = get_json or _get_json
    root = _root_url(base_url)
    errors: list[str] = []
    for source, path in (("api_v0", "/api/v0/models"), ("v1", "/v1/models")):
        if source == "v1" and root != _root_url(base_url).rstrip("/"):
            pass
        try:
            data = get(root + path, timeout)
        except Exception as exc:  # Verbindung, HTTP-Fehler, kaputtes JSON
            errors.append(f"{path}: {exc}")
            continue
        models = parse_model_list(data, source)
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            errors.append(f"{path}: unerwartete Antwort")
            continue
        msg = "" if models else "LM Studio antwortet, aber es ist kein Modell geladen."
        return Discovery(True, source, models, msg)
    return Discovery(
        False, "", [],
        f"LM Studio ist nicht erreichbar ({base_url}). {LM_NOT_RUNNING_HINT}",
    )


@dataclass
class ModelChoice:
    model: ModelInfo | None = None
    reason: str = ""
    skipped: list[tuple[str, str]] = field(default_factory=list)
    alternatives: list[ModelInfo] = field(default_factory=list)


def choose_model(models: list[ModelInfo], ram_gb: float = 0.0, vram_gb: float = 0.0) -> ModelChoice:
    """Wählt das beste geeignete Modell: geladen bevorzugt, sonst passend zur Größe."""
    skipped: list[tuple[str, str]] = []
    suitable: list[ModelInfo] = []
    for m in models:
        if m.embedding:
            skipped.append((m.id, "Embedding-Modell – nicht für JSON-Antworten geeignet"))
            continue
        if m.context and m.context < MIN_CONTEXT:
            skipped.append((m.id, f"Kontext zu klein ({m.context} < {MIN_CONTEXT})"))
            continue
        suitable.append(m)
    if not suitable:
        return ModelChoice(None, "Kein geeignetes Modell gefunden (Embedding-Modelle und zu kleine Kontexte zählen nicht).", skipped)

    loaded = [m for m in suitable if m.loaded]
    if loaded:
        loaded.sort(key=lambda m: (not m.reasoning, _is_instruct_id(m.id), m.size_gb or 0.0), reverse=True)
        best = loaded[0]
        reason = f"Bereits geladen: {best.id}"
        if best.size_gb:
            reason += f" ({best.size_gb:.1f} GB"
            reason += f", {best.quantization}" if best.quantization else ""
            reason += ")"
        if best.reasoning:
            reason += " · Reasoning-Modell: Antworten können Denktext enthalten, daher nur mit Vorsicht"
        return ModelChoice(best, reason, skipped, suitable)

    budget = memory_budget_gb(ram_gb, vram_gb)

    def score(m: ModelInfo):
        size = m.size_gb if m.size_gb is not None else 4.0
        fits = size + 1.5 <= budget
        return (
            1 if fits else 0,
            1 if (_is_instruct_id(m.id) and not m.reasoning) else 0,
            0 if m.reasoning else 1,
            size if fits else -size,
        )

    suitable.sort(key=score, reverse=True)
    best = suitable[0]
    fits = (best.size_gb if best.size_gb is not None else 4.0) + 1.5 <= budget
    reason = f"Bestes passendes Modell: {best.id}"
    if best.size_gb:
        reason += f" ({best.size_gb:.1f} GB"
        reason += f", {best.quantization}" if best.quantization else ""
        reason += ")"
    reason += f" · Speicher: {budget:.1f} GB verfügbar"
    if not fits:
        reason += " · passt knapp, wird langsamer laufen"
    if best.reasoning:
        reason += " · Reasoning-Modell: nur mit Vorsicht (Antwort soll reines JSON sein)"
    return ModelChoice(best, reason, skipped, suitable)


# ---------------------------------------------------------------------------- Empfehlung / CLI
@dataclass(frozen=True)
class RecommendedModel:
    display: str
    search: str
    size_gb: float


def recommended_model(ram_gb: float = 0.0, vram_gb: float = 0.0) -> RecommendedModel:
    """Empfohlenes GGUF-Instruct-Modell passend zum Speicher (Qwen2.5, Q4_K_M)."""
    budget = memory_budget_gb(ram_gb, vram_gb)
    if budget >= 10.0 or vram_gb >= 14.0 or ram_gb >= 32.0:
        return RecommendedModel("Qwen2.5-14B-Instruct-GGUF", "Qwen2.5-14B-Instruct-GGUF", 9.2)
    if budget >= 5.0 or vram_gb >= 7.0 or ram_gb >= 16.0:
        return RecommendedModel("Qwen2.5-7B-Instruct-GGUF", "Qwen2.5-7B-Instruct-GGUF", 4.7)
    return RecommendedModel("Qwen2.5-3B-Instruct-GGUF", "Qwen2.5-3B-Instruct-GGUF", 2.1)


def find_lms_cli(extra_paths: list | None = None) -> Path | None:
    """Sucht die lms-CLI an typischen Pfaden (Windows) oder im PATH."""
    env = os.environ.get("CANDLEPILOT_LMS_CLI")
    if env and Path(env).exists():
        return Path(env)
    candidates: list[Path] = []
    if extra_paths:
        candidates.extend(Path(p) for p in extra_paths)
    names = ("lms.exe", "lms.cmd", "lms.bat", "lms") if os.name == "nt" else ("lms", "lms.exe")
    home = Path.home()
    for name in names:
        candidates.append(home / ".lmstudio" / "bin" / name)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        for sub in ("LM Studio", "LM Studio\\resources", "Programs\\LM Studio"):
            for name in names:
                candidates.append(Path(local) / sub / name)
                candidates.append(Path(local) / sub / "bin" / name)
    for name in names:
        candidates.append(Path("C:/Program Files/LM Studio") / name)
    for path in candidates:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    for name in ("lms", "lms.cmd", "lms.bat", "lms.exe"):
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


class LmsCliError(Exception):
    def __init__(self, message: str, kind: str = "cli") -> None:
        super().__init__(message)
        self.message = message
        self.kind = kind


def build_cli_command(
    exe, args: list[str], platform_name: str | None = None, comspec: str | None = None,
):
    """Baut den Aufruf für die lms-CLI. Unter Windows laufen .cmd/.bat über ``cmd /c``.

    .exe und Skripte unter Linux werden direkt gestartet (Liste). Bei .cmd/.bat wird ein
    cmd-Aufruf mit Anführungszeichen gebaut, damit auch Pfade mit Leerzeichen funktionieren.
    """
    exe = str(exe)
    platform_name = os.name if platform_name is None else platform_name
    if platform_name == "nt" and Path(exe).suffix.lower() in (".cmd", ".bat"):
        shell = comspec or os.environ.get("COMSPEC") or "cmd.exe"
        arg_text = subprocess.list2cmdline(list(args))
        inner = f'"{exe}"' + (f" {arg_text}" if arg_text else "")
        # cmd /s /c entfernt die äußeren Anführungszeichen → Pfade mit Leerzeichen bleiben heil.
        return f'"{shell}" /d /s /c "{inner}"'
    return [exe] + list(args)


def _cli_env() -> dict:
    """Umgebung für die lms-CLI: UTF-8-Ausgabe erzwingen (auch für Python-Hilfsskripte)."""
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


class LmsCli:
    """Kapselt die lms-Befehlszeile: status, ls --json, load, get, server start."""

    def __init__(self, exe, timeout: float = 30.0) -> None:
        self.exe = str(exe)
        self.timeout = float(timeout)
        self.commands: list[list[str]] = []

    def _run(self, args: list[str], timeout: float | None = None) -> tuple[int, str]:
        cmd = build_cli_command(self.exe, args)
        self.commands.append(list(args))
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=timeout or self.timeout,
                encoding="utf-8", errors="replace", env=_cli_env(), stdin=subprocess.DEVNULL,
            )
        except FileNotFoundError as exc:
            raise LmsCliError("Die lms-CLI wurde nicht gefunden.", kind="missing") from exc
        except subprocess.TimeoutExpired as exc:
            raise LmsCliError(f"lms {args[0]} hat nach {timeout or self.timeout:g} s nicht geantwortet.", kind="timeout") from exc
        except OSError as exc:
            raise LmsCliError(f"lms konnte nicht gestartet werden: {exc}", kind="cli") from exc
        output = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
        return proc.returncode, output.strip()

    def status(self) -> str:
        code, out = self._run(["status"])
        if code != 0:
            raise LmsCliError(f"lms status fehlgeschlagen: {out or 'keine Ausgabe'}")
        return out

    def is_server_running(self) -> bool:
        try:
            out = self.status().lower()
        except LmsCliError:
            return False
        if "not running" in out or "stopped" in out or "offline" in out:
            return False
        return "running" in out or "online" in out or "port" in out

    def server_start(self) -> tuple[bool, str]:
        try:
            code, out = self._run(["server", "start"], timeout=60.0)
        except LmsCliError as exc:
            return False, exc.message
        if code != 0:
            return False, out or "lms server start fehlgeschlagen."
        return True, out or "Server gestartet."

    def list_models(self) -> list[dict]:
        try:
            code, out = self._run(["ls", "--json"])
        except LmsCliError:
            return []
        if code != 0:
            return []
        start = out.find("[")
        if start < 0:
            return []
        try:
            data = json.loads(out[start:])
        except ValueError:
            return []
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    def _stream(self, args: list[str], progress=None, cancel=None, timeout: float = 900.0) -> tuple[bool, str, bool]:
        """Führt einen langen Befehl aus und liest Fortschritt („42 %“) zeilenweise."""
        cmd = build_cli_command(self.exe, args)
        self.commands.append(list(args))
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", bufsize=1, env=_cli_env(),
            )
        except FileNotFoundError:
            return False, "Die lms-CLI wurde nicht gefunden.", False
        except OSError as exc:
            return False, f"lms konnte nicht gestartet werden: {exc}", False
        lines: list[str] = []
        cancelled = False
        deadline = time.monotonic() + float(timeout)
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    cancelled = True
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    break
                if time.monotonic() > deadline:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    return False, f"lms {args[0]} hat zu lange gedauert.", False
                line = proc.stdout.readline() if proc.stdout is not None else ""
                if not line:
                    if proc.poll() is not None:
                        break
                    time.sleep(0.02)
                    continue
                line = line.strip()
                if not line:
                    continue
                lines.append(line)
                m = re.search(r"(\d{1,3})\s*%", line)
                if m and progress is not None:
                    try:
                        progress(max(0, min(100, int(m.group(1)))), line[:200])
                    except Exception:
                        pass
        finally:
            try:
                if cancelled:
                    proc.wait(timeout=5)
            except Exception:
                pass
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception:
                pass
        code = proc.poll()
        if code is None:
            try:
                code = proc.wait(timeout=5)
            except Exception:
                code = -1
        if cancelled:
            return False, "Abgebrochen.", True
        output = "\n".join(lines[-8:])
        if code != 0:
            return False, output or f"lms {args[0]} endete mit Fehler {code}.", False
        return True, output, False

    def load(self, model_key: str, progress=None, cancel=None) -> tuple[bool, str]:
        ok, msg, cancelled = self._stream(["load", model_key, "--yes"], progress, cancel, timeout=600.0)
        if cancelled:
            return False, "Abgebrochen."
        if not ok:
            return False, msg or f"Modell „{model_key}“ konnte nicht geladen werden."
        return True, msg or "Modell geladen."

    def download(self, model_name: str, progress=None, cancel=None) -> tuple[bool, str, bool]:
        """Startet ``lms get <name> --yes``. Liefert (ok, Meldung, abgebrochen)."""
        return self._stream(["get", model_name, "--yes"], progress, cancel, timeout=3600.0)


# ---------------------------------------------------------------------------- Testaufruf
def synthetic_veto_candles(count: int = 30) -> list[Candle]:
    base_ms = 1_780_000_000_000
    candles: list[Candle] = []
    price = 100.0
    for i in range(count):
        op = price
        price = price * 1.002
        hi = max(op, price) * 1.003
        lo = min(op, price) * 0.997
        candles.append(Candle(time=base_ms + i * 3_600_000, open=op, high=hi, low=lo, close=price, volume=1.0))
    return candles


class _StrictClient:
    """Hängt im zweiten Versuch eine klarere JSON-Aufforderung an."""

    def __init__(self, inner, model: str, strict: bool = False) -> None:
        self.inner = inner
        self.model = model
        self.strict = strict

    def check(self) -> ConnectionResult:
        if hasattr(self.inner, "check"):
            result = self.inner.check()
            if result.ok:
                return result
        return ConnectionResult(True, f"Verbunden · Antwortendes Modell: {self.model}", model=self.model, models=(self.model,))

    def chat(self, messages, **kwargs):
        if self.strict:
            messages = [dict(m) for m in messages]
            messages[-1]["content"] = (
                messages[-1]["content"]
                + "\n\nWICHTIG: Gib ausschließlich ein einzelnes gültiges JSON-Objekt aus, ohne Text davor "
                "oder danach und ohne Markdown. Beispiel: {\"allow\": true, \"confidence\": 0.7, \"reason\": \"kurz\"}"
            )
        return self.inner.chat(messages, **kwargs)


def test_veto_call(config, model: str, client=None, timeout: float = 8.0) -> tuple[bool, str, int]:
    """Echter Veto-Testaufruf mit dem gewählten Modell. Liefert (ok, Meldung, Versuche).

    Bei ungültiger Antwort wird einmal mit klarerer Aufforderung wiederholt.
    """
    cfg = replace(config, lm_model=model)
    base = client if client is not None else LmStudioClient(cfg.lm_base_url, model, max(2.0, float(timeout)))
    candles = synthetic_veto_candles()
    signal = Signal(action="buy", time=candles[-1].time, price=candles[-1].close, reason="Testkauf (Einrichtung)", symbol=cfg.symbol, timeframe=cfg.timeframe)
    last_reason = ""
    for attempt in (1, 2):
        wrapper = _StrictClient(base, model, strict=(attempt == 2))
        veto = LmVeto(cfg, client=wrapper)
        allowed, reason = veto.review(signal, candles)
        last_reason = reason
        if not reason.startswith("ungültige KI-Antwort"):
            state = "freigegeben" if allowed else "abgelehnt"
            answer = f"gültige JSON-Antwort ({state}: {reason[:120]})"
            return True, answer, attempt
    return False, last_reason or "ungültige KI-Antwort", 2


# ---------------------------------------------------------------------------- Einrichtung
@dataclass
class SetupOutcome:
    status: str  # ready | no_model | unreachable | cancelled | error | test_failed
    message: str
    model: str = ""
    reason: str = ""
    steps: list[str] = field(default_factory=list)


class ModelManager:
    """Führt die automatische Einrichtung aus (erkennen, wählen, laden/herunterladen, testen)."""

    def __init__(
        self,
        config,
        cli: LmsCli | None = None,
        tester=None,
        hardware=None,
        sleep=None,
        discover=None,
    ) -> None:
        self.config = config
        self.cli = cli
        self.tester = tester or (lambda model: test_veto_call(self.config, model))
        self.hardware = hardware or detect_hardware
        self.sleep = sleep or time.sleep
        self.discover = discover or discover_models

    def _discover(self) -> Discovery:
        return self.discover(self.config.lm_base_url, 2.5)

    def _candidates(self, models: list[ModelInfo], first: ModelInfo | None) -> list[ModelInfo]:
        choice = choose_model(models, 0.0, 0.0)
        ordered: list[ModelInfo] = []
        if first is not None:
            ordered.append(first)
        for m in choice.alternatives:
            if m not in ordered:
                ordered.append(m)
        return ordered

    def auto_setup(self, progress=None, cancel=None) -> SetupOutcome:
        steps: list[str] = []

        def report(pct, text: str) -> None:
            steps.append(text)
            if progress is not None:
                try:
                    progress(pct, text)
                except Exception:
                    pass

        def stopped() -> bool:
            return cancel is not None and cancel.is_set()

        ram, vram = self.hardware()
        rec = recommended_model(ram, vram)
        report(5, "Prüfe LM Studio …")
        disc = self._discover()
        if not disc.reachable and self.cli is not None:
            report(10, "LM Studio nicht erreichbar – starte den Server über die lms-CLI …")
            ok, msg = self.cli.server_start()
            if ok:
                for _ in range(3):
                    self.sleep(1.0)
                    disc = self._discover()
                    if disc.reachable:
                        break
        if not disc.reachable:
            message = f"LM Studio ist nicht erreichbar ({self.config.lm_base_url}). {LM_NOT_RUNNING_HINT}"
            report(100, message)
            return SetupOutcome("unreachable", message, "", steps=steps)
        if stopped():
            return SetupOutcome("cancelled", "Einrichtung abgebrochen.", steps=steps)

        choice = choose_model(disc.models, ram, vram)
        skipped_text = ""
        if choice.skipped:
            skipped_text = " Nicht geeignet: " + "; ".join(f"{mid} ({why})" for mid, why in choice.skipped) + "."

        model = choice.model
        if model is None:
            # Kein geeignetes Modell vorhanden → empfohlenes Modell herunterladen
            if self.cli is None:
                message = (
                    f"Kein geeignetes KI-Modell in LM Studio gefunden. Empfohlen: {rec.display} "
                    f"({rec.size_gb:.1f} GB). {CLI_MISSING_HINT.format(model=rec.display)}"
                ) + skipped_text
                report(100, message)
                return SetupOutcome("no_model", message, "", steps=steps)
            report(10, f"Lade empfohlenes Modell herunter: {rec.display} ({rec.size_gb:.1f} GB) …")

            def dl_progress(pct: int, text: str) -> None:
                report(10 + int(pct * 0.55), text or f"Download {pct} %")

            ok, msg, cancelled = self.cli.download(rec.search, progress=dl_progress, cancel=cancel)
            if cancelled or stopped():
                return SetupOutcome("cancelled", "Download abgebrochen – das Modell kann später erneut geladen werden.", steps=steps)
            if not ok:
                message = f"Download von {rec.display} fehlgeschlagen: {msg[:300]}. {CLI_MISSING_HINT.format(model=rec.display)}"
                report(100, message)
                return SetupOutcome("error", message, "", steps=steps)
            report(68, "Aktualisiere Modellliste …")
            disc = self._discover()
            choice = choose_model(disc.models, ram, vram)
            model = choice.model
            if model is None or not model.loaded:
                # Modell ist heruntergeladen, aber noch nicht geladen → unten laden
                key = self._cli_key(rec.search, rec.display)
                report(72, f"Lade Modell {key} …")
                ok, msg = self.cli.load(key)
                if not ok:
                    message = f"Modell „{key}“ konnte nicht geladen werden: {msg[:300]}"
                    report(100, message)
                    return SetupOutcome("error", message, "", steps=steps)
                disc = self._discover()
                choice = choose_model(disc.models, ram, vram)
                model = choice.model
                if model is None:
                    message = "Modell wurde geladen, taucht aber nicht in der Modellliste auf. Bitte LM Studio prüfen."
                    report(100, message)
                    return SetupOutcome("error", message, "", steps=steps)
        elif not model.loaded:
            if self.cli is None:
                message = (
                    f"Modell „{model.id}“ ist nicht geladen. Empfohlen: {rec.display}. "
                    + CLI_MISSING_HINT.format(model=model.id)
                ) + skipped_text
                report(100, message)
                return SetupOutcome("no_model", message, model.id, steps=steps)
            report(30, f"Lade Modell {model.id} …")
            ok, msg = self.cli.load(model.id)
            if not ok:
                message = f"Modell „{model.id}“ konnte nicht geladen werden: {msg[:300]}"
                report(100, message)
                return SetupOutcome("error", message, model.id, steps=steps)
            disc = self._discover()
            new_choice = choose_model(disc.models, ram, vram)
            model = new_choice.model or model
            choice = new_choice
            skipped_text = ""

        if stopped():
            return SetupOutcome("cancelled", "Einrichtung abgebrochen.", steps=steps)

        # Testaufruf mit dem echten Veto-Prompt; bei ungültiger Antwort nächstes Modell
        candidates = self._candidates(disc.models, model)
        failures: list[str] = []
        for idx, cand in enumerate(candidates[:3]):
            report(80 + min(idx * 5, 12), f"Teste Modell {cand.id} mit dem Veto-Prompt …")
            if stopped():
                return SetupOutcome("cancelled", "Einrichtung abgebrochen.", steps=steps)
            try:
                ok, detail = self.tester(cand.id)
            except Exception as exc:
                ok, detail = False, f"Testaufruf fehlgeschlagen: {exc}"
            if ok:
                reason = choice.reason if cand == model else f"Ausweichmodell, weil das erste Modell den Test nicht bestand: {cand.id}"
                message = f"KI-Modell bereit: {cand.id} – {detail}."
                report(100, message)
                return SetupOutcome("ready", message + skipped_text, cand.id, reason, steps)
            failures.append(f"{cand.id}: {detail[:200]}")
        message = (
            "Kein Modell bestand den Testaufruf (gültige JSON-Antwort nötig): "
            + " | ".join(failures)
            + f". Empfohlen: {rec.display}."
        )
        report(100, message)
        return SetupOutcome("test_failed", message, model.id if model else "", choice.reason, steps)

    def _cli_key(self, search: str, display: str) -> str:
        if self.cli is not None:
            try:
                for item in self.cli.list_models():
                    for key in ("modelKey", "path", "name", "id"):
                        val = str(item.get(key) or "")
                        if val and search.lower() in val.lower():
                            return val
            except Exception:
                pass
        return display


def quick_status(config, cli: LmsCli | None = None, hardware=None, discover=None) -> dict:
    """Schneller Zustand für Anzeige und Banner (ohne Laden/Download)."""
    disc_fn = discover or discover_models
    disc = disc_fn(config.lm_base_url, 1.5)
    if not disc.reachable:
        return {
            "reachable": False, "source": "", "models": [], "suitable": [], "loaded": [],
            "chosen": None, "reason": "", "message": disc.message, "cli": bool(cli),
        }
    ram, vram = (hardware or detect_hardware)()
    choice = choose_model(disc.models, ram, vram)
    loaded = [m for m in disc.models if m.loaded]
    suitable = [m for m in disc.models if not m.embedding and not (m.context and m.context < MIN_CONTEXT)]
    message = disc.message
    if choice.model is None:
        rec = recommended_model(ram, vram)
        message = (
            f"Geladenes Modell ist nicht geeignet (Embedding oder zu wenig Kontext). "
            f"Empfohlen: {rec.display} ({rec.size_gb:.1f} GB) – „Automatisch einrichten“ lädt und testet es."
        )
    elif not loaded:
        message = f"LM Studio erreichbar, aber kein Modell geladen. Empfohlen: {choice.model.id}."
    return {
        "reachable": True, "source": disc.source, "models": disc.models, "suitable": suitable,
        "loaded": loaded, "chosen": choice.model, "reason": choice.reason, "message": message,
        "cli": bool(cli),
    }


def veto_banner_needed(config, status: dict) -> tuple[bool, str]:
    """Banner-Entscheidung: Veto aktiv und kein nutzbares Modell geladen."""
    veto_active = bool(getattr(config, "ai_veto", False)) or str(getattr(config, "strategy_mode", "")) == "lmstudio"
    if not veto_active:
        return False, ""
    if not status.get("reachable"):
        return True, "KI nicht erreichbar: kein Handel, bis ein Modell geladen ist – LM Studio starten und „Automatisch einrichten“ drücken."
    loaded = status.get("loaded") or []
    suitable_loaded = [m for m in loaded if not getattr(m, "embedding", False)]
    if not suitable_loaded:
        return True, "KI nicht erreichbar: kein Handel, bis ein Modell geladen ist – „Automatisch einrichten“ lädt und testet ein Modell."
    return False, ""
