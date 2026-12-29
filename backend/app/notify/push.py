# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Web Push (RFC 8030, VAPID RFC 8292) with pywebpush.

The VAPID key pair is generated on first use and kept in data_dir('notify') (private key mode 600). Browsers subscribe with
the public key from `public_key()`; `send` encrypts and posts one message to a subscription's push service.
"""
import base64
import json
import os
import threading
import time
from typing import Any

from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from py_vapid import Vapid
from pywebpush import WebPushException, webpush

from app import netsafe
from app.git.vault import Vault
from app.paths import data_dir

vault = Vault("notify")
_lock = threading.Lock()
SUBJECT_ENV = "LAKEHOUSE_VAPID_SUBJECT"
DEFAULT_SUBJECT = "mailto:admin@lakehouse.local"


def _key_path() -> str:
    return str(data_dir("notify") / "vapid_private.pem")


def _vapid() -> Vapid:
    with _lock:
        path = _key_path()
        if not os.path.exists(path):
            v = Vapid()
            v.generate_keys()
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:  # another process of this environment created the key first
                pass
            else:
                with os.fdopen(fd, "wb") as f:
                    f.write(v.private_pem())
        for _ in range(50):  # a process that lost the race above may see the file before its owner has written the key
            if os.path.getsize(path):
                break
            time.sleep(0.1)
        return Vapid.from_file(path)


def public_key() -> str:
    """The applicationServerKey for `pushManager.subscribe`: URL-safe base64 of the uncompressed P-256 point."""
    raw = _vapid().public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def send(endpoint: str, keys: dict[str, str], payload: dict[str, Any]) -> tuple[bool, str | None, bool]:
    """Deliver one message. Returns (ok, error, gone) where gone means the push service says the subscription no longer exists."""
    try:
        webpush(subscription_info={"endpoint": endpoint, "keys": keys}, data=json.dumps(payload), vapid_private_key=_vapid(),
                vapid_claims={"sub": os.environ.get(SUBJECT_ENV, DEFAULT_SUBJECT)}, ttl=3600, timeout=15,
                requests_session=netsafe.requests_session(timeout=15))  # connects only to an address that passed netsafe, on every redirect hop too
        return True, None, False
    except WebPushException as e:
        status = getattr(e.response, "status_code", None)
        return False, f"Push service answered {status}" if status else str(e)[:300], status in (404, 410)
    except Exception as e:  # noqa: BLE001 - network and key errors
        return False, str(e)[:300], False
