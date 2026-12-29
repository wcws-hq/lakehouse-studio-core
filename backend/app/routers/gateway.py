# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app import pagination as pg
from app import workspace_settings
from app.ai import providers, routing
from app.ai.gateway import GatewayError, chat, embed, gateway, lifespan, master_key, ollama_status
from app.ai.governance.scope import ai_scope
from app.auth import config_view, rbac
from app.pagination_routes import bounded, paged
from app.routers.ml_permissions import require_visible
from app.routers.settings import admin, audit, current_principal, require
from app.stores import ai as store
from app.stores import vyx as vyx_store
from app.stores import ml as ml_store
from app.stores import settings as settings_store

router = APIRouter(prefix="/api/gateway", tags=["ai-gateway"], lifespan=lifespan)

_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}")
_PROVIDER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,39}")
_RESERVED_ALIASES = {routing.AUTO, "create", "routing"}  # "create" and "routing" are page paths under /ai-gateway
_KIND_LABEL = {providers.CHAT: "a chat model", providers.EMBEDDING: "an embedding model"}
_activity = require("admin.manage", "ai.activity.read")  # who may read the gateway's request logs and usage: they hold every person's prompts' metadata and spend


def _spec(kind: str) -> providers.Provider:
    spec = providers.BY_ID.get(kind)
    if spec is None:
        raise HTTPException(status_code=400, detail=f"Unknown provider type: {kind}")
    return spec


def _mask(p: dict[str, Any]) -> dict[str, Any]:
    spec = providers.BY_ID[p["kind"]]
    return {"id": p["id"], "name": p["name"], "kind": p["kind"], "kind_label": spec.label, "enabled": p["enabled"],
            "config": providers.effective_config(spec, p["config"]), "secrets": providers.mask_secrets(spec, p["secrets"]), "created_at": p["created_at"]}


def _routes_using(alias: str) -> list[dict[str, Any]]:
    """The workspace routes (Vyx, Playground...) whose steps include this endpoint, with the step it sits in."""
    out = []
    for purpose, spec in routing.PURPOSES.items():
        for i, step in enumerate(routing.configured_route(purpose)):
            if any(m["model"] == alias for m in step):
                out.append({"id": purpose, "label": spec["label"], "step": i})
    return out


def _model_out(m: dict[str, Any], tokens: dict[str, dict[str, Any]] | None = None, owner: str | None = None) -> dict[str, Any]:
    out = {k: v for k, v in m.items() if k not in ("input_cost_per_token", "output_cost_per_token")}
    per = lambda v: None if v is None else round(v * 1_000_000, 6)  # noqa: E731 - the UI edits cost per million tokens
    t = (tokens or {}).get(m["alias"], {})
    limits = m["rate_limits"]
    # Endpoints added before creators were recorded were all made by the workspace owner (the only user at the time).
    return {**out, "input_cost_per_million": per(m["input_cost_per_token"]), "output_cost_per_million": per(m["output_cost_per_token"]),
            "created_by": m["created_by"] or owner, "tokens_7d": t.get("tokens", 0), "requests_7d": t.get("requests", 0),
            "has_rate_limits": any(v for v in (limits.get("endpoint"), limits.get("default_user"), limits.get("users")) if v),
            "has_fallbacks": bool(m["fallbacks"] or m["num_retries"] or m["timeout_s"]), "routes": _routes_using(m["alias"]), "can_manage": True}


def _owner_name() -> str | None:
    try:
        return settings_store.owner()["username"]
    except settings_store.StoreError:
        return None


def _routing_view() -> dict[str, Any]:
    return {"purposes": [{"id": k, **v, "steps": routing.configured_route(k)} for k, v in routing.PURPOSES.items()]}


def _public_model(m: dict[str, Any], can_manage: bool) -> dict[str, Any]:
    """What someone who does not administer the gateway sees of an endpoint they may use: its name, kind, description and whether it can be used right now (the endpoint and
    its connection are both on), never the upstream model, costs, limits, fallbacks or who made it. `can_manage` tells the page whether they hold CAN_MANAGE on it."""
    return {"id": m["id"], "alias": m["alias"], "kind": m["kind"], "description": m["description"], "tags": m["tags"], "enabled": m["enabled"],
            "provider_enabled": m["provider_enabled"], "provider_name": m["provider_name"], "provider_kind": m["provider_kind"], "can_manage": can_manage}


def _overview(me: dict[str, Any]) -> dict[str, Any]:
    if not rbac.has_permission(me["id"], "admin.manage"):
        aliases = [m["alias"] for m in store.list_models()]
        ok = rbac.visible(me["id"], "gateway-endpoint", aliases, "CAN_VIEW")
        managed = rbac.visible(me["id"], "gateway-endpoint", aliases, "CAN_MANAGE")
        status = gateway.status()
        return {"gateway": {"state": status["state"], "base_url": status["base_url"]}, "ollama": {"running": False, "url": None, "models": []},
                "default_model": store.get_kv("default_model"), "me": me["username"], "providers": [], "models": [_public_model(m, m["alias"] in managed) for m in store.list_models() if m["alias"] in ok],
                "registry": providers.public_registry(), "routing": {"purposes": []}, "direct_access": workspace_settings.enabled(workspace_settings.DIRECT_ACCESS)}
    tokens, owner = store.model_tokens_7d(), _owner_name()
    return {
        "gateway": gateway.status(), "ollama": ollama_status(), "default_model": store.get_kv("default_model"), "me": me["username"],
        "providers": [_mask(p) for p in store.list_providers()], "models": [_model_out(m, tokens, owner) for m in store.list_models()],
        "registry": providers.public_registry(), "routing": _routing_view(), "direct_access": workspace_settings.enabled(workspace_settings.DIRECT_ACCESS),
    }


@router.get("/overview")
def overview(me: dict[str, Any] = Depends(current_principal)):
    """The gateway's page data. Administrators get everything; everyone else only the endpoints they may see, by name, and no connections, costs, limits or routes."""
    return _overview(me)


@router.get("/status")
def status(me: dict[str, Any] = Depends(current_principal)):
    """Administrators get the whole status. Everyone else gets the state and the address the code examples of the Playground show, not the process, port, folders or version."""
    return config_view.for_caller(me, "admin.manage", gateway.status(), keep=("state", "base_url"))


@router.post("/start")
def start(p: dict[str, Any] = Depends(current_principal)):
    gateway.start()
    audit(p, "gateway.start", "gateway", "litellm", "AI Gateway")
    return gateway.status()


@router.post("/stop")
def stop(p: dict[str, Any] = Depends(current_principal)):
    gateway.stop()
    audit(p, "gateway.stop", "gateway", "litellm", "AI Gateway")
    return gateway.status()


@router.post("/restart")
def restart(p: dict[str, Any] = Depends(current_principal)):
    gateway.restart()
    audit(p, "gateway.restart", "gateway", "litellm", "AI Gateway")
    return gateway.status()


def _scrubbed(text: str) -> str:
    """`text` with every stored provider secret replaced, for provider messages that are shown to users."""
    for p in store.list_providers():
        for value in p["secrets"].values():
            if len(value) > 5:
                text = text.replace(value, "***")
    return text


@router.get("/health")
async def health(_: dict[str, Any] = Depends(admin)):
    """LiteLLM's own /health: pings every configured model with a minimal request."""
    st = gateway.status()
    if st["state"] != "running":
        raise HTTPException(status_code=409, detail="The gateway is not running")
    t0 = time.perf_counter()
    async with httpx.AsyncClient(timeout=120) as client:
        try:
            r = await client.get(f"http://{st['host']}:{st['port']}/health", headers={"Authorization": f"Bearer {master_key()}"})
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"Health check failed: {e}")
    if r.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"Health check failed: {r.status_code} {_scrubbed(r.text[:300])}")
    data = r.json()
    # Only what the page shows leaves here: LiteLLM's entries carry the whole parameter set of each model, and upstream errors can echo a key.
    return {"healthy": [{"model": e.get("model"), "api_base": e.get("api_base")} for e in data.get("healthy_endpoints", [])],
            "unhealthy": [{"model": e.get("model"), "api_base": e.get("api_base"), "error": _scrubbed(str(e.get("error") or ""))} for e in data.get("unhealthy_endpoints", [])],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000)}


# ---------- connections ----------

class ProviderIn(BaseModel):
    kind: str
    name: str | None = None
    values: dict[str, Any] = {}


class ProviderPatch(BaseModel):
    name: str | None = None
    values: dict[str, Any] | None = None
    enabled: bool | None = None


def _check_name(name: str, own_id: str | None = None) -> str:
    name = name.strip()
    if not _PROVIDER_NAME.fullmatch(name):
        raise HTTPException(status_code=400, detail="Name may use letters, digits, spaces, dot, dash, underscore and parentheses")
    if any(x["name"].lower() == name.lower() and x["id"] != own_id for x in store.list_providers()):
        raise HTTPException(status_code=409, detail=f"A connection named '{name}' already exists. Give this one a different name.")
    return name


def _values(spec: providers.Provider, values: dict[str, Any], current: dict[str, str] | None = None) -> tuple[dict[str, Any], dict[str, str]]:
    try:
        return providers.split_values(spec, values, current)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/providers", status_code=201)
def add_provider(body: ProviderIn, p: dict[str, Any] = Depends(current_principal)):
    spec = _spec(body.kind)
    config, secrets = _values(spec, body.values)
    name = _check_name(body.name or spec.label)
    row = store.create_provider(name=name, kind=body.kind, config=config, secrets=secrets)
    audit(p, "gateway.provider.create", "ai_provider", row["id"], name, {"kind": body.kind})
    return _mask(row)


@router.patch("/providers/{provider_id}")
def edit_provider(provider_id: str, body: ProviderPatch, p: dict[str, Any] = Depends(current_principal)):
    cur = store.get_provider(provider_id)
    if cur is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    spec = providers.BY_ID[cur["kind"]]
    config, secrets = _values(spec, body.values, cur["secrets"]) if body.values is not None else (None, None)
    name = _check_name(body.name, provider_id) if body.name is not None else None
    row = store.update_provider(provider_id, name=name, config=config, secrets=secrets, enabled=body.enabled)
    gateway.apply_config()
    changed = sorted(k for k, v in (("name", name), ("values", config), ("enabled", body.enabled)) if v is not None)
    audit(p, "gateway.provider.update", "ai_provider", provider_id, row["name"] if row else None, {"fields": changed})
    return _mask(row)  # type: ignore[arg-type]


@router.delete("/providers/{provider_id}")
def remove_provider(provider_id: str, p: dict[str, Any] = Depends(current_principal)):
    cur = store.get_provider(provider_id)
    if cur is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    for m in store.list_models():
        if m["provider_id"] == provider_id:
            store.drop_alias_refs(m["alias"])
            vyx_store.rename_model(m["alias"], None)
            ml_store.delete_acl("gateway-endpoint", m["alias"])
    store.delete_provider(provider_id)
    gateway.apply_config()
    audit(p, "gateway.provider.delete", "ai_provider", provider_id, cur["name"])
    return {"deleted": provider_id}


class TestIn(BaseModel):
    provider_id: str | None = None  # an existing connection whose stored secrets fill blank fields
    kind: str | None = None
    values: dict[str, Any] = {}
    model: str | None = None  # a model id or deployment name: runs one real completion or embedding instead of listing models
    model_kind: str = providers.CHAT


@router.post("/providers/test")
def test_provider(body: TestIn):
    """Test unsaved form values (or an edited connection) against the real provider. Nothing is stored."""
    cur = store.get_provider(body.provider_id) if body.provider_id else None
    if body.provider_id and cur is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    if body.model_kind not in (providers.CHAT, providers.EMBEDDING):
        raise HTTPException(status_code=400, detail="Model type must be chat or embedding")
    spec = _spec(cur["kind"] if cur else body.kind or "")
    config, secrets = _values(spec, body.values, cur["secrets"] if cur else None)
    draft = {"kind": spec.id, "config": config, "secrets": secrets}
    model = {"upstream": body.model.strip(), "kind": body.model_kind} if body.model and body.model.strip() else None
    return providers.test_connection(draft, model)


@router.get("/providers/{provider_id}/available-models", **bounded("the provider's own live model catalogue (hundreds at most, capped by the provider's list call), admin only, nothing stored here"))
def available_models(provider_id: str, _: dict[str, Any] = Depends(admin)):
    """Ask the provider which models it offers (its list endpoint, or a curated list where it has none)."""
    prov = store.get_provider(provider_id)
    if prov is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    spec = providers.BY_ID[prov["kind"]]
    if spec.manual_models:
        return {"models": [], "manual": True, "note": spec.test_hint}
    try:
        found = providers.discover(prov)
    except Exception as e:  # noqa: BLE001 - mapped to the provider's own cause for the user
        err = providers.describe_error(e, prov["secrets"])
        raise HTTPException(status_code=502, detail=err["message"])
    return {"models": found, "manual": False, "note": spec.test_hint if any(m["source"] == "curated" for m in found) else None}


# ---------- models ----------

class ModelIn(BaseModel):
    provider_id: str
    upstream: str = Field(min_length=1)
    alias: str | None = None
    kind: str = providers.CHAT
    base_model: str | None = None
    input_cost_per_million: float | None = Field(None, ge=0)
    output_cost_per_million: float | None = Field(None, ge=0)


class ModelPatch(BaseModel):
    alias: str | None = None
    enabled: bool | None = None
    description: str | None = Field(None, max_length=500)
    tags: dict[str, str] | None = None
    base_model: str | None = None
    input_cost_per_million: float | None = Field(None, ge=0)
    output_cost_per_million: float | None = Field(None, ge=0)


def _per_token(v: float | None) -> float | None:
    return None if v is None else v / 1_000_000


def _check_alias(alias: str, own_id: str | None = None) -> str:
    if not _ALIAS.fullmatch(alias) or alias in _RESERVED_ALIASES:
        raise HTTPException(status_code=400, detail="Name may use letters, digits and . _ : / - and must not start with a symbol (the names auto, create and routing are reserved)")
    if any(m["alias"] == alias and m["id"] != own_id for m in store.list_models()):
        raise HTTPException(status_code=409, detail=f"A model named '{alias}' already exists")
    return alias


def _add_model(body: ModelIn, created_by: str) -> dict[str, Any]:
    if store.get_provider(body.provider_id) is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    if body.kind not in (providers.CHAT, providers.EMBEDDING):
        raise HTTPException(status_code=400, detail="Model type must be chat or embedding")
    upstream = body.upstream.strip()
    alias = _check_alias((body.alias or upstream).strip())
    row = store.create_model(alias=alias, provider_id=body.provider_id, upstream=upstream, kind=body.kind, base_model=(body.base_model or "").strip() or None,
                             input_cost_per_token=_per_token(body.input_cost_per_million), output_cost_per_token=_per_token(body.output_cost_per_million),
                             created_by=created_by)
    ml_store.set_owner("gateway-endpoint", alias, created_by)
    return row


@router.post("/models", status_code=201)
def add_model(body: ModelIn, p: dict[str, Any] = Depends(current_principal)):
    row = _add_model(body, p["username"])
    gateway.apply_config()
    audit(p, "gateway.model.create", "ai_model", row["id"], row["alias"], {"upstream": row["upstream"], "provider": row["provider_name"]})
    return _model_out(row)


class BulkIn(BaseModel):
    models: list[ModelIn] = Field(min_length=1, max_length=200)


@router.post("/models/bulk", status_code=201)
def add_models(body: BulkIn, p: dict[str, Any] = Depends(current_principal)):
    """Add several discovered models in one go. Ones whose alias is taken are skipped and reported."""
    added, skipped = [], []
    for m in body.models:
        try:
            added.append(_add_model(m, p["username"]))
        except HTTPException as e:
            if e.status_code != 409:
                raise
            skipped.append(m.alias or m.upstream)
    if added:
        gateway.apply_config()
        audit(p, "gateway.model.create", "ai_model", None, ", ".join(m["alias"] for m in added), {"count": len(added)})
    return {"added": [_model_out(m, owner=_owner_name()) for m in added], "skipped": skipped}


@router.patch("/models/{model_id}")
def edit_model(model_id: str, body: ModelPatch, p: dict[str, Any] = Depends(current_principal)):
    cur = store.get_model(model_id)
    if cur is None:
        raise HTTPException(status_code=404, detail="Model not found")
    require_visible(p, "gateway-endpoint", cur["alias"], "CAN_MANAGE", "Model not found")
    sent = body.model_fields_set
    fields: dict[str, Any] = {}
    if body.alias is not None and body.alias.strip() != cur["alias"]:
        fields["alias"] = _check_alias(body.alias.strip(), model_id)
    if body.enabled is not None:
        fields["enabled"] = body.enabled
    if "description" in sent:
        fields["description"] = (body.description or "").strip() or None
    if "tags" in sent:
        tags = {k.strip(): v.strip() for k, v in (body.tags or {}).items()}
        if any(not k or len(k) > 60 or len(v) > 120 for k, v in tags.items()):
            raise HTTPException(status_code=400, detail="Tag keys must be 1 to 60 characters and values at most 120")
        fields["tags"] = tags
    if "base_model" in sent:
        fields["base_model"] = (body.base_model or "").strip() or None
    if "input_cost_per_million" in sent:
        fields["input_cost_per_token"] = _per_token(body.input_cost_per_million)
    if "output_cost_per_million" in sent:
        fields["output_cost_per_token"] = _per_token(body.output_cost_per_million)
    row = store.update_model(model_id, fields)
    if "alias" in fields:
        store.rename_alias_refs(cur["alias"], fields["alias"])
        vyx_store.rename_model(cur["alias"], fields["alias"])
        ml_store.rename_acl("gateway-endpoint", cur["alias"], fields["alias"])
    if fields.keys() - {"description", "tags"}:
        gateway.apply_config()
    audit(p, "gateway.model.update", "ai_model", model_id, (row or cur)["alias"], {"fields": sorted(fields)})
    return _model_out(row, owner=_owner_name())  # type: ignore[arg-type]


class OllamaAdd(BaseModel):
    names: list[str] = Field(min_length=1)


@router.post("/models/ollama", status_code=201)
def add_ollama_models(body: OllamaAdd, p: dict[str, Any] = Depends(current_principal)):
    st = ollama_status()
    if not st["running"]:
        raise HTTPException(status_code=409, detail=f"Ollama is not reachable at {st['url']}. Start it with: ollama serve")
    pulled = {m["name"]: m for m in st["models"]}
    missing = [n for n in body.names if n not in pulled]
    if missing:
        raise HTTPException(status_code=400, detail=f"Not pulled in Ollama: {', '.join(missing)}. Run: ollama pull {missing[0]}")
    spec = providers.BY_ID["ollama"]
    connections = store.list_providers()
    prov = next((x for x in connections if x["kind"] == "ollama" and providers.effective_config(spec, x["config"]).get("api_base") == st["url"]), None)
    if prov is None:
        taken = {x["name"].lower() for x in connections}
        prov = store.create_provider(name="Ollama" if "ollama" not in taken else "Ollama (local)", kind="ollama", config={}, secrets={})
    existing = {m["alias"] for m in store.list_models()}
    added = [_add_model(ModelIn(provider_id=prov["id"], upstream=n, kind=providers.EMBEDDING if pulled[n]["embedding_only"] else providers.CHAT), p["username"])
             for n in dict.fromkeys(body.names) if n not in existing]
    if added:
        gateway.apply_config()
        audit(p, "gateway.model.create", "ai_model", None, ", ".join(m["alias"] for m in added), {"provider": "Ollama"})
    return {"added": [_model_out(m, owner=_owner_name()) for m in added], "provider": _mask(prov)}


@router.delete("/models/{model_id}")
def remove_model(model_id: str, p: dict[str, Any] = Depends(current_principal)):
    row = store.get_model(model_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Model not found")
    require_visible(p, "gateway-endpoint", row["alias"], "CAN_MANAGE", "Model not found")
    store.delete_model(model_id)
    store.drop_alias_refs(row["alias"])
    vyx_store.rename_model(row["alias"], None)
    ml_store.delete_acl("gateway-endpoint", row["alias"])
    gateway.apply_config()
    audit(p, "gateway.model.delete", "ai_model", model_id, row["alias"])
    return {"deleted": model_id}


class DefaultIn(BaseModel):
    alias: str


@router.put("/default-model")
def set_default(body: DefaultIn, p: dict[str, Any] = Depends(current_principal)):
    if not any(m["alias"] == body.alias and m["kind"] == providers.CHAT for m in store.list_models()):
        raise HTTPException(status_code=404, detail="Chat model not found")
    store.set_kv("default_model", body.alias)
    audit(p, "gateway.default_model", "ai_model", None, body.alias)
    return {"default_model": body.alias}


@router.post("/models/{model_id}/test")
async def test_model(model_id: str, p: dict[str, Any] = Depends(current_principal)):
    """One real call through the running proxy, which is exactly the path the app's features take. It spends the connection's credentials, so it needs CAN_MANAGE."""
    row = store.get_model(model_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Model not found")
    require_visible(p, "gateway-endpoint", row["alias"], "CAN_MANAGE", "Model not found")
    if not row["enabled"] or not row["provider_enabled"]:
        return {"ok": False, "error": "This model or its connection is disabled", "latency_ms": 0}
    t0 = time.perf_counter()
    with ai_scope(endpoint=row["alias"]):  # the endpoint's own AI governance policy applies to the test call
        try:
            if row["kind"] == providers.EMBEDDING:
                out = await embed("embeddings", ["ping"], model=row["alias"], source="gateway-test", timeout=120)
                return {"ok": True, "reply": f"{len(out['vectors'][0])} dimensions", "latency_ms": out["latency_ms"], "usage": out["usage"]}
            out = await chat("playground", [{"role": "user", "content": "Reply with the single word OK."}], model=row["alias"], temperature=0, max_tokens=16,
                             source="gateway-test", timeout=120)
        except GatewayError as e:
            return {"ok": False, "error": str(e), "latency_ms": round((time.perf_counter() - t0) * 1000)}
    return {"ok": True, "reply": out["content"], "latency_ms": out["latency_ms"], "usage": out["usage"]}


# ---------- one endpoint ----------

def _model_or_404(model_id: str) -> dict[str, Any]:
    row = store.get_model(model_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Model not found")
    return row


class Limit(BaseModel):
    rpm: int | None = Field(None, ge=1, le=10_000_000)
    tpm: int | None = Field(None, ge=1, le=10_000_000_000)


class RateLimitsIn(BaseModel):
    endpoint: Limit = Limit()
    default_user: Limit = Limit()
    users: dict[str, Limit] = {}


def _limit(l: Limit) -> dict[str, int]:
    return {k: v for k, v in (("rpm", l.rpm), ("tpm", l.tpm)) if v}


def _limits_view(row: dict[str, Any]) -> dict[str, Any]:
    """The limits the gateway enforces for this endpoint and how much of each is used in the current minute."""
    limits = row["rate_limits"]
    endpoint = store.window_usage(model=row["alias"])
    users = {name: store.window_usage(model=row["alias"], owner=name) for name in (limits.get("users") or {})}
    return {"limits": {"endpoint": limits.get("endpoint") or {}, "default_user": limits.get("default_user") or {}, "users": limits.get("users") or {}},
            "usage": {"endpoint": endpoint, "users": users},
            "keys": [{"id": k["id"], "name": k["name"], "owner": k["owner"], "rpm_limit": k["rpm_limit"], "tpm_limit": k["tpm_limit"],
                      "usage": store.window_usage(key_id=k["id"], model=row["alias"])}
                     for k in store.list_virtual_keys() if not k["revoked_at"] and (not k["models"] or row["alias"] in k["models"])]}


@router.get("/models/{model_id}/rate-limits")
def get_rate_limits(model_id: str, p: dict[str, Any] = Depends(current_principal)):
    """Limits and per-person and per-key usage of an endpoint: its managers and administrators only (it names the people who call it)."""
    row = _model_or_404(model_id)
    require_visible(p, "gateway-endpoint", row["alias"], "CAN_MANAGE", "Model not found")
    return _limits_view(row)


@router.put("/models/{model_id}/rate-limits")
def put_rate_limits(model_id: str, body: RateLimitsIn, p: dict[str, Any] = Depends(current_principal)):
    row = _model_or_404(model_id)
    require_visible(p, "gateway-endpoint", row["alias"], "CAN_MANAGE", "Model not found")
    known = {u["username"] for u in settings_store.list_principals("user") if u["active"]}
    unknown = sorted(set(body.users) - known)
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown user: {', '.join(unknown)}")
    limits = {"endpoint": _limit(body.endpoint), "default_user": _limit(body.default_user),
              "users": {u: _limit(l) for u, l in body.users.items() if _limit(l)}}
    store.update_model(model_id, {"rate_limits": {k: v for k, v in limits.items() if v}})  # enforced by the proxy hooks per request: no restart
    audit(p, "gateway.model.rate_limits", "ai_model", model_id, row["alias"], limits)
    return _limits_view(_model_or_404(model_id))


class RouteConfigIn(BaseModel):
    fallbacks: list[str] = Field([], max_length=5)
    num_retries: int = Field(0, ge=0, le=5)
    timeout_s: float | None = Field(None, ge=1, le=600)


@router.put("/models/{model_id}/route-config")
def put_route_config(model_id: str, body: RouteConfigIn, p: dict[str, Any] = Depends(current_principal)):
    """Retries, timeout and the fallback chain the proxy applies to calls for this endpoint, whoever makes them."""
    row = _model_or_404(model_id)
    require_visible(p, "gateway-endpoint", row["alias"], "CAN_MANAGE", "Model not found")
    by_alias = {m["alias"]: m for m in store.list_models()}
    if len(set(body.fallbacks)) != len(body.fallbacks):
        raise HTTPException(status_code=400, detail="A fallback appears twice")
    for alias in body.fallbacks:
        other = by_alias.get(alias)
        if other is None or alias == row["alias"]:
            raise HTTPException(status_code=400, detail=f"'{alias}' cannot be a fallback of {row['alias']}")
        if other["kind"] != row["kind"]:
            raise HTTPException(status_code=400, detail=f"'{alias}' is {_KIND_LABEL[other['kind']]} and {row['alias']} is {_KIND_LABEL[row['kind']]}, so it cannot be a fallback")
    out = store.update_model(model_id, {"fallbacks": body.fallbacks, "num_retries": body.num_retries, "timeout_s": body.timeout_s})
    gateway.apply_config()
    audit(p, "gateway.model.route_config", "ai_model", model_id, row["alias"], body.model_dump())
    return _model_out(out, owner=_owner_name())  # type: ignore[arg-type]


_RANGES = {"1h": (1, 30), "6h": (6, 36), "24h": (24, 48), "7d": (168, 56), "30d": (720, 60)}


@router.get("/models/{model_id}/metrics")
def model_metrics(model_id: str, range: str = "24h", p: dict[str, Any] = Depends(current_principal)):
    row = _model_or_404(model_id)
    require_visible(p, "gateway-endpoint", row["alias"], "CAN_MANAGE", "Model not found")
    if range not in _RANGES:
        raise HTTPException(status_code=400, detail=f"range must be one of {', '.join(_RANGES)}")
    hours, buckets = _RANGES[range]
    return {**store.endpoint_metrics(row["alias"], hours, buckets), "range": range}


class QueryIn(BaseModel):
    messages: list[dict[str, str]] = Field([], max_length=50)  # chat endpoints
    input: str | None = None  # embedding endpoints
    max_tokens: int | None = Field(None, ge=1, le=8192)


@router.post("/models/{model_id}/query")
async def query_model(model_id: str, body: QueryIn, p: dict[str, Any] = Depends(current_principal)):
    """The Query dialog on an endpoint page: one real call through the proxy, answered in full."""
    row = _model_or_404(model_id)
    require_visible(p, "gateway-endpoint", row["alias"], "CAN_QUERY", "Model not found")
    if not row["enabled"] or not row["provider_enabled"]:
        raise HTTPException(status_code=409, detail="This endpoint or its connection is disabled")
    with ai_scope(endpoint=row["alias"]):  # the endpoint's own AI governance policy applies to the query
        try:
            if row["kind"] == providers.EMBEDDING:
                if not body.input or not body.input.strip():
                    raise HTTPException(status_code=400, detail="Enter some text to embed")
                out = await embed("embeddings", [body.input], model=row["alias"], source="gateway-ui", timeout=120)
                vector = out["vectors"][0]
                return {"kind": "embedding", "dimensions": len(vector), "preview": vector[:8], "latency_ms": out["latency_ms"], "usage": out["usage"]}
            if not body.messages or any(m.get("role") not in ("system", "user", "assistant") or not m.get("content") for m in body.messages):
                raise HTTPException(status_code=400, detail="Send at least one message with a role (system, user or assistant) and content")
            out = await chat("playground", body.messages, model=row["alias"], temperature=None, max_tokens=body.max_tokens, source="gateway-ui", timeout=300)
        except GatewayError as e:
            raise HTTPException(status_code=502, detail=str(e)) from e
    return {"kind": "chat", "content": out["content"], "latency_ms": out["latency_ms"], "usage": out["usage"]}


# ---------- routing ----------

class RouteIn(BaseModel):
    steps: list[list[dict[str, Any]]]


@router.put("/routing/{purpose}")
def set_route(purpose: str, body: RouteIn, p: dict[str, Any] = Depends(current_principal)):
    try:
        steps = routing.validate_steps(purpose, body.steps)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    table = store.get_routing()
    if steps:
        table[purpose] = {"steps": steps}
    else:
        table.pop(purpose, None)
    store.set_routing(table)
    audit(p, "gateway.route.update", "ai_route", purpose, routing.PURPOSES[purpose]["label"], {"models": [m["model"] for s in steps for m in s]})
    return {"id": purpose, **routing.PURPOSES[purpose], "steps": steps}


@router.post("/routing/{purpose}/test")
async def test_route(purpose: str):
    """Run the route for real. The answer says which model replied and which earlier entries failed and why."""
    if purpose not in routing.PURPOSES:
        raise HTTPException(status_code=404, detail="Unknown purpose")
    t0 = time.perf_counter()
    try:
        if routing.PURPOSES[purpose]["kind"] == providers.EMBEDDING:
            out = await embed(purpose, ["route test"], source="route-test", timeout=120)
            return {"ok": True, "model": out["model"], "via": out["source"], "reply": f"{len(out['vectors'][0])} dimensions", "failed": out["failed"], "latency_ms": out["latency_ms"]}
        out = await chat(purpose, [{"role": "user", "content": "Reply with the single word OK."}], temperature=0, max_tokens=16, source="route-test", timeout=120)
    except GatewayError as e:
        return {"ok": False, "error": str(e), "failed": e.failed, "latency_ms": round((time.perf_counter() - t0) * 1000)}
    return {"ok": True, "model": out["model"], "via": out["source"], "reply": out["content"], "failed": out["failed"], "latency_ms": out["latency_ms"]}


# ---------- virtual keys ----------

class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    user: str | None = Field(None, max_length=80)  # username of the person the key acts for; defaults to the caller
    models: list[str] = []
    max_budget: float | None = Field(None, gt=0)
    rpm_limit: int | None = Field(None, ge=1)
    tpm_limit: int | None = Field(None, ge=1)
    expires_in_days: int | None = Field(None, ge=1, le=3650)


class KeyPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=80)
    models: list[str] | None = None
    max_budget: float | None = Field(None, gt=0)
    rpm_limit: int | None = Field(None, ge=1)
    tpm_limit: int | None = Field(None, ge=1)
    clear_budget: bool = False
    clear_rpm: bool = False
    clear_tpm: bool = False


def _check_models(models: list[str]) -> None:
    known = {m["alias"] for m in store.list_models()}
    bad = [m for m in models if m not in known]
    if bad:
        raise HTTPException(status_code=400, detail=f"Unknown model: {', '.join(bad)}")


@router.get("/keys", **paged("items", ident=("id",)))
def list_keys(_: dict[str, Any] = Depends(admin)):
    return {"items": sorted(store.list_virtual_keys(), key=lambda k: (k["created_at"], k["id"]), reverse=True), "base_url": gateway.status()["base_url"]}


@router.post("/keys", status_code=201)
def create_key(body: KeyIn, p: dict[str, Any] = Depends(current_principal)):
    workspace_settings.require_enabled(workspace_settings.DIRECT_ACCESS)
    _check_models(body.models)
    username = (body.user or "").strip() or p["username"]
    owner = next((u for u in settings_store.list_principals("user") if u["username"] == username and u["active"]), None)
    if owner is None:
        raise HTTPException(status_code=400, detail=f"Unknown user: {username}")
    expires = (datetime.now(timezone.utc) + timedelta(days=body.expires_in_days)).isoformat(timespec="seconds") if body.expires_in_days else None
    row, key = store.create_virtual_key(name=body.name.strip(), owner=username, models=body.models, max_budget=body.max_budget,
                                        rpm_limit=body.rpm_limit, tpm_limit=body.tpm_limit, expires_at=expires, principal_id=owner["id"])
    audit(p, "gateway.key.create", "ai_key", row["id"], row["name"],
          {"user": row["owner"], "max_budget": body.max_budget, "rpm_limit": body.rpm_limit, "tpm_limit": body.tpm_limit})
    return {**row, "key": key}


@router.patch("/keys/{key_id}")
def edit_key(key_id: str, body: KeyPatch, p: dict[str, Any] = Depends(current_principal)):
    fields: dict[str, Any] = {}
    if body.name is not None:
        fields["name"] = body.name.strip()
    if body.models is not None:
        _check_models(body.models)
        fields["models"] = body.models
    if body.max_budget is not None or body.clear_budget:
        fields["max_budget"] = None if body.clear_budget else body.max_budget
    if body.rpm_limit is not None or body.clear_rpm:
        fields["rpm_limit"] = None if body.clear_rpm else body.rpm_limit
    if body.tpm_limit is not None or body.clear_tpm:
        fields["tpm_limit"] = None if body.clear_tpm else body.tpm_limit
    row = store.update_virtual_key(key_id, fields)
    if row is None:
        raise HTTPException(status_code=404, detail="Key not found")
    audit(p, "gateway.key.update", "ai_key", key_id, row["name"], {"fields": sorted(fields)})
    return row


class RotateIn(BaseModel):
    expires_in_days: int | None = Field(None, ge=1, le=3650)  # blank keeps the current expiry


@router.post("/keys/{key_id}/rotate")
def rotate_key(key_id: str, body: RotateIn, p: dict[str, Any] = Depends(current_principal)):
    """Issue a new secret for a key. Its name, user, models, budget, limits and history stay; the old secret stops working at once."""
    workspace_settings.require_enabled(workspace_settings.DIRECT_ACCESS)
    row = store.get_virtual_key(key_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Key not found")
    if row["revoked_at"]:
        raise HTTPException(status_code=409, detail="This key is revoked. Create a new key instead.")
    expires = (datetime.now(timezone.utc) + timedelta(days=body.expires_in_days)).isoformat(timespec="seconds") if body.expires_in_days else row["expires_at"]
    if expires and datetime.fromisoformat(expires) < datetime.now(timezone.utc):
        raise HTTPException(status_code=400, detail="This key has expired. Choose how many days the rotated key stays valid.")
    rotated = store.rotate_virtual_key(key_id, expires)
    if rotated is None:
        raise HTTPException(status_code=409, detail="This key is revoked. Create a new key instead.")
    out, key = rotated
    audit(p, "gateway.key.rotate", "ai_key", key_id, row["name"])
    return {**out, "key": key}


@router.delete("/keys/{key_id}")
def revoke_key(key_id: str, p: dict[str, Any] = Depends(current_principal)):
    row = store.get_virtual_key(key_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Key not found")
    store.revoke_virtual_key(key_id)
    audit(p, "gateway.key.revoke", "ai_key", key_id, row["name"])
    return {"revoked": key_id}


# ---------- usage ----------

@router.get("/usage", **bounded("aggregates only: rows per day and endpoint, per endpoint, per source and per key name for at most 365 days (days is cut to 365); never request-level rows"))
def usage(days: int = 14, _: dict[str, Any] = Depends(_activity)):
    days = max(1, min(days, 365))
    return store.usage_summary(days)


@router.get("/logs", **paged("items", mode="native", default=50, maximum=500))
def logs(request: Request, limit: int = 50, offset: int = 0, model: str | None = None, status: str | None = None, key: str | None = None,
         source: str | None = None, hours: float | None = None, _: dict[str, Any] = Depends(_activity)):
    if status not in (None, "success", "failure"):
        raise HTTPException(status_code=400, detail="status must be success or failure")
    pager = pg.from_request(request, default=50, maximum=500, exclusive=("offset",))
    if pager.active:  # page_size / page_token: the log grows at its head while it is read, so a page resumes after the last id seen instead of skipping rows
        before = (pager.state or {}).get("k")
        if pager.state is not None and not (isinstance(before, list) and len(before) == 1 and isinstance(before[0], int)):
            raise pg.PageError("page_token is not valid for this request")
        page = store.query_spend(model=model, status=status, key_name=key, source=source, hours=hours, limit=pager.size + 1, before=before[0] if before else None)
        items, token = pg.keyset_finish(pager, page["items"], lambda r: [r["id"]])
        return {"items": items, "total": page["total"], **({pg.NEXT_TOKEN: token} if token else {}), "filters": store.log_filters(model)}
    page = store.query_spend(model=model, status=status, key_name=key, source=source, hours=hours, limit=max(1, min(limit, 500)), offset=max(0, offset))
    return {**page, "filters": store.log_filters(model)}
