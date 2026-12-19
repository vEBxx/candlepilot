"""Sichere Aufbewahrung der Börsenschlüssel (API Key, Secret, ggf. Passphrase).

- Unter Windows: Verschlüsselung mit Windows DPAPI (``CryptProtectData``), Schlüssel hängen am
  Windows-Benutzerkonto. Datei: ``secrets.dat`` im Datenordner.
- Auf anderen Systemen (Entwicklung/Test): verschlüsselte Datei ``secrets.dat`` mit zufälligem
  Schlüssel in ``secrets.key`` (Rechte 0600). Das ist nur ein Entwicklungsschutz.
- Niemals Klartext in Dateien oder Logs. Die Oberfläche bekommt nur maskierte Werte
  (``mask_secret``); vollständige Schlüssel liefert nur ``get_keys`` für den Börsen-Client.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import os
import secrets as _secrets
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

EXCHANGES = ("binance", "okx")
EXCHANGE_LABELS = {"binance": "Binance Spot", "okx": "OKX Spot"}


class SecretStoreError(Exception):
    """Schlüsselspeicher konnte nicht gelesen oder geschrieben werden."""


def mask_secret(value: str) -> str:
    """Zeigt nur die letzten 4 Zeichen; kurze Werte werden ganz verdeckt."""
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 4:
        return "•" * len(text)
    return "•" * (len(text) - 4) + text[-4:]


@dataclass(frozen=True)
class SecretInfo:
    configured: bool
    key_masked: str = ""
    secret_masked: str = ""
    passphrase_masked: str = ""
    backend: str = ""


class SecretStore(ABC):
    """Gemeinsame Schnittstelle. ``exchange`` ist "binance" oder "okx"."""

    backend_label: str = ""

    @abstractmethod
    def _load(self) -> dict:
        raise NotImplementedError

    @abstractmethod
    def _save(self, data: dict) -> None:
        raise NotImplementedError

    def set_keys(self, exchange: str, api_key: str, api_secret: str, passphrase: str = "") -> None:
        name = str(exchange).lower()
        if name not in EXCHANGES:
            raise ValueError("Unbekannte Börse")
        key = str(api_key or "").strip()
        secret = str(api_secret or "").strip()
        phrase = str(passphrase or "").strip()
        if not key or not secret:
            raise ValueError("API Key und Secret müssen eingetragen sein")
        if name == "okx" and not phrase:
            raise ValueError("OKX braucht zusätzlich die API-Passphrase")
        for label, value in (("API Key", key), ("API Secret", secret), ("API-Passphrase", phrase)):
            if len(value) > 256:
                raise ValueError(f"{label} ist zu lang (höchstens 256 Zeichen) – bitte den Schlüssel prüfen")
            if any(ord(ch) < 33 or ord(ch) > 126 for ch in value):
                raise ValueError(
                    f"{label} enthält ungültige Zeichen – erlaubt sind nur Buchstaben, Ziffern und "
                    "übliche Sonderzeichen ohne Leerzeichen"
                )
        data = self._load()
        data[name] = {"key": key, "secret": secret, "passphrase": phrase}
        self._save(data)

    def get_keys(self, exchange: str) -> tuple[str, str, str] | None:
        """Vollständige Schlüssel nur für den Börsen-Client. Niemals in der Oberfläche anzeigen."""
        item = self._load().get(str(exchange).lower())
        if not isinstance(item, dict):
            return None
        key, secret, phrase = item.get("key", ""), item.get("secret", ""), item.get("passphrase", "")
        if not isinstance(key, str) or not isinstance(secret, str):
            return None
        if not key or not secret:
            return None
        if str(exchange).lower() == "okx" and not phrase:
            return None
        return key, secret, str(phrase or "")

    def delete_keys(self, exchange: str) -> None:
        name = str(exchange).lower()
        data = self._load()
        if name in data:
            data.pop(name, None)
            self._save(data)

    def has_keys(self, exchange: str) -> bool:
        return self.get_keys(exchange) is not None

    def describe(self, exchange: str) -> SecretInfo:
        name = str(exchange or "").lower()
        if name not in EXCHANGES:
            return SecretInfo(False, backend=self.backend_label)
        try:
            item = self._load().get(name)
        except SecretStoreError:
            item = None
        if not isinstance(item, dict):
            return SecretInfo(False, backend=self.backend_label)
        key = str(item.get("key", "") or "")
        secret = str(item.get("secret", "") or "")
        phrase = str(item.get("passphrase", "") or "")
        if not key or not secret:
            return SecretInfo(False, backend=self.backend_label)
        configured = not (name == "okx" and not phrase)
        return SecretInfo(
            configured=configured,
            key_masked=mask_secret(key),
            secret_masked=mask_secret(secret),
            passphrase_masked=mask_secret(phrase) if phrase else "",
            backend=self.backend_label,
        )


# ---------------------------------------------------------------------------- Datei-Backends
class _FileStoreBase(SecretStore):
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "secrets.dat"

    def _encode(self, plaintext: bytes) -> bytes:
        raise NotImplementedError

    def _decode(self, blob: bytes) -> bytes:
        raise NotImplementedError

    def _load(self) -> dict:
        try:
            raw = self.path.read_bytes()
        except OSError:
            return {}
        if not raw:
            return {}
        try:
            data = json.loads(self._decode(raw).decode("utf-8"))
        except (SecretStoreError, ValueError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict) -> None:
        plaintext = json.dumps(data, ensure_ascii=False).encode("utf-8")
        blob = self._encode(plaintext)
        tmp = self.path.with_suffix(".dat.tmp")
        try:
            with open(tmp, "wb") as fh:
                fh.write(blob)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)
        except OSError as exc:
            raise SecretStoreError(f"Schlüssel konnten nicht gespeichert werden: {exc}") from exc


class EncryptedFileStore(_FileStoreBase):
    """Verschlüsselte Datei mit zufälligem Schlüssel (SHA-256-Stromchiffre + HMAC).

    Für Windows gibt es ``WindowsDpapiStore``; dieses Backend ist für Entwicklung/Test gedacht.
    """

    backend_label = "verschlüsselte Datei (Entwicklung)"

    def __init__(self, data_dir: Path) -> None:
        super().__init__(data_dir)
        self.key_path = self.data_dir / "secrets.key"

    def _key(self) -> bytes:
        try:
            raw = self.key_path.read_text(encoding="ascii").strip()
            key = bytes.fromhex(raw)
            if len(key) >= 16:
                return key
        except (OSError, ValueError):
            pass
        key = _secrets.token_bytes(32)
        try:
            self.key_path.write_text(key.hex(), encoding="ascii")
            try:
                os.chmod(self.key_path, 0o600)
            except OSError:
                pass
        except OSError as exc:
            raise SecretStoreError(f"Schlüsseldatei konnte nicht geschrieben werden: {exc}") from exc
        return key

    @staticmethod
    def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
        out = bytearray()
        counter = 0
        while len(out) < length:
            out.extend(hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest())
            counter += 1
        return bytes(out[:length])

    def _encode(self, plaintext: bytes) -> bytes:
        key = self._key()
        nonce = _secrets.token_bytes(16)
        stream = self._keystream(key, nonce, len(plaintext))
        cipher = bytes(a ^ b for a, b in zip(plaintext, stream))
        tag = hmac.new(key, nonce + cipher, hashlib.sha256).digest()
        payload = {"v": 1, "nonce": nonce.hex(), "data": base64.b64encode(cipher).decode("ascii"), "tag": tag.hex()}
        return json.dumps(payload).encode("ascii")

    def _decode(self, blob: bytes) -> bytes:
        try:
            payload = json.loads(blob.decode("ascii"))
            nonce = bytes.fromhex(payload["nonce"])
            cipher = base64.b64decode(payload["data"])
            tag = bytes.fromhex(payload["tag"])
        except (ValueError, KeyError, TypeError) as exc:
            raise SecretStoreError("Schlüsseldatei ist beschädigt") from exc
        try:
            key = bytes.fromhex(self.key_path.read_text(encoding="ascii").strip())
        except (OSError, ValueError) as exc:
            raise SecretStoreError("Schlüsseldatei fehlt") from exc
        expected = hmac.new(key, nonce + cipher, hashlib.sha256).digest()
        if not hmac.compare_digest(expected, tag):
            raise SecretStoreError("Schlüsseldatei ist beschädigt (Prüfsumme falsch)")
        stream = self._keystream(key, nonce, len(cipher))
        return bytes(a ^ b for a, b in zip(cipher, stream))


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


class WindowsDpapiStore(_FileStoreBase):
    """Windows DPAPI: Die Daten werden mit dem Windows-Benutzerkonto verschlüsselt."""

    backend_label = "Windows DPAPI"
    _ENTROPY = b"CandlePilot-Secrets-v1"

    def _call(self, data: bytes, protect: bool) -> bytes:
        if sys.platform != "win32":
            raise SecretStoreError("Windows DPAPI ist nur unter Windows verfügbar")
        crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        buffer = ctypes.create_string_buffer(data, len(data))
        in_blob = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
        entropy_buf = ctypes.create_string_buffer(self._ENTROPY, len(self._ENTROPY))
        entropy_blob = _DataBlob(len(self._ENTROPY), ctypes.cast(entropy_buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = _DataBlob()
        flags = 0x01  # CRYPTPROTECT_UI_FORBIDDEN
        if protect:
            ok = crypt32.CryptProtectData(
                ctypes.byref(in_blob), "CandlePilot", ctypes.byref(entropy_blob), None, None, flags, ctypes.byref(out_blob)
            )
        else:
            ok = crypt32.CryptUnprotectData(
                ctypes.byref(in_blob), None, ctypes.byref(entropy_blob), None, None, flags, ctypes.byref(out_blob)
            )
        if not ok:
            raise SecretStoreError("Windows DPAPI konnte die Schlüssel nicht verarbeiten")
        try:
            result = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)
        return result

    def _encode(self, plaintext: bytes) -> bytes:
        return base64.b64encode(self._call(plaintext, True))

    def _decode(self, blob: bytes) -> bytes:
        try:
            raw = base64.b64decode(blob.strip(), validate=True)
        except ValueError as exc:
            raise SecretStoreError("Schlüsseldatei ist beschädigt") from exc
        return self._call(raw, False)


def default_store(data_dir: Path) -> SecretStore:
    """Windows: DPAPI; falls DPAPI nicht bereitsteht, verschlüsselte Datei. Sonst verschlüsselte Datei."""
    if sys.platform == "win32":
        store = WindowsDpapiStore(data_dir)
        try:
            # Kurzer Funktionstest: Verschlüsseln/Entschlüsseln muss auf dem PC funktionieren
            probe = store._decode(store._encode(b"probe"))
            if probe == b"probe":
                return store
        except Exception:
            pass
    return EncryptedFileStore(data_dir)
