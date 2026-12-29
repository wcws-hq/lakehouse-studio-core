# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fernet encryption at rest for secrets of one feature area (git credentials, notification URLs, webhook secrets, the secrets manager).

Each area has its own key file `secret.key` (mode 600) under data_dir(area), generated on first use. A caller whose key must outlive one
environment (workspace-scoped secrets) passes the directory itself. Decrypted values stay inside the backend process: API responses carry
`public_view()` only and `redact()` scrubs error text.
"""
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.paths import data_dir


class VaultError(Exception):
    """The stored ciphertext cannot be decrypted with the current key file."""


class Vault:
    def __init__(self, area: str, folder: Path | None = None) -> None:
        self.area = area
        self._folder = folder
        self._lock = threading.Lock()
        self._fernet: Fernet | None = None

    def _load(self) -> Fernet:
        with self._lock:
            if self._fernet is None:
                folder = self._folder if self._folder is not None else data_dir(self.area)
                folder.mkdir(parents=True, exist_ok=True)
                folder.chmod(0o700)
                key = folder / "secret.key"
                if not key.exists():
                    try:
                        fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    except FileExistsError:  # another environment's process created the shared key first
                        pass
                    else:
                        with os.fdopen(fd, "wb") as f:
                            f.write(Fernet.generate_key())
                key.chmod(0o600)
                for _ in range(50):  # a process that lost the race above may see the file before its owner has written the key
                    material = key.read_bytes().strip()
                    if material:
                        break
                    time.sleep(0.1)
                self._fernet = Fernet(material)
            return self._fernet

    def encrypt(self, data: dict[str, Any]) -> str:
        return self._load().encrypt(json.dumps(data, separators=(",", ":")).encode()).decode() if data else ""

    def decrypt(self, token: str) -> dict[str, Any]:
        if not token:
            return {}
        try:
            return json.loads(self._load().decrypt(token.encode()))
        except InvalidToken as e:
            raise VaultError(f"stored secrets cannot be decrypted; data/{self.area}/secret.key changed or is damaged") from e

    def encrypt_bytes(self, data: bytes) -> bytes:
        """Fernet token of raw bytes (stored documents and parsed text); the key is the area's `secret.key`."""
        return self._load().encrypt(data)

    def decrypt_bytes(self, token: bytes) -> bytes:
        try:
            return self._load().decrypt(token)
        except InvalidToken as e:
            raise VaultError(f"stored data cannot be decrypted; data/{self.area}/secret.key changed or is damaged") from e


def hint(value: str) -> str:
    """Masked rendering of a secret for the UI: at most the last four characters of long values."""
    return "\u2022\u2022\u2022\u2022" + value[-4:] if len(value) >= 12 else "\u2022\u2022\u2022\u2022"


def public_view(secrets: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {k: {"set": True, "hint": hint(v)} for k, v in secrets.items() if isinstance(v, str) and v}


def redact(text: str, *secret_maps: dict[str, Any]) -> str:
    """Remove every known secret value (and each line of multi-line secrets such as PEM keys) from `text`."""
    values: set[str] = set()
    for m in secret_maps:
        for v in m.values():
            if isinstance(v, str) and len(v) >= 6:
                values.add(v)
                values.update(line.strip() for line in v.splitlines() if len(line.strip()) >= 12)
    for v in sorted(values, key=len, reverse=True):
        text = text.replace(v, "***")
    return text
