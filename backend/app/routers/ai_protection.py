# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""AI data protection: status, settings, key rotation, key provider, crypto-erase of a person, recovery bundle. Migration, verifier and legal access are in
ai_protection_access.py (same prefix).

Authorization: every route needs `ai.governance.manage`; status and rotation state are also readable with `ai.activity.read`. Nothing here returns content, key
material or a provider secret (secret fields are write-only, shown as {set: true}), and no secret, passphrase or bundle is ever written to the audit log.
Destructive or key-handling actions need `confirm` equal to the action name (erase: the person's username, or the user id when the account no longer exists),
so a stray or replayed request cannot rotate, erase or move keys. Every write is idempotent: repeating it returns the same outcome (`already` / `created` say which).
"""
import time
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field

from app import aiprotect
from app.aiprotect import keyring, migrate, provider_config, rotation
from app.routers.settings import audit, require
from app.stores import settings as settings_store

router = APIRouter(prefix="/api/ai-protection", tags=["ai-protection"])
manage = require("ai.governance.manage")
read_status = require("ai.governance.manage", "ai.activity.read")

TARGET = "ai_protection"
HEALTH_TTL_SECONDS = 15.0  # the status page polls; a KMS round trip per poll would cost money and time
MAX_CONFIG_FIELDS = 40
MAX_SECRET_CHARS = 16384
CONFIRM_ROTATE_DATA, CONFIRM_ROTATE_MASTER, CONFIRM_PROVIDER = "rotate_data_key", "rotate_master_key", "change_provider"
CONFIRM_EXPORT, CONFIRM_IMPORT = "export_recovery_bundle", "import_recovery_bundle"

_health: tuple[int, float, dict[str, Any]] | None = None


def _confirm(given: str | None, expected: str) -> None:
    if given != expected:
        raise HTTPException(status_code=400, detail=f"Type {expected} in the confirm field to do this")


def _health_of(provider_set: provider_config.ProviderSet) -> dict[str, Any]:
    global _health
    now = time.monotonic()
    if _health is not None and _health[0] == id(provider_set) and now - _health[1] < HEALTH_TTL_SECONDS:
        return _health[2]
    result = provider_set.active.health()
    _health = (id(provider_set), now, result)
    return result


def _invalidate_health() -> None:
    global _health
    _health = None


def _row_counts() -> tuple[list[dict[str, Any]], dict[int, int] | None]:
    """Per store {name, label, sealed, plaintext} and sealed rows per data key version (None when no store can tell)."""
    stores, by_version, any_versions = [], {}, False
    for t in migrate.targets():
        sealed, plain = t.count()
        stores.append({"name": t.name, "label": t.label, "sealed": sealed, "plaintext": plain})
        if t.version_counts is not None:
            any_versions = True
            for v, n in t.version_counts().items():
                by_version[v] = by_version.get(v, 0) + n
    return stores, (by_version if any_versions else None)


# ---------------------------------------------------------------- status

@router.get("/status")
def status(_p: dict[str, Any] = Depends(read_status)):
    """Provider and its health, data key versions (state, rows per version when the stores report them), master key reference, search key, erased subjects,
    sealing switches and the state of the re-seal job."""
    kr = keyring.active()
    current = provider_config.current()
    stores, by_version = _row_counts()
    versions = [{**k, "rows": None if by_version is None else by_version.get(k["version"], 0)} for k in kr.data_keys_info()]
    search = kr.search_key_info()
    sealing = [k["version"] for k in versions if k["state"] == keyring.STATE_ACTIVE]
    return {
        "enabled": aiprotect.sealing_enabled(), "seal_query_history": aiprotect.seal_query_history(),
        "workspace": kr.workspace,
        "provider": {"kind": current.active.id, "label": current.active.label, "health": _health_of(current), "switching": current.pending is not None},
        "master_key_ref": current.active.current_ref(),
        "data_keys": versions, "current_version": max(sealing) if sealing else None,
        "search_key": {"present": search is not None, "key_ref": search["key_ref"] if search else None},
        "subjects": kr.subject_count(), "erased_subjects": kr.erased_count(),
        "stores": stores,
        "rotation": _rotation_state(kr),
    }


def _rotation_state(kr: keyring.Keyring) -> dict[str, Any]:
    info = kr.data_keys_info()
    active = [k["version"] for k in info if k["state"] == keyring.STATE_ACTIVE]
    provider = provider_config.active_provider()
    return {"data_key": {"current": max(active) if active else None, "in_flight": len(active) > 1, "last": kr.get_meta(rotation.DATA_ROTATION_META)},
            "master": {"key_ref": provider.current_ref(), "unwrapped_keys_on_older_master": kr.stale_count(provider), "last": kr.get_meta(rotation.MASTER_ROTATION_META)},
            "job": migrate.status()}


@router.get("/rotation")
def rotation_state(_p: dict[str, Any] = Depends(read_status)):
    """{data_key: {current, in_flight, last}, master: {key_ref, unwrapped_keys_on_older_master, last}, job: re-seal / migration job state}."""
    return _rotation_state(keyring.active())


# ---------------------------------------------------------------- settings

class SettingsBody(BaseModel):
    enabled: bool | None = None
    seal_ai_query_history: bool | None = None


@router.put("/settings")
def put_settings(body: SettingsBody, p: dict[str, Any] = Depends(manage)):
    """Switch sealing of new AI content and of AI query history. Already sealed content stays sealed. Repeating the same values changes nothing."""
    values: dict[str, Any] = {}
    if body.enabled is not None:
        values[aiprotect.ENABLED_SETTING] = body.enabled
    if body.seal_ai_query_history is not None:
        values[aiprotect.SEAL_QUERY_HISTORY_SETTING] = body.seal_ai_query_history
    try:
        _, changes = settings_store.update_settings(values)
    except settings_store.StoreError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    aiprotect.forget_settings()
    if changes:
        audit(p, "ai.protection.settings", TARGET, None, None, {k: v["to"] for k, v in changes.items()})
    return {"enabled": aiprotect.sealing_enabled(), "seal_query_history": aiprotect.seal_query_history(), "changed": bool(changes)}


# ---------------------------------------------------------------- rotation

class ConfirmBody(BaseModel):
    confirm: str = Field(max_length=40)


class MasterRotateBody(ConfirmBody):
    retire_old: bool = False


@router.post("/rotate/data-key")
def rotate_data_key(body: ConfirmBody, p: dict[str, Any] = Depends(manage), idempotency_key: str | None = Header(default=None, max_length=128)):
    """Create the next data key version (new content uses it at once) and start the re-seal job. While an earlier rotation is unfinished, or when repeated with
    the same Idempotency-Key header or within seconds, it returns that rotation instead of making another. {version, created, job}."""
    _confirm(body.confirm, CONFIRM_ROTATE_DATA)
    version, created = rotation.begin_data_key_rotation(idempotency_key)
    if created:
        audit(p, "ai.keys.rotate_data", TARGET, str(version), None, {"version": version})
    return {"version": version, "created": created, "job": migrate.status()}


@router.post("/rotate/master-key")
def rotate_master_key(body: MasterRotateBody, p: dict[str, Any] = Depends(manage), idempotency_key: str | None = Header(default=None, max_length=128)):
    """Rotate the provider's master key and re-wrap every data key and the search key under it in one transaction per keyring; content is not rewritten. With
    `retire_old` the master key versions nothing uses any more are dropped (local provider). {key_ref, rewrapped, already, retired}."""
    _confirm(body.confirm, CONFIRM_ROTATE_MASTER)
    result = rotation.rotate_master_key(idempotency_key)
    retired = rotation.retire_master_versions() if body.retire_old else []
    _invalidate_health()
    if not result["already"] or retired:
        audit(p, "ai.keys.rotate_master", TARGET, result["key_ref"], None, {"key_ref": result["key_ref"], "rewrapped": result["rewrapped"], "retired": retired})
    return {**result, "retired": retired}


# ---------------------------------------------------------------- provider

class ProviderBody(BaseModel):
    kind: str = Field(max_length=40)
    config: dict[str, Any] = Field(default_factory=dict, max_length=MAX_CONFIG_FIELDS)
    secrets: dict[str, str | None] = Field(default_factory=dict, max_length=MAX_CONFIG_FIELDS)


class ProviderChange(ProviderBody):
    confirm: str = Field(max_length=40)


def _effective(body: ProviderBody) -> tuple[dict[str, Any], dict[str, Any]]:
    """The flat configuration a request describes. Secret fields left out (or null) keep the stored value when the kind is unchanged; "" clears one."""
    names = provider_config.field_names(body.kind)
    config = {k: v for k, v in body.config.items() if k in names and not names[k]}
    stray = sorted(set(body.config) - set(config))
    if stray:
        raise HTTPException(status_code=422, detail=f"Not a setting of {body.kind}, or a secret sent as plain config: {', '.join(stray)}")
    current = provider_config.current().doc["active"]
    stored = provider_config.secrets_of(current) if current["kind"] == body.kind else {}
    secrets = {k: v for k, v in stored.items() if k in names}
    for k, v in body.secrets.items():
        if k not in names or not names[k]:
            raise HTTPException(status_code=422, detail=f"{k} is not a secret setting of {body.kind}")
        if v is None:
            continue
        if len(v) > MAX_SECRET_CHARS:
            raise HTTPException(status_code=422, detail=f"{k} is too long")
        if v == "":
            secrets.pop(k, None)
        else:
            secrets[k] = v
    return config, secrets


@router.get("/provider")
def get_provider(_p: dict[str, Any] = Depends(manage)):
    """{provider: {kind, config, secrets: {field: {set: true}}, switching}, health, kinds: [{kind, label, available, fields}]}. Secret values are never returned."""
    current = provider_config.current()
    return {"provider": provider_config.public_view(), "health": _health_of(current), "kinds": provider_config.kinds()}


@router.post("/provider/test")
def test_provider(body: ProviderBody, _p: dict[str, Any] = Depends(manage)):
    """A real wrap/unwrap round trip of a throwaway key against the described provider. Nothing is saved. {ok, detail, latency_ms}."""
    config, secrets = _effective(body)
    return rotation.test_provider(body.kind, config, secrets)


@router.put("/provider")
def put_provider(body: ProviderChange, p: dict[str, Any] = Depends(manage)):
    """Switch the key provider: after a successful test every data key and the search key are re-wrapped under it in one transaction per keyring; the old
    provider stays configured until that committed. Repeating the request changes nothing ({changed: false})."""
    _confirm(body.confirm, CONFIRM_PROVIDER)
    config, secrets = _effective(body)
    result = rotation.switch_provider(body.kind, config, secrets)
    _invalidate_health()
    if result["changed"]:
        audit(p, "ai.keys.provider_change", TARGET, body.kind, None, {"kind": body.kind, "rewrapped": result["rewrapped"]})
    return {**result, "provider": provider_config.public_view()}


# ---------------------------------------------------------------- erase

class EraseBody(BaseModel):
    user_id: str = Field(min_length=1, max_length=100)
    confirm: str = Field(max_length=200)


@router.post("/erase-user")
def erase_user(body: EraseBody, p: dict[str, Any] = Depends(manage)):
    """Crypto-erase one person's AI content in this workspace: their key salt is destroyed, so every chat, run and trace sealed for them becomes unreadable for
    everyone, permanently. `confirm` is the person's username (the user id when the account no longer exists). {erased, already}."""
    try:
        expected = settings_store.get_principal(body.user_id)["username"]
    except settings_store.NotFound:
        expected = body.user_id
    if body.confirm != expected:
        raise HTTPException(status_code=400, detail="Type the person's username in the confirm field to erase their AI content")
    result = rotation.erase_subject(body.user_id, p["username"])
    from app.diagnostics import store as diagnostics_store  # local: right to be forgotten covers diagnostics too (activity, UX trail, reports); it holds no AI content and uses no AI key

    diagnostics = diagnostics_store.erase_user(body.user_id)
    if not result["already"]:
        audit(p, "ai.keys.erase_user", "user", body.user_id, expected, {"user_id": body.user_id, "diagnostics_rows": sum(diagnostics.values())})
    return {**result, "diagnostics": diagnostics}


# ---------------------------------------------------------------- recovery bundle

class ExportBody(ConfirmBody):
    passphrase: str = Field(max_length=rotation.MAX_PASSPHRASE_CHARS)


class ImportBody(ExportBody):
    bundle: str = Field(max_length=rotation.BUNDLE_MAX_BYTES)
    replace: bool = False


@router.post("/export-recovery-bundle")
def export_bundle(body: ExportBody, response: Response, p: dict[str, Any] = Depends(manage)):
    """An encrypted file with this workspace's data keys, search key and subject salts, protected by the passphrase (at least
    rotation.MIN_PASSPHRASE_CHARS characters). Keep it offline: with a backup of the workspace it restores the content on another install."""
    _confirm(body.confirm, CONFIRM_EXPORT)
    bundle = rotation.export_recovery_bundle(body.passphrase)
    response.headers["Cache-Control"] = "no-store"
    audit(p, "ai.keys.export_bundle", TARGET, None, None, {"workspace": keyring.active().workspace})
    return {"bundle": bundle, "filename": f"lakehouse-ai-keys-{keyring.active().workspace}.bundle"}


@router.post("/import-recovery-bundle")
def import_bundle(body: ImportBody, p: dict[str, Any] = Depends(manage)):
    """Load a recovery bundle. Idempotent ({already: true} when nothing was new); refused with 409 when this workspace holds different keys."""
    _confirm(body.confirm, CONFIRM_IMPORT)
    result = rotation.import_recovery_bundle(body.bundle, body.passphrase, replace=body.replace)
    if not result["already"]:
        audit(p, "ai.keys.import_bundle", TARGET, None, None, {"added": result["added"], "replace": body.replace})
    return result
