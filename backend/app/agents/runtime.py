# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Runs an agent: builds the PydanticAI agent on the AI gateway, streams its work as events, records steps and cost, remembers conversations, traces into MLflow."""
import asyncio
import json
import logging
import time
import uuid
from typing import Any, Callable

import httpx
from pydantic_ai import Agent, StructuredDict, Tool
from pydantic_ai.exceptions import ModelHTTPError, UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import UsageLimits

from app.agents import tools as agent_tools
from app.agents import tracing, workspace
from app.agents import protect
from app.agents.db import now_iso
from app.ai import gateway, vyx_spec
from app.ai.gateway import GatewayError
from app.ai.governance.guard import PURPOSE_HEADER, GuardedTransport, check_route
from app.ai.governance.scope import ai_scope
from app.ai.routing import FAST_PURPOSE, has_route, resolve_model
from app.stores import agents as store
from app.stores import ai as ai_store

log = logging.getLogger(__name__)
PREVIEW = 2000
DEFAULT_MAX_STEPS = 10
FAST_MAX_STEPS = 4  # most model requests a fast agent may make, whatever max_steps says
RUN_KEYS = ("description", "instructions", "model", "tools", "output", "memory", "max_steps", "temperature", "speed", "share_groups")
RUN_DEFAULTS: dict[str, Any] = {"speed": "balanced", "share_groups": False}  # versions saved before these settings existed


def run_config(agent: dict[str, Any], **override: Any) -> dict[str, Any]:
    """The settings `run` needs from a stored agent version (as `store.get_agent` returns it), with `name` and `version`. `override` replaces settings, for callers that
    must not use the saved value (an evaluation never keeps memory)."""
    return {**{k: agent.get(k, RUN_DEFAULTS.get(k)) for k in RUN_KEYS}, "name": agent["name"], "version": agent["version"], **override}


def _purpose(cfg: dict[str, Any]) -> str:
    """The routing purpose of an agent's model calls: `agents`, or `vyx_fast` for a fast agent when the workspace routed that purpose."""
    return FAST_PURPOSE if cfg.get("speed") == "fast" and has_route(FAST_PURPOSE) else "agents"


class AgentRunError(Exception):
    """The run could not start (bad config, no model); the message is user-facing."""


def _alive(pid: int | None) -> bool:
    from app.agents.db import pid_alive
    return pid_alive(pid)


def recover() -> None:
    store.fail_stale_runs(_alive)
    store.fail_stale_eval_runs(_alive)


async def _ensure_gateway(_request: Any) -> None:
    """Runs before every model request, retries included: the proxy stops whenever the API restarts, and this starts it again."""
    await asyncio.to_thread(gateway.gateway.ensure_running)


def _http_client(purpose: str = "agents") -> httpx.AsyncClient:
    """Every agent model call goes through the governance guard (`GuardedTransport`); `purpose` tells it which route constraint applies."""
    return httpx.AsyncClient(timeout=httpx.Timeout(600, connect=10), event_hooks={"request": [_ensure_gateway]}, headers={PURPOSE_HEADER: purpose},
                             transport=GuardedTransport())


def _max_steps(cfg: dict[str, Any]) -> int:
    steps = int(cfg.get("max_steps") or DEFAULT_MAX_STEPS)
    return min(steps, FAST_MAX_STEPS) if cfg.get("speed") == "fast" else steps


def _model(cfg: dict[str, Any]) -> tuple[Any, str]:
    """(PydanticAI model, label). Candidates come from the workspace route for the agent's purpose (see `_purpose`) or the explicit alias, with fallback down the route."""
    purpose = _purpose(cfg)
    try:
        explicit = cfg.get("model") not in (None, "", "auto")
        route = resolve_model(purpose, cfg["model"] if explicit else None)
        candidates = check_route(purpose, gateway.queryable(route), explicit=explicit)
    except GatewayError as e:
        raise AgentRunError(str(e)) from e
    provider = OpenAIProvider(base_url=gateway.BASE_URL + "/v1", api_key=gateway.master_key(), http_client=_http_client(purpose))
    models = [OpenAIChatModel(alias, provider=provider) for alias in candidates]
    return (models[0] if len(models) == 1 else FallbackModel(*models)), candidates[0]


def _cost(alias: str, input_tokens: int, output_tokens: int) -> float | None:
    m = ai_store.get_model_by_alias(alias)
    if not m or (m.get("input_cost_per_token") is None and m.get("output_cost_per_token") is None):
        return None
    return round(input_tokens * (m.get("input_cost_per_token") or 0) + output_tokens * (m.get("output_cost_per_token") or 0), 8)


def _history(conversation_id: str | None) -> list[Any]:
    """The remembered turns of a conversation, opened for the person running the agent (the conversation is theirs, `run` checked). A message that cannot be
    opened is left out rather than sent to the model as nothing."""
    if not conversation_id:
        return []
    conv = store.get_conversation(conversation_id)
    out: list[Any] = []
    for m in (conv or {}).get("messages", []):
        if not m["content"]:
            continue
        if m["role"] == "user":
            out.append(ModelRequest(parts=[UserPromptPart(content=m["content"])]))
        else:
            out.append(ModelResponse(parts=[TextPart(content=m["content"])]))
    return out


def validate_config(cfg: dict[str, Any]) -> None:
    if cfg.get("output", {}).get("type") == "json":
        schema = cfg["output"].get("schema")
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise AgentRunError("A JSON output needs a JSON Schema of type object")


async def run(cfg: dict[str, Any], message: str, *, principal: dict[str, Any], source: str, conversation_id: str | None = None,
              emit: Callable[[dict[str, Any]], None] | None = None, run_id: str | None = None) -> dict[str, Any]:
    """Run one turn of the agent `cfg["name"]` inside its AI governance scope, so the agent's own policy override applies to its model calls, tools and data.
    Identity: every tool (SQL, MCP servers, Vyx spaces, AI Search, skills) runs as `principal`, the person who started the run, with their own grants; an agent
    never carries its author's access, so changing an agent gives no one more than they already hold. The model call needs the caller's CAN_QUERY on the endpoint too."""
    with ai_scope(agent=cfg["name"]):
        return await _run(cfg, message, principal=principal, source=source, conversation_id=conversation_id, emit=emit, run_id=run_id)


async def _run(cfg: dict[str, Any], message: str, *, principal: dict[str, Any], source: str, conversation_id: str | None = None,
              emit: Callable[[dict[str, Any]], None] | None = None, run_id: str | None = None) -> dict[str, Any]:
    """Run one turn. `cfg` is a full agent config with `name` and `version`. Returns the stored run (with steps) and never raises for model or tool failures."""
    emit = emit or (lambda _e: None)
    run_id = run_id or uuid.uuid4().hex[:12]
    name, version = cfg["name"], cfg.get("version")
    t0, started_at = time.perf_counter(), now_iso()
    steps: list[dict[str, Any]] = []
    status, error, output, text_out = "ok", None, None, ""
    model_label: str | None = None
    usage = {"input_tokens": 0, "output_tokens": 0, "requests": 0}
    conv_id = conversation_id
    owner_id = protect.principal_owner_id(principal)
    store.create_run(run_id, name, version, source, message, principal["username"], conv_id, owner_id)
    try:
        validate_config(cfg)
        if conv_id:
            conv = store.get_conversation(conv_id)
            if conv is None or conv["owner_id"] != owner_id:
                conv_id = None
                raise AgentRunError("Conversation not found")
        elif cfg.get("memory"):
            conv_id = store.create_conversation(name, " ".join(message.split())[:60], principal["username"], owner_id)["id"]
        await asyncio.to_thread(gateway.gateway.ensure_running)
        model, model_label = _model(cfg)
        ctx = workspace.Ctx(principal, f"Agent: {name}")
        built = await asyncio.to_thread(agent_tools.build, cfg, ctx)
        for w in built.warnings:
            emit({"type": "warning", "message": w})
        emit({"type": "start", "run_id": run_id, "conversation_id": conv_id, "model": model_label, "agent_version": version})

        def step(**f: Any) -> None:
            idx = len(steps)
            steps.append({"index": idx, "started_at": now_iso(), **f})
            store.add_step(run_id, idx, **{k: v for k, v in steps[-1].items() if k not in ("index",)})

        def wrap(spec: agent_tools.ToolSpec) -> Tool:
            async def call(rc: Any, **kwargs: Any) -> str:
                emit({"type": "tool_call", "id": rc.tool_call_id, "tool": spec.name, "kind": spec.kind, "source": spec.source, "args": kwargs})
                begun, started = time.perf_counter(), now_iso()
                result, failed = await spec.run(kwargs)
                text = agent_tools.result_to_text(result)
                ms = round((time.perf_counter() - begun) * 1000)
                emit({"type": "tool_result", "id": rc.tool_call_id, "tool": spec.name, "result": text[:PREVIEW], "error": failed, "duration_ms": ms})
                idx = len(steps)
                steps.append({"index": idx, "started_at": started, "kind": "tool", "tool": spec.name, "tool_kind": spec.kind, "source": spec.source, "args": kwargs, "result": text[:4000],
                              "error": failed, "duration_ms": ms})
                store.add_step(run_id, idx, started_at=started, kind="tool", tool=spec.name, tool_kind=spec.kind, source=spec.source, args=kwargs, result=text[:4000], error=int(failed), duration_ms=ms)
                return text
            return Tool.from_schema(call, name=spec.name, description=spec.description, json_schema=spec.schema, takes_ctx=True)

        base = cfg.get("instructions") or "You are a helpful assistant."
        asker = vyx_spec.groups_prompt(principal) if cfg.get("share_groups") else ""
        instructions = "\n\n".join([*([asker] if asker else []), base, *built.instructions])
        out_cfg = cfg.get("output") or {"type": "text"}
        output_type: Any = StructuredDict(out_cfg["schema"], name="answer") if out_cfg.get("type") == "json" else str
        settings: dict[str, Any] = {"extra_body": {"metadata": {"source": f"agent:{name}"}}}
        if cfg.get("temperature") is not None:
            settings["temperature"] = cfg["temperature"]
        agent: Agent = Agent(model, instructions=instructions, tools=[wrap(t) for t in built.tools], output_type=output_type, model_settings=ModelSettings(**settings), retries=3)
        max_steps = _max_steps(cfg)
        last_input = last_output = 0
        step_began = time.perf_counter()
        step_started = now_iso()
        async with agent.iter(message, message_history=_history(conv_id), usage_limits=UsageLimits(request_limit=max_steps)) as agent_run:
            async for node in agent_run:
                if Agent.is_model_request_node(node):
                    # Requests are not streamed: LiteLLM streams parallel tool calls from Ollama all with index 0, which the streaming parser merges into one garbled call.
                    step_began, step_started = time.perf_counter(), now_iso()
                elif Agent.is_call_tools_node(node):
                    resp = node.model_response
                    u = agent_run.usage
                    d_in, d_out = u.input_tokens - last_input, u.output_tokens - last_output
                    last_input, last_output = u.input_tokens, u.output_tokens
                    text = "".join(p.content for p in resp.parts if isinstance(p, TextPart))
                    if text:
                        emit({"type": "text", "delta": text})
                    calls = [p.tool_name for p in resp.parts if getattr(p, "tool_name", None)]
                    idx = len(steps)
                    row = {"index": idx, "started_at": step_started, "kind": "model", "text": text or (f"Calls {', '.join(calls)}" if calls else ""), "input_tokens": d_in, "output_tokens": d_out,
                           "duration_ms": round((time.perf_counter() - step_began) * 1000)}
                    steps.append(row)
                    store.add_step(run_id, idx, **{k: v for k, v in row.items() if k != "index"})
                    usage = {"input_tokens": u.input_tokens, "output_tokens": u.output_tokens, "requests": u.requests}
                    emit({"type": "usage", **usage})
                    model_label = resp.model_name or model_label
            result = agent_run.result
            output = result.output if result else None
            u = agent_run.usage
            usage = {"input_tokens": u.input_tokens, "output_tokens": u.output_tokens, "requests": u.requests}
        text_out = output if isinstance(output, str) else json.dumps(output, default=str)
        emit({"type": "final", "output": output, "text": text_out})
    except asyncio.CancelledError:
        status, error = "stopped", "Stopped"
        raise
    except AgentRunError as e:
        status, error = "error", str(e)
    except UsageLimitExceeded:
        status, error = "error", f"The agent used all {_max_steps(cfg)} allowed model requests without finishing. Raise max steps or simplify the task."
    except ModelHTTPError as e:
        status, error = "error", f"The model returned an error ({e.status_code}): {str(e.body)[:300]}"
    except UnexpectedModelBehavior as e:
        status, error = "error", f"The model did not produce a usable answer: {e}"
    except GatewayError as e:
        status, error = "error", str(e)
    except Exception as e:  # noqa: BLE001 - a run must end with a recorded outcome, not a dropped stream
        log.exception("agent run %s failed", run_id)
        status, error = "error", f"Unexpected error: {e}"
    finally:
        duration_ms = round((time.perf_counter() - t0) * 1000)
        cost = _cost(model_label, usage["input_tokens"], usage["output_tokens"]) if model_label else None
        trace = None
        if status != "stopped":
            trace = await asyncio.to_thread(tracing.write_trace, agent=name, version=version, run_id=run_id, source=source, message=message, output=output, error=error,
                                            started_at=started_at, duration_ms=duration_ms, model=model_label, steps=steps, usage=usage, principal=principal["username"],
                                            owner_id=owner_id)
        store.finish_run(run_id, status=status, error=error, output_text=text_out or None, output=output, model=model_label, duration_ms=duration_ms, input_tokens=usage["input_tokens"],
                         output_tokens=usage["output_tokens"], requests=usage["requests"], cost=cost, trace_id=trace[0] if trace else None, experiment_id=trace[1] if trace else None,
                         conversation_id=conv_id)
        if conv_id and status == "ok":
            store.add_message(conv_id, "user", message, run_id)
            store.add_message(conv_id, "assistant", text_out, run_id)
        emit({"type": "done", "run_id": run_id, "status": status, "error": error, "usage": {**usage, "cost": cost}, "trace_id": trace[0] if trace else None,
              "experiment_id": trace[1] if trace else None, "duration_ms": duration_ms})
    return store.get_run(run_id) or {}
