# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Key lifecycle: data key rotation, master key rotation, provider switch, crypto-erase, recovery bundle.

Data key rotation (`rotate_data_key`)
    Adds data key version v+1 and makes it the sealing key at once; sealed values of older versions keep opening. Re-sealing old rows is the job runner's work
    (`migrate.start('reseal')`, started here); when it reports that no row is left on an old version it calls `retire_data_key(v)`. IDEMPOTENCY RULE: while an
    older version is still active (the re-seal is unfinished), a call returns the newest version and re-kicks the job instead of creating another key; a call
    with the same `call_id` as the previous one, or any call within DEDUP_SECONDS of the previous rotation, returns that rotation's version.

Master key rotation (`rotate_master_key`)
    The provider starts a new master key version, then every wrapped data key and search key of every environment keyring is re-wrapped under it, one SQLite
    transaction per keyring. Content is untouched. If some keys are still on an older master version (an earlier run was interrupted) the call only finishes
    the re-wrap, so a rerun never piles up master versions; a repeat of the same call_id or within DEDUP_SECONDS is a no-op. Old master versions stay for
    unwrapping (old backups of a keyring) until `retire_master_versions`.

Provider switch (`switch_provider`)
    Test the new provider (real wrap/unwrap), record it as `pending` next to the still active one, re-wrap every keyring under it, then make it active. Until the
    last transaction committed the old provider remains configured, and a crash leaves every key readable through either.
"""
import base64
import json
import logging
import os
import time
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from app.aiprotect import keyring, provider_config
from app.aiprotect.errors import KeyringError
from app.aiprotect.keyring import now_iso
from app.aiprotect.provider import KeyProviderError

log = logging.getLogger("uvicorn.error")

DEDUP_SECONDS = 30
MIN_PASSPHRASE_CHARS = 12
MAX_PASSPHRASE_CHARS = 1024
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1
SCRYPT_SALT_BYTES = 16
BUNDLE_PREFIX = "lhrb1."
BUNDLE_AAD = b"lakehouse-ai-recovery-bundle-v1"
BUNDLE_MAX_BYTES = 64 * 1024 * 1024
NONCE_BYTES = 12
DATA_ROTATION_META = "data_rotation"
MASTER_ROTATION_META = "master_rotation"


def _all_keyrings() -> list[keyring.Keyring]:
    active = keyring.active()
    others = [keyring.for_slug(s) for s in keyring.all_slugs() if keyring.for_slug(s) is not active]
    return [active, *others]


# ---------------------------------------------------------------------- data key

def rotate_data_key(call_id: str | None = None) -> int:
    """Create the next data key version (see the module docstring for the idempotency rule) and start the re-seal job. Returns the version that seals new content."""
    return begin_data_key_rotation(call_id)[0]


def begin_data_key_rotation(call_id: str | None = None) -> tuple[int, bool]:
    """`rotate_data_key` that also says whether a new version was created (False: an in-flight or recent rotation was returned)."""
    kr = keyring.active()
    with provider_config.exclusive():
        kr.current_version()  # the first key exists before anything is rotated
        active = [k["version"] for k in kr.data_keys_info() if k["state"] == keyring.STATE_ACTIVE]
        last = kr.get_meta(DATA_ROTATION_META)
        if len(active) > 1:
            version, created = max(active), False
        elif last and last["version"] == max(active) and ((call_id and last.get("call_id") == call_id) or time.time() - last["at"] < DEDUP_SECONDS):
            version, created = last["version"], False
        else:
            version, created = kr.add_data_key(), True
            kr.set_meta(DATA_ROTATION_META, {"version": version, "at": time.time(), "call_id": call_id})
    _start_reseal()
    return version, created


def _start_reseal() -> None:
    from app.aiprotect import migrate
    try:
        migrate.start("reseal")
    except migrate.MigrationError as e:  # the key is rotated either way; the job state shows the failure and the next call starts it again
        log.warning("data key rotation: the re-seal job did not start: %s", e)


def retire_data_key(version: int) -> bool:
    """Mark an old data key version retired (kept: backups made before the rotation still need it). Refused for the sealing key, for an unknown version and
    while a store still reports sealed rows on that version. Returns whether the state changed."""
    from app.aiprotect import migrate
    for t in migrate.targets():
        counts = t.version_counts() if t.version_counts is not None else {}
        if counts.get(version):
            raise KeyringError(f"Rows of {t.label} are still sealed with key version {version}", status=409, code="key_in_use")
    return keyring.active().retire_data_key(version)


# ---------------------------------------------------------------------- master key

def rotate_master_key(call_id: str | None = None) -> dict[str, Any]:
    """Rotate the master key and re-wrap every key; returns {key_ref, rewrapped, already}. See the module docstring."""
    kr = keyring.active()
    with provider_config.exclusive():
        current = provider_config.current()
        if current.pending is not None:
            raise KeyringError("A key provider switch is unfinished; finish it first", status=409, code="provider_switch_pending")
        provider = current.active
        kr.ensure_keys()
        rings = _all_keyrings()
        last = kr.get_meta(MASTER_ROTATION_META)
        unfinished = sum(r.stale_count(provider) for r in rings)
        if not unfinished and last and ((call_id and last.get("call_id") == call_id) or time.time() - last["at"] < DEDUP_SECONDS):
            return {"key_ref": last["key_ref"], "rewrapped": 0, "already": True}
        try:
            ref = provider.current_ref() if unfinished else provider.rotate()
        except KeyProviderError as e:
            raise KeyringError(str(e), status=503, code="key_provider_error") from e
        rewrapped = sum(r.rewrap(provider) for r in rings)
        kr.set_meta(MASTER_ROTATION_META, {"key_ref": ref, "at": time.time(), "call_id": call_id})
    return {"key_ref": ref, "rewrapped": rewrapped, "already": False}


def retire_master_versions() -> list[str]:
    """Drop old master key versions that no wrapped key in any keyring uses any more (local provider only; KMS services keep their own key versions).
    Returns the refs removed."""
    with provider_config.exclusive():
        provider = provider_config.active_provider()
        retire = getattr(provider, "retire", None)
        if retire is None:
            return []
        in_use = {ref for r in _all_keyrings() for pid, ref in r.refs_in_use() if pid == provider.id}
        gone = []
        for ref in provider.refs():
            if ref != provider.current_ref() and ref not in in_use and retire(ref):
                gone.append(ref)
        return gone


# ---------------------------------------------------------------------- provider

def test_provider(kind: str, config: dict[str, Any], secrets: dict[str, Any]) -> dict[str, Any]:
    """Real wrap/unwrap round trip of a throwaway key against the described provider; nothing is saved. {ok, detail, latency_ms}."""
    try:
        return provider_config.build(kind, config, secrets).health()
    except KeyringError as e:
        return {"ok": False, "detail": str(e), "latency_ms": 0}


def switch_provider(kind: str, config: dict[str, Any], secrets: dict[str, Any]) -> dict[str, Any]:
    """Move every wrapped key to another provider (see the module docstring). Returns {changed, rewrapped}; the same configuration again changes nothing, and
    repeating an interrupted switch finishes it."""
    with provider_config.exclusive():
        current = provider_config.current()
        active_entry = current.doc["active"]
        same_as_active = (active_entry["kind"] == kind and active_entry.get("config", {}) == config and provider_config.secrets_of(active_entry) == secrets)
        if same_as_active and current.pending is None:
            return {"changed": False, "rewrapped": 0}
        candidate = provider_config.build(kind, config, secrets)
        probe = candidate.health()
        if not probe["ok"]:
            raise KeyringError(f"The new key provider failed its test: {probe['detail']}", status=400, code="provider_test_failed")
        if same_as_active:  # an earlier switch away from this provider was interrupted; abandon it
            provider_config.save(active_entry, None)
            return {"changed": False, "rewrapped": 0}
        new_entry = provider_config.entry(kind, config, secrets)
        provider_config.save(active_entry, new_entry)  # both usable from here; the old one stays the active provider
        rings = _all_keyrings()
        rewrapped = sum(r.rewrap(candidate, force=True) for r in rings)
        provider_config.save(new_entry, None)
        for r in rings:
            r.drop_caches()
    return {"changed": True, "rewrapped": rewrapped}


# ---------------------------------------------------------------------- erase

def erase_subject(user_id: str, actor: str) -> dict[str, bool]:
    """Crypto-erase one user's content in the active environment: {erased, already}. Idempotent."""
    from app.aiprotect.envelope import user_subject
    return keyring.active().erase_subject(user_subject(user_id), actor)


# ---------------------------------------------------------------------- recovery bundle

def _bundle_key(passphrase: str, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P).derive(passphrase.encode())


def _check_passphrase(passphrase: str) -> None:
    if not isinstance(passphrase, str) or not MIN_PASSPHRASE_CHARS <= len(passphrase) <= MAX_PASSPHRASE_CHARS:
        raise KeyringError(f"The passphrase must have {MIN_PASSPHRASE_CHARS} to {MAX_PASSPHRASE_CHARS} characters", status=400, code="invalid_passphrase")


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def export_recovery_bundle(passphrase: str) -> str:
    """The data keys, the search key and the subject salts (and erasure tombstones) of this environment, sealed with a key derived from `passphrase` (scrypt +
    AES-256-GCM). With the bundle and a backup of the environment, the content can be read on another install. The bundle holds every key in the clear
    inside that encryption: store it offline. Erasure does not reach copies of a bundle made earlier."""
    _check_passphrase(passphrase)
    kr = keyring.active()
    kr.ensure_keys()
    material = kr.export_material()
    material.update(format=1, exported_at=now_iso())
    salt, nonce = os.urandom(SCRYPT_SALT_BYTES), os.urandom(NONCE_BYTES)
    sealed = AESGCM(_bundle_key(passphrase, salt)).encrypt(nonce, json.dumps(material, separators=(",", ":")).encode(), BUNDLE_AAD)
    return f"{BUNDLE_PREFIX}{_b64u(salt)}.{_b64u(nonce + sealed)}"


def import_recovery_bundle(bundle: str, passphrase: str, *, replace: bool = False) -> dict[str, Any]:
    """Load a bundle into this environment's keyring. Idempotent: importing the same bundle again adds nothing ({already: true}). Refused (409) when this
    keyring already holds keys that differ from the bundle's or that the bundle lacks; `replace` overrides that only while no store holds sealed content."""
    _check_passphrase(passphrase)
    if not isinstance(bundle, str) or not bundle.startswith(BUNDLE_PREFIX) or len(bundle) > BUNDLE_MAX_BYTES:
        raise KeyringError("This is not a recovery bundle", status=400, code="invalid_bundle")
    try:
        salt_text, blob_text = bundle[len(BUNDLE_PREFIX):].split(".", 1)
        salt, blob = _unb64u(salt_text), _unb64u(blob_text)
        material = json.loads(AESGCM(_bundle_key(passphrase, salt)).decrypt(blob[:NONCE_BYTES], blob[NONCE_BYTES:], BUNDLE_AAD))
        if material.get("format") != 1:
            raise ValueError("format")
        material["data_keys"], material["search_keys"], material["subjects"]  # noqa: B018 - shape check
    except (InvalidTag, ValueError, KeyError, TypeError):
        raise KeyringError("The passphrase is wrong or the bundle is damaged", status=400, code="invalid_bundle") from None
    from app.aiprotect import migrate
    with provider_config.exclusive():
        if replace:
            for t in migrate.targets():
                if t.count()[0]:
                    raise KeyringError(f"{t.label} already holds sealed content; the existing keys cannot be replaced", status=409, code="key_set_conflict")
        added = keyring.active().import_material(material, replace=replace)
    return {"added": added, "already": not any(added.values()), "workspace": material.get("workspace")}
