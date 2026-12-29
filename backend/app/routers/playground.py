# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import asyncio
import re
import json
import os
import threading
import time
from typing import Any, AsyncIterator, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app import pagination as pg
from app import diagnostics
from app.ai import playground_tools, providers
from app.ai.gateway import GatewayError, chat_stream
from app.ai.governance import enforce
from app.ai.governance.scope import AiScope, ai_scope
from app.ai.routing import resolve_model
from app.auth import rbac
from app.pagination_routes import paged
from app.routers.ml_permissions import require_visible
from app.routers.settings import audit, current_principal
from app.stores import ai as store, playground_protect, settings as settings_store

router = APIRouter(prefix="/api/playground", tags=["playground"])

playground_protect.register()  # the migration and the verifier find the Playground's sealed text through its registered target

MAX_PANELS = 5
MAX_TOOLS = 20
MAX_TOOL_ROUNDS = 6  # model calls in one send when the model keeps asking for built-in tools


class Params(BaseModel):
    """Generation settings. A missing value is not sent, so the model's own default applies."""
    temperature: float | None = Field(None, ge=0, le=2)
    top_p: float | None = Field(None, ge=0, le=1)
    top_k: int | None = Field(None, ge=1, le=1000)
    max_tokens: int | None = Field(None, ge=1, le=200000)
    stop: list[str] | None = Field(None, max_length=4)
    frequency_penalty: float | None = Field(None, ge=-2, le=2)
    presence_penalty: float | None = Field(None, ge=-2, le=2)
    seed: int | None = None


class FunctionDef(BaseModel):
    name: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    description: str = Field("", max_length=2000)
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})


class ToolRef(BaseModel):
    kind: Literal["builtin", "function"]
    name: str | None = None  # built-in tools are referenced by name
    definition: FunctionDef | None = None  # user functions carry their definition


class PanelConfig(BaseModel):
    model: str
    system_prompt: str = ""
    params: Params = Field(default_factory=Params)
    tools: list[ToolRef] = Field(default_factory=list, max_length=MAX_TOOLS)


class Config(BaseModel):
    panels: list[PanelConfig] = Field(min_length=1, max_length=MAX_PANELS)
    sync: bool = True


def _tool_name(t: ToolRef) -> str | None:
    return t.name if t.kind == "builtin" else t.definition.name if t.definition else None


def _check_config(cfg: Config, principal: dict[str, Any]) -> Config:
    known = {m["alias"] for m in store.list_models() if m["kind"] == providers.CHAT and m["enabled"] and m["provider_enabled"]}
    bad = [p.model for p in cfg.panels if p.model not in known]
    if bad:
        raise HTTPException(status_code=400, detail=f"Model not configured in the AI Gateway: {', '.join(dict.fromkeys(bad))}")
    for model in dict.fromkeys(p.model for p in cfg.panels):
        require_visible(principal, "gateway-endpoint", model, "CAN_QUERY", f"Model not configured in the AI Gateway: {model}")  # CAN QUERY on every model of the chat, not only one
    for p in cfg.panels:
        names = [_tool_name(t) for t in p.tools]
        if None in names:
            raise HTTPException(status_code=400, detail="Every tool needs a name")
        if len(set(names)) != len(names):
            raise HTTPException(status_code=400, detail="Two tools share a name. Tool names must be unique.")
        for t in p.tools:
            if t.kind == "builtin" and not playground_tools.is_builtin(t.name or ""):
                raise HTTPException(status_code=400, detail=f"Unknown built-in tool: {t.name}")
            if t.kind == "function" and t.definition and playground_tools.is_builtin(t.definition.name):
                raise HTTPException(status_code=400, detail="A function definition cannot reuse the name of a built-in tool")
        with ai_scope(endpoint=p.model):  # the policy of this panel's model decides which tools it may use
            for name in names:
                why = playground_tools.refusal(name or "")
                if why is not None:
                    raise HTTPException(status_code=403, detail=why)
    return cfg


def _stored(cfg: Config) -> dict[str, Any]:
    """What goes into the conversation's config column: everything but the models, which have their own column."""
    return {"panels": [{"system_prompt": p.system_prompt, "params": p.params.model_dump(exclude_none=True),
                        "tools": [t.model_dump(exclude_none=True) for t in p.tools]} for p in cfg.panels], "sync": cfg.sync}


def _view(conv: dict[str, Any]) -> dict[str, Any]:
    """A conversation as the UI wants it: one panel object per model."""
    stored = conv["config"].get("panels", [])
    panels = []
    for i, model in enumerate(conv["models"]):
        p = stored[i] if i < len(stored) else {}
        panels.append({"model": model, "system_prompt": p.get("system_prompt", ""), "params": p.get("params", {}), "tools": p.get("tools", [])})
    return {"id": conv["id"], "title": conv["title"], "created_at": conv["created_at"], "updated_at": conv["updated_at"],
            "config": {"panels": panels, "sync": conv["config"].get("sync", True)}}


# ---------- models and tools ----------

_tools_cache: dict[tuple, tuple[float, bool, float]] = {}
_TOOLS_TTL = 600
_TOOLS_FAIL_TTL = 20  # a lookup that errored (server down, litellm still importing) is retried soon instead of hiding the tools control for ten minutes
_litellm_lock = threading.Lock()


def _supports_tools(m: dict[str, Any], provider_config: dict[str, Any]) -> bool:
    """Whether the model can be given tools. Ollama reports it per model; other providers are looked up in LiteLLM's model table.
    A model that cannot be verified counts as unsupported rather than offering a control that may not work."""
    key = (m["provider_kind"], m["upstream"], m["base_model"], provider_config.get("api_base"))
    hit = _tools_cache.get(key)
    if hit and time.time() - hit[0] < hit[2]:
        return hit[1]
    ok, ttl = False, _TOOLS_TTL
    try:
        if m["provider_kind"] == "ollama":
            base = (provider_config.get("api_base") or providers.OLLAMA_URL).rstrip("/")
            r = httpx.post(f"{base}/api/show", json={"model": m["upstream"]}, timeout=3)
            ok = r.status_code == 200 and "tools" in (r.json().get("capabilities") or [])
        else:
            with _litellm_lock:  # the first import takes seconds and the page asks from several requests at once
                os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
                import litellm
            ok = bool(litellm.supports_function_calling(model=m["base_model"] or f"{providers.get(m['provider_kind']).prefix}/{m['upstream']}"))
    except Exception:  # noqa: BLE001 - an unreachable server or unknown model simply means "not verified"
        ok, ttl = False, _TOOLS_FAIL_TTL
    _tools_cache[key] = (time.time(), ok, ttl)
    return ok


def _per_million(per_token: float | None) -> float | None:
    return None if per_token is None else round(per_token * 1_000_000, 6)


@router.get("/models", **paged("items", ident=("alias",)))
def list_models(principal: dict[str, Any] = Depends(current_principal)):
    """Chat models the Playground can talk to, with what each supports, plus the built-in tools and the model a new chat starts with."""
    provs = {p["id"]: p for p in store.list_providers()}
    items = []
    chat_rows = [m for m in store.list_models() if m["kind"] == providers.CHAT and m["enabled"] and m["provider_enabled"]]
    queryable = rbac.visible(principal["id"], "gateway-endpoint", [m["alias"] for m in chat_rows], "CAN_QUERY")  # an endpoint with an access list that leaves the caller out is not offered
    for m in chat_rows:
        if m["alias"] not in queryable:
            continue
        items.append({"alias": m["alias"], "provider": m["provider_name"], "provider_kind": m["provider_kind"], "provider_label": providers.get(m["provider_kind"]).label,
                      "upstream": m["upstream"], "tools": _supports_tools(m, provs[m["provider_id"]]["config"]),
                      "input_cost_per_million": _per_million(m["input_cost_per_token"]), "output_cost_per_million": _per_million(m["output_cost_per_token"])})
    try:
        default = resolve_model("playground").candidates[0]
    except GatewayError:
        default = None
    return {"items": items, "default_model": default, "tools": playground_tools.definitions(principal)}


# ---------- conversations ----------

class ConversationIn(BaseModel):
    title: str | None = Field(None, max_length=120)
    config: Config


@router.post("/conversations", status_code=201)
def create_conversation(body: ConversationIn, p: dict[str, Any] = Depends(current_principal)):
    cfg = _check_config(body.config, p)
    conv = store.create_conversation(owner=p["id"], title=(body.title or "New chat").strip(), models=[m.model for m in cfg.panels], config=_stored(cfg))
    return _view(conv)


@router.get("/conversations", **paged("items", mode="native", default=500, maximum=1000))
def list_conversations(request: Request, limit: int = Query(500, ge=1, le=2000), p: dict[str, Any] = Depends(current_principal)):
    """The caller's own conversations, newest first; at most `limit` (default 500, at most 1000 per response: `next_page_token` continues the list)."""
    pager = pg.from_request(request, default=500, maximum=1000)
    size = pager.size if pg.PAGE_SIZE in request.query_params else min(limit, pg.CEILING)
    rows = store.list_conversations(p["id"], _owns({"owner": None}, p), size + 1, pg.sql_after(["updated_at", "id"], pager))
    page = rows[:size]
    token = pager.token({"k": [page[-1]["updated_at"], page[-1]["id"]]}) if len(rows) > size else None
    return {"items": [{"id": c["id"], "title": c["title"], "models": c["models"], "created_at": c["created_at"], "updated_at": c["updated_at"]} for c in page],
            **({pg.NEXT_TOKEN: token} if token else {})}


def _owns(conv: dict[str, Any], p: dict[str, Any]) -> bool:
    """Conversations are private to the person who started them; ones saved before ownership was recorded belong to the workspace owner."""
    if conv["owner"] is None:
        try:
            return settings_store.owner()["id"] == p["id"]
        except settings_store.StoreError:
            return False
    return conv["owner"] == p["id"]


def _conversation(conv_id: str, p: dict[str, Any], *, reveal: bool = True) -> dict[str, Any]:
    """The caller's own conversation. Ownership is decided from metadata alone (another person's id answers 404 whatever its sealed state); only then the
    title and config are opened, so a crypto-erased conversation answers 410 to its owner and never leaks to anyone else. `reveal=False` skips opening."""
    meta = store.get_conversation(conv_id, reveal=False)
    if meta is None or not _owns(meta, p):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return store.get_conversation(conv_id) if reveal else meta  # type: ignore[return-value]


@router.get("/conversations/{conv_id}")
def get_conversation(conv_id: str, p: dict[str, Any] = Depends(current_principal)):
    return {**_view(_conversation(conv_id, p)), "messages": store.conversation_messages(conv_id)}


@router.get("/conversations/{conv_id}/export")
def export_conversation(conv_id: str, format: Literal["markdown", "json"] = "markdown", p: dict[str, Any] = Depends(current_principal)):
    """Download one of your conversations as a transcript. Every model the conversation used must be under a policy that allows export (403 otherwise)."""
    conv = _conversation(conv_id, p)
    enforce.require_export([AiScope(endpoint=m) for m in conv["models"]], "Playground transcripts")
    msgs = store.conversation_messages(conv_id)
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", conv["title"]).strip("-")[:60] or "conversation"
    if format == "json":
        body, media, ext = json.dumps({"conversation": _view(conv), "messages": msgs}, default=str, indent=2), "application/json", "json"
    else:
        lines = [f"# {conv['title']}", ""]
        for m in msgs:
            lines += [f"**{m['role']}** ({m['model'] or 'you'}, {m['created_at']})", "", m["content"] or (m["error"] or ""), ""]
        body, media, ext = "\n".join(lines), "text/markdown; charset=utf-8", "md"
    audit(p, "playground.conversation.export", "playground_conversation", conv_id, conv["title"], {"format": format, "messages": len(msgs)})
    return Response(body, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}.{ext}"', "Cache-Control": "no-store"})


@router.delete("/conversations/{conv_id}")
def delete_conversation(conv_id: str, p: dict[str, Any] = Depends(current_principal)):
    _conversation(conv_id, p, reveal=False)
    store.delete_conversation(conv_id)
    audit(p, "playground.conversation.delete", "conversation", conv_id, None)  # the title is sealed content: it never goes into the audit log
    return {"deleted": conv_id}


@router.delete("/conversations/{conv_id}/panels/{index}")
def remove_panel(conv_id: str, index: int, p: dict[str, Any] = Depends(current_principal)):
    conv = _conversation(conv_id, p)
    if not 0 <= index < len(conv["models"]):
        raise HTTPException(status_code=404, detail="Panel not found")
    if len(conv["models"]) == 1:
        raise HTTPException(status_code=400, detail="A conversation keeps at least one panel")
    stored = conv["config"].get("panels", [])
    panels = [s for i, s in enumerate(stored) if i != index]
    store.remove_panel_messages(conv_id, index)
    store.update_conversation(conv_id, {"models": [m for i, m in enumerate(conv["models"]) if i != index], "config": {**conv["config"], "panels": panels}})
    return _view(_conversation(conv_id, p))


@router.delete("/conversations/{conv_id}/panels/{index}/messages")
def clear_panel(conv_id: str, index: int, p: dict[str, Any] = Depends(current_principal)):
    conv = _conversation(conv_id, p)
    if not 0 <= index < len(conv["models"]):
        raise HTTPException(status_code=404, detail="Panel not found")
    store.clear_panel_messages(conv_id, index)
    return {"cleared": index}


# ---------- sending ----------

class ToolResult(BaseModel):
    tool_call_id: str
    content: str


class Run(BaseModel):
    panel: int = Field(ge=0)
    content: str | None = Field(None, min_length=1)
    tool_results: list[ToolResult] = Field(default_factory=list)


class SendIn(BaseModel):
    config: Config
    runs: list[Run] = Field(min_length=1)


def pending_calls(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tool calls from the panel's last assistant message that have no result yet."""
    last = next((m for m in reversed(messages) if m["role"] == "assistant"), None)
    if not last or not last["tool_calls"]:
        return []
    answered = {m["tool_call_id"] for m in messages if m["role"] == "tool"}
    return [c for c in last["tool_calls"] if c["id"] not in answered]


def history_for(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A panel's stored messages in the shape the chat API takes. Failed replies with no text are left out."""
    out: list[dict[str, Any]] = []
    for m in messages:
        if m["role"] == "user":
            out.append({"role": "user", "content": m["content"]})
        elif m["role"] == "tool":
            out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
        elif m["tool_calls"]:
            out.append({"role": "assistant", "content": m["content"] or None, "tool_calls": m["tool_calls"]})
        elif m["content"]:
            out.append({"role": "assistant", "content": m["content"]})
    return out


def _sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event)}\n\n"


def _extra(panel: PanelConfig) -> dict[str, Any]:
    p = panel.params.model_dump(exclude_none=True, exclude={"temperature", "max_tokens"})
    if panel.tools:
        p["tools"] = [playground_tools.openai_tool(t.name or "") if t.kind == "builtin" else
                      {"type": "function", "function": t.definition.model_dump()} for t in panel.tools if t.definition or t.name]
    return p


@router.post("/conversations/{conv_id}/send")
async def send(conv_id: str, body: SendIn, principal: dict[str, Any] = Depends(current_principal)):
    conv = _conversation(conv_id, principal)
    cfg = _check_config(body.config, principal)
    if len({r.panel for r in body.runs}) != len(body.runs) or any(r.panel >= len(cfg.panels) for r in body.runs):
        raise HTTPException(status_code=400, detail="Each run needs its own existing panel")
    for r in body.runs:
        if (r.content is None) == (not r.tool_results):
            raise HTTPException(status_code=400, detail="Send either a message or tool results for each panel")
    prior = store.conversation_messages(conv_id)
    by_panel = {r.panel: [m for m in prior if m["panel"] == r.panel] for r in body.runs}
    for r in body.runs:
        pending = {c["id"] for c in pending_calls(by_panel[r.panel])}
        if r.content is not None and pending:
            raise HTTPException(status_code=400, detail="The model is waiting for the result of a tool call. Provide it before sending another message.")
        if r.tool_results and not {t.tool_call_id for t in r.tool_results} <= pending:
            raise HTTPException(status_code=400, detail="A tool result does not match an open tool call")

    turn = store.next_turn(conv_id)
    fields: dict[str, Any] = {"models": [p.model for p in cfg.panels], "config": _stored(cfg)}
    first = next((r.content for r in body.runs if r.content), None)
    if conv["title"] == "New chat" and not prior and first:
        fields["title"] = " ".join(first.split())[:60]
    store.update_conversation(conv_id, fields)

    async def run(r: Run, queue: asyncio.Queue) -> None:
        panel_cfg = cfg.panels[r.panel]

        def emit(event: dict[str, Any]) -> None:
            queue.put_nowait({**event, "panel": r.panel})

        def save(**kw: Any) -> dict[str, Any]:
            row = store.add_chat_message(conversation_id=conv_id, turn=turn, panel=r.panel, **kw)
            emit({"type": "message", "message": row})
            return row

        messages = list(by_panel[r.panel])
        error: str | None = None
        try:
            if r.content is not None:
                messages.append(save(role="user", content=r.content))
            else:
                for t in r.tool_results:
                    messages.append(save(role="tool", content=t.content, tool_call_id=t.tool_call_id))
                if pending_calls(messages):
                    return  # still waiting for other results
            for _ in range(MAX_TOOL_ROUNDS):
                system = [{"role": "system", "content": panel_cfg.system_prompt}] if panel_cfg.system_prompt.strip() else []
                text, usage, calls, err, t0 = "", {}, [], None, time.perf_counter()
                used = panel_cfg.model
                try:
                    async for kind, value in chat_stream("playground", system + history_for(messages), model=panel_cfg.model, temperature=panel_cfg.params.temperature,
                                                         max_tokens=panel_cfg.params.max_tokens, source="playground", extra=_extra(panel_cfg)):
                        if kind == "route":
                            used = value["model"]
                            emit({"type": "route", "used": used})
                        elif kind == "delta":
                            text += value
                            emit({"type": "delta", "text": value})
                        elif kind == "tool_calls":
                            calls = value
                        else:
                            usage = value
                except GatewayError as e:
                    err = str(e)
                except asyncio.CancelledError:
                    err = "Stopped"
                    raise
                finally:
                    usage = {**usage, "latency_ms": round((time.perf_counter() - t0) * 1000)}
                    if err:
                        row = store.add_chat_message(conversation_id=conv_id, turn=turn, panel=r.panel, role="assistant", content=text, model=used, usage=usage, error=err,
                                                     tool_calls=calls or None)
                        emit({"type": "message", "message": row})
                        error = err
                if err:
                    return
                messages.append(save(role="assistant", content=text, model=used, usage=usage, tool_calls=calls or None))
                if not calls:
                    return
                for call in calls:
                    name = call["function"]["name"]
                    if playground_tools.is_builtin(name) and any(t.kind == "builtin" and t.name == name for t in panel_cfg.tools):
                        result, _ = await run_in_threadpool(playground_tools.run, name, call["function"]["arguments"], principal)
                        messages.append(save(role="tool", content=result, tool_call_id=call["id"]))
                if pending_calls(messages):
                    return  # the rest are the user's own functions: wait for their results
            error = f"The model kept calling tools. Stopped after {MAX_TOOL_ROUNDS} rounds."
        except Exception as e:  # noqa: BLE001 - shown in the panel instead of dying silently inside the background task
            diagnostics.capture("server", e, source="sse:playground")
            error = f"Unexpected error: {e}"
        finally:
            queue.put_nowait({"type": "done", "panel": r.panel, "error": error})

    async def scoped(r: Run, queue: asyncio.Queue) -> None:
        with ai_scope(endpoint=cfg.panels[r.panel].model):  # the policy of the panel's model applies to its reply and its tool calls
            await run(r, queue)

    async def stream() -> AsyncIterator[str]:
        queue: asyncio.Queue = asyncio.Queue()
        yield _sse({"type": "start", "turn": turn, "title": fields.get("title", conv["title"])})
        tasks = [asyncio.create_task(scoped(r, queue)) for r in body.runs]
        remaining = len(tasks)
        try:
            while remaining:
                event = await queue.get()
                if event["type"] == "done":
                    remaining -= 1
                yield _sse(event)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
