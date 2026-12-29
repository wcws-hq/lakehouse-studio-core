# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Sealed values. A token is `ai1.<v>.<base64url(nonce || ciphertext+tag)>`: AES-256-GCM, the key is HKDF-SHA256(data key v, salt = the subject's salt,
info = subject) and the authenticated data is `<subject>|<label>`. A token therefore opens only for the subject and the field (`label`) it was sealed for:
moving it to another owner or column fails authentication.

`seal` needs no authorization (the application may always write); `open` asks `authz.authorize` first. Nothing here logs plaintext or key material.
"""
import base64
import json
import os
import re
from typing import Any

from cryptography.exceptions import InvalidTag

from app.aiprotect import authz, keyring
from app.aiprotect.errors import Corrupt

SEALED_PREFIX = "ai1."
NONCE_BYTES = 12
TAG_BYTES = 16
# A token is at least prefix, one digit version, a dot and base64 of nonce + tag. Plain text that merely starts with "ai1." is not mistaken for a token.
_TOKEN = re.compile(rf"^ai1\.(\d{{1,9}})\.([A-Za-z0-9_-]{{{(NONCE_BYTES + TAG_BYTES) * 4 // 3},}})$")


def user_subject(user_id: str) -> str:
    return f"user:{user_id}"


def is_sealed(value: str | None) -> bool:
    return isinstance(value, str) and _TOKEN.match(value) is not None


def token_version(token: str | None) -> int | None:
    """The data key version a token was sealed with, or None when `token` is not a token."""
    m = _TOKEN.match(token) if isinstance(token, str) else None
    return int(m.group(1)) if m else None


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _aad(subject: str, label: str) -> bytes:
    return f"{subject}|{label}".encode()


def seal(value: str | bytes | dict | list | None, *, subject: str, label: str) -> str:
    """Seal `value` for `subject`. Empty input ("", b"", None) stays "". dict and list are JSON encoded (read back with open(as_json=True)). A string that already
    looks like a token is sealed again like any other text: seal never skips content, callers decide with `is_sealed` first."""
    if value is None or value == "" or value == b"":
        return ""
    if isinstance(value, (dict, list)):
        data = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()
    elif isinstance(value, (bytes, bytearray)):
        data = bytes(value)
    else:
        data = value.encode()
    kr = keyring.active()
    version = kr.current_version()
    cipher = kr.cipher(version, subject, create=True)
    nonce = os.urandom(NONCE_BYTES)
    return f"{SEALED_PREFIX}{version}.{_b64e(nonce + cipher.encrypt(nonce, data, _aad(subject, label)))}"


def open(token: str | None, *, subject: str, label: str, as_json: bool = False, bytes_: bool = False) -> Any:  # noqa: A001 - public API name of the contract
    """The plaintext of a token. Input that is not a token is legacy plaintext and is returned as it is (as_json parses it, bytes_ encodes it; "" gives None
    with as_json). A token needs decrypt authorization (`authz.authorize`: Locked) and a subject that was not erased (Erased)."""
    m = _TOKEN.match(token) if isinstance(token, str) else None
    if m is None:
        if as_json:
            return json.loads(token) if token else None
        if bytes_:
            return (token or "").encode()
        return token if token is not None else ""
    authz.authorize(subject)
    version = int(m.group(1))
    blob = _b64d(m.group(2))
    kr = keyring.active()
    cipher = kr.cipher(version, subject, create=False)
    try:
        data = cipher.decrypt(blob[:NONCE_BYTES], blob[NONCE_BYTES:], _aad(subject, label))
    except InvalidTag:
        raise Corrupt() from None
    if bytes_:
        return data
    text = data.decode()
    return json.loads(text) if as_json else text
