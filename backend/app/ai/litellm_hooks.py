# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Hooks loaded inside the LiteLLM proxy process (referenced from data/ai/litellm.yaml).

LiteLLM's built-in virtual keys and spend logs need a Postgres database through Prisma. This app instead plugs two
documented extension points into the proxy and keeps everything in backend/data/ai.sqlite:

- custom_auth: accepts the master key or a virtual key created in the AI Gateway page, enforcing expiry, route scope,
  budget (summed from the spend log) and per-minute request and token limits.
- a CustomLogger: before a call it enforces the key's model list, the endpoint's CAN_QUERY permission, the workspace's daily AI token and spend limits
  (app/ops/quotas.py, the same checks and messages as the app's own calls, for the key's user) and the endpoint's rate limits (requests and tokens per
  minute for the endpoint as a whole and per user); after a call it writes one spend_logs row (naming the person the call belongs to) and adds a key
  call's tokens to the quota ledger.

Request limits are counted in a sliding 60 second window held by this process. Token limits are summed from the spend log
for the last 60 seconds, so a call is turned away once the minute's tokens have reached the limit.

AI governance (app/ai/governance/guard.py): calls made with a virtual key (user id `vk:...`) get the same preflight as the app's own calls: model
eligibility, prompt size, DLP block or redact, placeholders restored in the answer (also when streamed), answer scan, and a decision row in the
governance database. Calls with the master key come from the app, whose guard transport (`GuardedTransport`) has already judged them; they are skipped
here, so nothing is processed twice. The same holds for quotas: the app checks them and records the tokens of its own calls (`ai/gateway.py`), so the hooks
check and record only calls made with a virtual key, and the master key's calls only get their person from the request metadata for the log.

The workspace setting `gateway.direct_access_enabled` (app/workspace_settings.py) turns every virtual key off at once: `user_api_key_auth` refuses them with 403.
"""
import asyncio
import os
import secrets
import signal
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone

from fastapi import Request
from litellm.integrations.custom_logger import CustomLogger
from litellm.proxy._types import LitellmUserRoles, ProxyException, UserAPIKeyAuth

from app import workspace_settings
from app.stores import ai as store

_PUBLIC = {"/health/liveliness", "/health/liveness", "/health/readiness", "/"}
_KEY_ROUTES = frozenset({"/v1/chat/completions", "/v1/completions", "/v1/embeddings", "/v1/models"})  # exact paths a virtual key may call; nothing else (files, batches, responses, admin)
_windows: dict[tuple[str, ...], deque[float]] = defaultdict(deque)
_lock = threading.Lock()


def _admit(scopes: list[tuple[str, str, int]]) -> tuple[str, str, int] | None:
    """Count one request against every (kind, name, per-minute limit) scope. If a scope is already full, count against none and return it."""
    now = time.monotonic()
    with _lock:
        windows = []
        for kind, name, limit in scopes:
            window = _windows[(kind, name)]
            while window and now - window[0] > 60:
                window.popleft()
            if len(window) >= limit:
                return (kind, name, limit)
            windows.append(window)
        for window in windows:
            window.append(now)
    return None


def _exit_with_parent() -> None:
    """The API process owns this proxy. If it vanishes without stopping us (kill -9), shut down instead of lingering."""
    parent = int(os.environ.get("LAKEHOUSE_PARENT_PID") or 0)
    while parent:
        time.sleep(2)
        try:
            os.kill(parent, 0)
        except OSError:
            os.kill(os.getpid(), signal.SIGTERM)
            return


threading.Thread(target=_exit_with_parent, daemon=True, name="parent-watch").start()


def _deny(message: str, kind: str, code: int) -> ProxyException:
    return ProxyException(message=message, type=kind, param=None, code=code)


async def user_api_key_auth(request: Request, api_key: str) -> UserAPIKeyAuth:
    path = request.url.path
    if path in _PUBLIC:
        return UserAPIKeyAuth(user_role=LitellmUserRoles.INTERNAL_USER_VIEW_ONLY)
    key = (api_key or "").removeprefix("Bearer ").strip()
    if not key:
        raise _deny("Missing API key", "auth_error", 401)
    if key == os.environ["LITELLM_MASTER_KEY"]:
        return UserAPIKeyAuth(api_key=key, user_role=LitellmUserRoles.PROXY_ADMIN, key_alias="master", user_id="master")
    row = await asyncio.to_thread(store.find_virtual_key, key)
    if row is None or row["revoked_at"]:
        raise _deny("Invalid or revoked API key", "auth_error", 401)
    if row["expires_at"] and datetime.fromisoformat(row["expires_at"]) < datetime.now(timezone.utc):
        raise _deny("API key has expired", "expired_key", 401)
    if not await asyncio.to_thread(workspace_settings.enabled, workspace_settings.DIRECT_ACCESS):
        raise _deny("Direct model access is turned off for this workspace, so virtual keys cannot be used. Use the workspace's own features, or ask a workspace administrator "
                    "to turn it on in Settings, Workspace settings, Security.", "direct_access_disabled", 403)
    if path not in _KEY_ROUTES:
        raise _deny("Virtual keys can only call model routes", "route_not_allowed", 403)
    if row["max_budget"] is not None:
        spent = await asyncio.to_thread(store.key_spend, row["id"])
        if spent >= row["max_budget"]:
            raise _deny(f"Budget exceeded: spent ${spent:.4f} of ${row['max_budget']:.4f}", "budget_exceeded", 429)
    if row["tpm_limit"]:
        used = (await asyncio.to_thread(store.window_usage, key_id=row["id"]))["tokens"]
        if used >= row["tpm_limit"]:
            raise _deny(f"Rate limit exceeded: {row['tpm_limit']} tokens per minute for this key", "rate_limit_exceeded", 429)
    if row["rpm_limit"] and _admit([("key", row["id"], row["rpm_limit"])]):
        raise _deny(f"Rate limit exceeded: {row['rpm_limit']} requests per minute", "rate_limit_exceeded", 429)
    return UserAPIKeyAuth(api_key=key, user_role=LitellmUserRoles.INTERNAL_USER, key_alias=row["name"], user_id="vk:" + row["id"])


def _metadata(kwargs: dict) -> dict:
    return (kwargs.get("standard_logging_object") or {}).get("metadata") or {}


def _may_query(row: dict, model: str) -> bool:
    """CAN_QUERY on the endpoint for the person the key belongs to. Endpoints nobody has restricted stay open."""
    from app.auth import rbac
    from app.stores import settings as settings_store

    principal = settings_store.get_principal(row["principal_id"]) if row["principal_id"] else settings_store.owner()
    return rbac.can_object(principal["id"], "gateway-endpoint", model, "CAN_QUERY")


def _tokens_per_minute_full(limit: int, **scope: str) -> bool:
    return store.window_usage(**scope)["tokens"] >= limit


_OWN_REJECTIONS = ("Rate limit exceeded", "Key is not allowed", "Not permitted", "Quota exceeded")  # messages raised by SpendLogger.async_pre_call_hook; keep in step with store.window_usage

_GUARDED_CALLS = frozenset({"completion", "acompletion", "embedding", "aembedding"})
GUARD_KEY = "lh_guard"  # request metadata key holding the id of the guard's pending call


def _principal_of(row: dict) -> tuple[str, str]:
    """(id, username) of the person a virtual key belongs to (the workspace owner for keys without one)."""
    from app.stores import settings as settings_store

    principal = settings_store.get_principal(row["principal_id"]) if row["principal_id"] else settings_store.owner()
    return principal["id"], principal["username"]


def _claimed(requester: dict) -> str | None:
    """The person the app named in the request metadata of one of its own (master key) calls."""
    claimed = requester.get("principal_id")
    return claimed if isinstance(claimed, str) and claimed else None


def _person_of_call(uid: str, requester: dict) -> str | None:
    """The person a logged call belongs to: a virtual key's own user, or for the master key (the app) the id it put in the request metadata. The metadata of a virtual-key
    call is never believed. A key whose user is gone logs the call without a person; the log row must not be lost."""
    from app.stores import settings as settings_store

    if uid.startswith("vk:"):
        row = store.get_virtual_key(uid[3:])
        try:
            return _principal_of(row)[0] if row else None
        except settings_store.StoreError:
            return None
    return _claimed(requester) if uid == "master" else None


def _finish_guarded(token: str, response) -> None:
    """Restore placeholders in, scan, and record the answer of a non-streaming call. `response` is a LiteLLM ModelResponse or EmbeddingResponse."""
    from app.ai.governance import guard

    usage = getattr(response, "usage", None)
    view: dict = {"usage": {"prompt_tokens": getattr(usage, "prompt_tokens", None), "completion_tokens": getattr(usage, "completion_tokens", None)}}
    choices = getattr(response, "choices", None) or []
    view["choices"] = [{"message": {"content": getattr(c.message, "content", None),
                                    "tool_calls": [{"function": {"arguments": tc.function.arguments}} for tc in (getattr(c.message, "tool_calls", None) or [])]}}
                       for c in choices if getattr(c, "message", None) is not None]
    guard.proxy_finish(token, view)
    for c, v in zip((c for c in choices if getattr(c, "message", None) is not None), view["choices"]):
        c.message.content = v["message"]["content"]
        for tc, vt in zip(getattr(c.message, "tool_calls", None) or [], v["message"]["tool_calls"]):
            tc.function.arguments = vt["function"]["arguments"]


def _filter_chunk(stream, chunk) -> None:
    """Restore placeholders in and scan one streamed chunk (a LiteLLM ModelResponseStream), in place."""
    stream.usage(getattr(chunk, "usage", None) and {"prompt_tokens": chunk.usage.prompt_tokens, "completion_tokens": chunk.usage.completion_tokens})
    for c in getattr(chunk, "choices", None) or []:
        delta = getattr(c, "delta", None)
        index = getattr(c, "index", 0) or 0
        text = getattr(delta, "content", None) if delta is not None else None
        if isinstance(text, str):
            text = stream.feed(index, text)
        if getattr(c, "finish_reason", None) is not None:
            text = (text or "") + stream.finish(index)
        if delta is not None and isinstance(text, str):
            delta.content = text


class SpendLogger(CustomLogger):
    async def _reject(self, data: dict, row: dict | None, message: str, kind: str, code: int):
        meta = data.get("metadata") or {}
        person = await asyncio.to_thread(_person_of_call, "vk:" + row["id"] if row else "master", meta)  # without a key the call is the app's, which names the person
        await asyncio.to_thread(
            store.add_spend, request_id=None, model=str(data.get("model")), provider=None, key_id=row["id"] if row else None,
            key_name=row["name"] if row else "master", source=meta.get("source"), status="failure", prompt_tokens=0,
            completion_tokens=0, total_tokens=0, cost=0.0, latency_ms=0, error=message, principal_id=person)
        raise _deny(message, kind, code)

    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        model = data.get("model")
        if not model:
            return data
        uid = user_api_key_dict.user_id or ""
        row = await asyncio.to_thread(store.get_virtual_key, uid[3:]) if uid.startswith("vk:") else None
        if row:
            if row["models"] and model not in row["models"]:
                await self._reject(data, row, f"Key is not allowed to use model '{model}'", "model_not_allowed", 403)
            if not await asyncio.to_thread(_may_query, row, model):
                await self._reject(data, row, f"Not permitted: the key's user needs CAN_QUERY on endpoint '{model}'", "not_permitted", 403)
            await self._check_quota(data, row)
        limits = await asyncio.to_thread(store.get_rate_limits, model)
        scopes: list[tuple[str, str, int]] = []
        endpoint = limits.get("endpoint") or {}
        if endpoint.get("tpm") and await asyncio.to_thread(_tokens_per_minute_full, endpoint["tpm"], model=model):
            await self._reject(data, row, f"Rate limit exceeded: {endpoint['tpm']} tokens per minute for endpoint '{model}'", "rate_limit_exceeded", 429)
        if endpoint.get("rpm"):
            scopes.append(("endpoint", model, endpoint["rpm"]))
        if row:
            mine = (limits.get("users") or {}).get(row["owner"]) or limits.get("default_user") or {}
            if mine.get("tpm") and await asyncio.to_thread(_tokens_per_minute_full, mine["tpm"], model=model, owner=row["owner"]):
                await self._reject(data, row, f"Rate limit exceeded: {mine['tpm']} tokens per minute per user on endpoint '{model}'", "rate_limit_exceeded", 429)
            if mine.get("rpm"):
                scopes.append(("user", f"{model}\0{row['owner']}", mine["rpm"]))
        full = _admit(scopes) if scopes else None
        if full:
            what = f"endpoint '{model}'" if full[0] == "endpoint" else f"user on endpoint '{model}'"
            await self._reject(data, row, f"Rate limit exceeded: {full[2]} requests per minute for {what}", "rate_limit_exceeded", 429)
        if row:
            await self._govern(data, row, call_type)
        return data

    async def _check_quota(self, data: dict, row: dict) -> None:
        """The workspace's daily AI token and spend limits, and the key user's own, for a call made with a virtual key: the same check, with the same plain message, as the app's
        own calls (`ai/gateway.py::_quota_check`)."""
        from app.ops import quotas

        who = await asyncio.to_thread(_principal_of, row)
        try:
            await asyncio.to_thread(quotas.check_ai, who)
        except quotas.QuotaExceeded as e:
            await self._reject(data, row, f"Quota exceeded: {e}", "quota_exceeded", 429)

    async def _govern(self, data: dict, row: dict, call_type: str) -> None:
        """AI governance for a call made with a virtual key: the same preflight as the app's guard transport (eligibility, size, DLP block or redact, with
        the decision written to the governance database). Calls with the master key come from the app, whose guard transport has already judged them, so
        they are skipped here and nothing is processed twice."""
        if call_type not in _GUARDED_CALLS:
            return
        from app.ai.governance import guard

        principal_id, username = await asyncio.to_thread(_principal_of, row)
        token = secrets.token_hex(8)
        out = await asyncio.to_thread(guard.proxy_preflight, data, kind="embeddings" if "embedding" in call_type else "chat", user_id=principal_id,
                                      username=username, token=token)
        if out.refusal:
            raise _deny(out.refusal[1], "governance_blocked", 403)
        if out.token:
            meta = data.get("metadata")
            if not isinstance(meta, dict):
                meta = data["metadata"] = {}
            meta[GUARD_KEY] = out.token  # a random id: the placeholder map itself stays in this process's memory, never in metadata or logs

    async def async_post_call_success_hook(self, data, user_api_key_dict, response):
        token = (data.get("metadata") or {}).get(GUARD_KEY) if isinstance(data, dict) else None
        if token:
            await asyncio.to_thread(_finish_guarded, token, response)
        return response

    async def async_post_call_failure_hook(self, request_data, original_exception, user_api_key_dict, traceback_str=None):
        token = (request_data.get("metadata") or {}).get(GUARD_KEY) if isinstance(request_data, dict) else None
        if token:
            from app.ai.governance import guard

            await asyncio.to_thread(guard.proxy_finish, token, None)
        return None

    async def async_post_call_streaming_iterator_hook(self, user_api_key_dict, response, request_data):
        token = (request_data.get("metadata") or {}).get(GUARD_KEY) if isinstance(request_data, dict) else None
        stream = None
        if token:
            from app.ai.governance import guard

            stream = guard.proxy_stream_filter(token)
        try:
            async for chunk in response:
                if stream is not None:
                    _filter_chunk(stream, chunk)
                yield chunk
        finally:
            if stream is not None:
                stream.close()

    def _record(self, kwargs: dict, status: str, error: str | None, start_time, end_time) -> None:
        slo = kwargs.get("standard_logging_object") or {}
        meta = _metadata(kwargs)
        if (meta.get("user_api_key_alias") or "").startswith("litellm-internal"):
            return  # GET /health pings every model with an internal key; those pings are not usage
        model = slo.get("model_group") or kwargs.get("model")
        if not model:
            return  # rejected before routing (for example by the model allow-list), already recorded by the hook that rejected it
        if status == "failure" and (error or "").startswith(_OWN_REJECTIONS):
            return  # LiteLLM reports a pre-call rejection as a failed call too; `_reject` already wrote its row, with the key it names
        uid = meta.get("user_api_key_user_id") or ""
        requester = meta.get("requester_metadata") or {}
        person = _person_of_call(uid, requester)
        tokens = int(slo.get("total_tokens") or 0)
        store.add_spend(
            request_id=slo.get("id"), model=model, provider=slo.get("custom_llm_provider"),
            key_id=uid[3:] if uid.startswith("vk:") else None, key_name=meta.get("user_api_key_alias") or "master",
            source=requester.get("source"), status=status, prompt_tokens=int(slo.get("prompt_tokens") or 0),
            completion_tokens=int(slo.get("completion_tokens") or 0), total_tokens=tokens,
            cost=float(slo.get("response_cost") or 0.0), latency_ms=round((end_time - start_time).total_seconds() * 1000), error=error, principal_id=person)
        if uid.startswith("vk:") and person and tokens:
            from app.ops import quotas

            quotas.record_ai_usage({"total_tokens": tokens}, person)  # the app records its own calls (master key); a key's calls are recorded only here

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        await asyncio.to_thread(self._record, kwargs, "success", None, start_time, end_time)

    async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time):
        err = (kwargs.get("standard_logging_object") or {}).get("error_str") or str(kwargs.get("exception") or "error")
        for name, secret in os.environ.items():  # provider keys reach this process as LH_P_* variables; an upstream error can echo one
            if name.startswith("LH_P_") and len(secret) > 5:
                err = err.replace(secret, "***")
        await asyncio.to_thread(self._record, kwargs, "failure", err[:500], start_time, end_time)


spend_logger = SpendLogger()
