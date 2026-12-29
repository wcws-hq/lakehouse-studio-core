# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The default key provider (`local`): the install master key lives in `<control dir>/aiprotect/master.json` (mode 600), outside every environment's state
directory and therefore outside every backup and clone of an environment.

`master.json` = {versions: [{ref, key (base64), created_at}], current: ref}. A data key is wrapped with AES-256-GCM under one master version; the wrapped key's
authenticated data is the canonical encryption context, so a wrapped key copied to another workspace or purpose does not unwrap. Rotating adds a version and
makes it current; old versions stay for unwrap until `retire` removes one (after every wrapped key was re-wrapped, see `keyring.rotate_master`).
"""
import base64
import fcntl
import json
import os
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.aiprotect import providers_common as common
from app.aiprotect.provider import KeyProviderError, Wrapped, register
from app.paths import control_dir

KIND = "local"
LABEL = "Local master key file"
FIELDS: list[dict[str, Any]] = []  # nothing to configure
MASTER_KEY_BYTES = 32
NONCE_BYTES = 12
FILE_MODE = 0o600


def protect_dir() -> Path:
    """`<control dir>/aiprotect`, owner-only; holds the keyrings, the provider configuration, its vault key and the local master key."""
    path = control_dir() / "aiprotect"
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def write_private(path: Path, data: bytes) -> None:
    """Atomic replace with mode 600 from the first byte (never a window with a wider mode)."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class LocalProvider:
    id = KIND
    label = LABEL

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loaded: tuple[tuple[str, int], dict[str, Any]] | None = None

    @property
    def _path(self) -> Path:
        return protect_dir() / "master.json"

    # ---- file ----

    def _read(self) -> dict[str, Any]:
        path = self._path
        stamp = (str(path), path.stat().st_mtime_ns) if path.exists() else None
        if stamp is not None and self._loaded is not None and self._loaded[0] == stamp:
            return self._loaded[1]
        if stamp is None:
            self._mutate(lambda doc: None)  # creates the first version
            return self._read()
        try:
            doc = json.loads(path.read_text())
            doc["current"], doc["versions"]  # noqa: B018 - shape check
        except (OSError, ValueError, KeyError) as e:
            raise KeyProviderError("The local master key file is damaged or unreadable") from e
        self._loaded = (stamp, doc)
        return doc

    def _mutate(self, change: Any) -> dict[str, Any]:
        """Read-modify-write under an exclusive file lock (other processes of the install share this file); `change(doc)` edits the document in place."""
        with self._lock, open(protect_dir() / "master.lock", "a+") as lock:
            os.chmod(lock.name, FILE_MODE)
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                if self._path.exists():
                    doc = json.loads(self._path.read_text())
                else:
                    doc = {"versions": [self._new_version("1")], "current": "1"}
                    write_private(self._path, json.dumps(doc).encode())
                before = json.dumps(doc, sort_keys=True)
                change(doc)
                if json.dumps(doc, sort_keys=True) != before:
                    write_private(self._path, json.dumps(doc).encode())
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
            self._loaded = None
            return doc

    @staticmethod
    def _new_version(ref: str) -> dict[str, str]:
        return {"ref": ref, "key": base64.b64encode(secrets.token_bytes(MASTER_KEY_BYTES)).decode(), "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}

    def _key(self, ref: str) -> bytes:
        for v in self._read()["versions"]:
            if v["ref"] == ref:
                return base64.b64decode(v["key"])
        raise KeyProviderError(f"Local master key version {ref} is not available (it was retired or this install never had it)")

    # ---- KeyProvider ----

    def current_ref(self) -> str:
        return str(self._read()["current"])

    def refs(self) -> list[str]:
        return [str(v["ref"]) for v in self._read()["versions"]]

    def wrap(self, key: bytes, *, context: dict[str, str]) -> Wrapped:
        common.check_key_bytes(key)
        ref = self.current_ref()
        nonce = secrets.token_bytes(NONCE_BYTES)
        blob = nonce + AESGCM(self._key(ref)).encrypt(nonce, bytes(key), common.canonical_context(context))
        return Wrapped(KIND, ref, blob)

    def unwrap(self, wrapped: Wrapped, *, context: dict[str, str]) -> bytes:
        if len(wrapped.blob) <= NONCE_BYTES:
            raise KeyProviderError("The wrapped key is damaged")
        try:
            return AESGCM(self._key(wrapped.key_ref)).decrypt(wrapped.blob[:NONCE_BYTES], wrapped.blob[NONCE_BYTES:], common.canonical_context(context))
        except InvalidTag:
            raise KeyProviderError("The wrapped key does not open with this master key and workspace (wrong key, or copied from another workspace)") from None

    def rotate(self) -> str:
        def add(doc: dict[str, Any]) -> None:
            ref = str(max(int(v["ref"]) for v in doc["versions"]) + 1)
            doc["versions"].append(self._new_version(ref))
            doc["current"] = ref
        return str(self._mutate(add)["current"])

    def retire(self, ref: str) -> bool:
        """Remove an old master version; refused for the current one. Returns whether a version was removed."""
        removed = False

        def drop(doc: dict[str, Any]) -> None:
            nonlocal removed
            if ref == doc["current"]:
                raise KeyProviderError("The current master key version cannot be retired")
            kept = [v for v in doc["versions"] if v["ref"] != ref]
            removed = len(kept) != len(doc["versions"])
            doc["versions"] = kept
        self._mutate(drop)
        return removed

    def health(self) -> dict[str, Any]:
        return common.health_round_trip(self)


register(KIND, lambda _config: LocalProvider())
