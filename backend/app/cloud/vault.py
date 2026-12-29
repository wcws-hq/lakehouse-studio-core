# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Encryption at rest for cloud credentials and SSH keys.

Secrets are serialised as JSON and encrypted with Fernet (AES-128-CBC + HMAC-SHA256). The key lives in
backend/data/cloud/secret.key (mode 600) and is generated on first use. The key file and the database next to it
are the only places a secret exists in clear text after decryption, and decrypted values never leave this process:
API responses carry `public_view()` only, and `redact()` scrubs error text before it is logged or returned.
"""
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.paths import data_dir

DATA_DIR = data_dir("cloud")
KEY_FILE = DATA_DIR / "secret.key"

_lock = threading.Lock()
_fernet: Fernet | None = None


class VaultError(Exception):
    """The stored ciphertext cannot be decrypted with the current key file."""


def ensure_dir() -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    DATA_DIR.chmod(0o700)
    return DATA_DIR


def _load() -> Fernet:
    global _fernet
    with _lock:
        if _fernet is None:
            ensure_dir()
            if not KEY_FILE.exists():
                try:
                    fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:  # another process of this environment created the key first
                    pass
                else:
                    with os.fdopen(fd, "wb") as f:
                        f.write(Fernet.generate_key())
            KEY_FILE.chmod(0o600)
            for _ in range(50):  # a process that lost the race above may see the file before its owner has written the key
                material = KEY_FILE.read_bytes().strip()
                if material:
                    break
                time.sleep(0.1)
            _fernet = Fernet(material)
        return _fernet


def encrypt(data: dict[str, Any]) -> str:
    if not data:
        return ""
    return _load().encrypt(json.dumps(data, separators=(",", ":")).encode()).decode()


def decrypt(token: str) -> dict[str, Any]:
    if not token:
        return {}
    try:
        return json.loads(_load().decrypt(token.encode()))
    except InvalidToken as e:
        raise VaultError("stored credentials cannot be decrypted; backend/data/cloud/secret.key changed or is damaged") from e


def hint(value: str) -> str:
    """Masked rendering of a secret for the UI: never more than the last four characters of long values."""
    return "\u2022\u2022\u2022\u2022" + value[-4:] if len(value) >= 12 else "\u2022\u2022\u2022\u2022"


def public_view(secrets: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """What the API may reveal about stored secrets: that each one is set, plus a masked hint."""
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
