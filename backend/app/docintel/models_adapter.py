# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The built-in `ModelAdapter`: reaches language and embedding models through the AI gateway route `docintel` (embeddings: route `embeddings`).

This is the only door through which document text may leave the process. Every candidate model passes three gates before it is called:

1. the gateway's own rules (`resolve_model`: the route configured for the purpose, its fallbacks, the workspace default),
2. the external-model gate: a model on this machine (an Ollama or other self-hosted provider reached on a loopback address) is always allowed; any other
   model is allowed only when the workspace setting `docintel.allow_external_models` is on,
3. the caller's CAN_QUERY on the gateway endpoint (`gateway-endpoint` access list).

An explicit model that fails a gate is refused with a clear error; it is never replaced. A route simply skips the models that fail and says so in `failed`.
Structured output: when a JSON schema is given the request carries `response_format` (constrained decoding where the provider supports it). A model or
provider that rejects it is remembered and called without it; the caller's repair loop handles free-form answers.
"""
import ipaddress
import time
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import HTTPException

from app.ai import gateway
from app.ai import providers
from app.ai.gateway import GatewayError, GovernanceBlocked
from app.ai.governance.scope import ai_scope
from app.ai.routing import resolve_model
from app.docintel import config, observability
from app.docintel.errors import DocIntelError, wrap
from app.docintel.interfaces import EmbedReply, ModelReply
from app.ops import quotas
from app.stores import ai as ai_store

PURPOSE_CHAT = "docintel"
PURPOSE_EMBED = "embeddings"
_LOCAL_GROUP = "Local / self-hosted"
_structured: dict[str, bool] = {}  # alias -> accepts response_format json_schema (absent: not tried yet)
_UNSUPPORTED = ("response_format", "json_schema", "structured", "schema", "format", "not support", "unsupported", "invalid_request", "400")


def _loopback(url: str) -> bool:
    host = (urlsplit(url if "//" in url else "//" + url).hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def provider_is_local(provider: dict[str, Any] | None) -> bool:
    """A self-hosted provider (Ollama, LM Studio, vLLM, an OpenAI-compatible server) whose address is loopback. Everything else is external."""
    if not provider:
        return False
    spec = next((p for p in providers.PROVIDERS if p.id == provider["kind"]), None)
    if spec is None or spec.group != _LOCAL_GROUP:
        return False
    base = (provider.get("config") or {}).get("api_base") or (providers.OLLAMA_URL if provider["kind"] == "ollama" else "")
    return bool(base) and _loopback(base)


def model_info(alias: str, models: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """{"alias", "local": bool, "provider": name, "kind": provider kind} for a gateway model alias."""
    row = next((m for m in (models if models is not None else ai_store.list_models()) if m["alias"] == alias), None)
    provider = ai_store.get_provider(row["provider_id"]) if row else None
    return {"alias": alias, "local": provider_is_local(provider), "provider": (provider or {}).get("name"), "kind": (provider or {}).get("kind")}


def _queryable(alias: str) -> bool:
    from app.governance.context import current_principal
    from app.routers.ml_permissions import require_level

    try:
        require_level(current_principal(), "gateway-endpoint", alias, "CAN_QUERY")
        return True
    except HTTPException:
        return False


class GatewayModelAdapter:
    id = "gateway"

    def candidates(self, kind: Literal["chat", "embedding"] = "chat", model: str | None = None) -> list[str]:
        purpose = PURPOSE_CHAT if kind == "chat" else PURPOSE_EMBED
        try:
            resolved = resolve_model(purpose, model)
        except GatewayError as e:
            raise DocIntelError("model_unavailable", str(e)) from e
        explicit = resolved.source == "explicit"
        allow_external = config.allow_external_models()
        models = ai_store.list_models()
        out: list[str] = []
        blocked: list[str] = []
        denied: list[str] = []
        for alias in resolved.candidates:
            if not allow_external and not model_info(alias, models)["local"]:
                blocked.append(alias)
            elif not _queryable(alias):
                denied.append(alias)
            else:
                out.append(alias)
        if out:
            return out
        if blocked:
            raise DocIntelError("external_model_blocked", (f"The model '{blocked[0]}' runs outside this machine and the workspace does not allow Document Intelligence to send documents to external models. "
                                                           "An administrator can allow it in Settings (Document Intelligence: allow external models), or add a local model such as Ollama to the "
                                                           "Document Intelligence route in AI Gateway."), details={"models": blocked, "explicit": explicit})
        raise DocIntelError("forbidden", f"You may not query the model '{denied[0]}' (CAN_QUERY on the gateway endpoint is required)" if denied else "No model is available",
                            details={"models": denied})

    def available(self, kind: Literal["chat", "embedding"] = "chat") -> bool:
        try:
            return bool(self.candidates(kind))
        except DocIntelError:
            return False

    async def chat(self, messages: list[dict[str, str]], *, model: str | None = None, temperature: float = 0.0, max_tokens: int | None = None,
                   json_schema: dict[str, Any] | None = None, source: str = "docintel", timeout: float = 300,
                   response_format: dict[str, Any] | None = None, params: dict[str, Any] | None = None) -> ModelReply:
        """`response_format`: the caller's own OpenAI `response_format` object, sent as given (a provider that rejects it is an error, never a silent retry without it). `params`: more request
        fields (`top_p`, `stop`, `seed`, ...)."""
        try:
            quotas.check_docintel_tokens()
        except Exception as e:  # noqa: BLE001
            raise wrap(e) from e
        failed: list[dict[str, Any]] = []
        for alias in self.candidates("chat", model):
            use_schema = json_schema is not None and _structured.get(alias) is not False
            extra = {"response_format": {"type": "json_schema", "json_schema": {"name": "docintel_output", "schema": json_schema, "strict": True}}} if use_schema else None
            if response_format is not None:
                extra, use_schema = {"response_format": response_format}, False
            if params:
                extra = {**(extra or {}), **params}
            t0 = time.perf_counter()
            try:
                with ai_scope(endpoint=alias):  # the candidate's endpoint policy applies to the call
                    try:
                        out = await gateway.chat(PURPOSE_CHAT, messages, model=alias, temperature=temperature, max_tokens=max_tokens, source=source, timeout=timeout, extra=extra)
                    except GatewayError as e:
                        if not use_schema or not any(w in str(e).lower() for w in _UNSUPPORTED):
                            raise
                        use_schema = False
                        out = await gateway.chat(PURPOSE_CHAT, messages, model=alias, temperature=temperature, max_tokens=max_tokens, source=source, timeout=timeout)
                        _structured[alias] = False  # the same request without response_format worked: this model or provider cannot constrain output, remember it
            except GatewayError as e:
                failed.append({"model": alias, "error": str(e)[:400], "latency_ms": round((time.perf_counter() - t0) * 1000), "governance": isinstance(e, GovernanceBlocked)})
                continue
            if use_schema:
                _structured[alias] = True
            usage = out.get("usage") or {}
            tin, tout = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
            quotas.record_docintel(tokens=tin + tout)
            return ModelReply(content=out["content"], model=out["model"], tokens_in=tin, tokens_out=tout, latency_ms=int(out.get("latency_ms") or 0), structured=use_schema, failed=failed)
        if failed and all(f.get("governance") for f in failed):  # the AI governance policy refused: its own words, and asking again cannot change the answer
            raise DocIntelError("model_failed", failed[0]["error"], details={"failed": failed, "governance": True}, retryable=False)
        raise DocIntelError("model_failed", "No model could answer. " + " | ".join(f"{f['model']}: {f['error'][:200]}" for f in failed), details={"failed": failed})

    async def embed(self, texts: list[str], *, model: str | None = None, source: str = "docintel") -> EmbedReply:
        try:
            quotas.check_docintel_tokens()
        except Exception as e:  # noqa: BLE001
            raise wrap(e) from e
        failed: list[dict[str, Any]] = []
        for alias in self.candidates("embedding", model):
            try:
                with ai_scope(endpoint=alias):
                    out = await gateway.embed(PURPOSE_EMBED, texts, model=alias, source=source)
            except GatewayError as e:
                failed.append({"model": alias, "error": str(e)[:400], "governance": isinstance(e, GovernanceBlocked)})
                continue
            tokens = int((out.get("usage") or {}).get("total_tokens") or (out.get("usage") or {}).get("prompt_tokens") or 0)
            quotas.record_docintel(tokens=tokens)
            observability.TOKENS.labels("embedding").inc(tokens)
            return EmbedReply(vectors=out["vectors"], model=out["model"], tokens=tokens)
        if failed and all(f.get("governance") for f in failed):
            raise DocIntelError("model_failed", failed[0]["error"], details={"failed": failed, "governance": True}, retryable=False)
        raise DocIntelError("model_failed", "No embedding model could answer. " + " | ".join(f"{f['model']}: {f['error'][:200]}" for f in failed), details={"failed": failed})
