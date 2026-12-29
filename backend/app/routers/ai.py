# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.ai import context, sqlkit
from app.ai.gateway import GatewayError, chat, gateway, ollama_status
from app.ai.vyx_pipeline import DIALECT_LABEL
from app.ai.providers import CHAT
from app.ai.governance import enforce
from app.ai.governance.scope import ai_scope
from app.ai.routing import resolve_model
from app.docintel.sqlfuncs import catalog as docintel_functions
from app.engines import EngineError, engine_names
from app.auth import config_view, rbac
from app.routers.settings import current_principal
from app.stores import ai as store

router = APIRouter(prefix="/api/ai", tags=["ai"])


def _setup_steps(models: list[dict[str, Any]], ollama: dict[str, Any]) -> list[str]:
    if models:
        return []
    steps = ["Open AI Gateway and add a connection: Azure OpenAI, OpenAI, Anthropic, Gemini, Bedrock, Vertex AI and more, or any OpenAI-compatible endpoint. Then enable a chat model."]
    if ollama["running"] and ollama["models"]:
        steps.append("Ollama is running here with pulled models. On the AI Gateway Models tab, add them from the Ollama banner or with the Model button.")
    elif ollama["running"]:
        steps.append("Ollama is running but has no models. Pull one, for example: ollama pull qwen2.5:3b")
    else:
        steps.append("Or run a local model with Ollama: install it from https://ollama.com, run `ollama serve`, then `ollama pull qwen2.5:3b`.")
    return steps


@router.get("/status")
def status(p: dict[str, Any] = Depends(current_principal)):
    """What every AI page needs to decide between its working state and its setup state. Only the models the caller may query are listed."""
    rows = [m for m in store.list_models() if m["kind"] == CHAT and m["enabled"] and m["provider_enabled"]]
    ok = rbac.visible(p["id"], "gateway-endpoint", [m["alias"] for m in rows], "CAN_QUERY")
    models = [m for m in rows if m["alias"] in ok]
    ollama = ollama_status()
    try:
        routed = resolve_model("playground").candidates[0]
    except GatewayError:
        routed = None
    return {
        "ready": bool(models), "gateway": config_view.for_caller(p, "admin.manage", gateway.status(), keep=("state", "base_url")), "default_model": routed,
        "models": [{"alias": m["alias"], "provider": m["provider_name"], "kind": m["provider_kind"], "upstream": m["upstream"]} for m in models],
        "ollama": config_view.for_caller(p, "admin.manage", ollama, blank={"url": None, "models": []}), "setup": _setup_steps(models, ollama),
    }


class GenerateIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)
    engine: str = "duckdb"
    schema_name: str | None = None
    current_sql: str = Field("", max_length=20000)
    model: str | None = None


def _build_prompt(engine: str, schema_text: str, current_sql: str, default_schema: str | None) -> str:
    dialect = DIALECT_LABEL.get(engine, engine)
    parts = [
        f"You are a SQL assistant inside a SQL editor. Write {dialect} SQL for the user's request.",
        "Rules:\n- Use only the tables and columns listed below and qualify tables as schema.table. Never invent columns.\n"
        "- Write exactly one statement. Prefer read-only SELECT unless the user clearly asks to change data.\n"
        "- Reply with the SQL in a single ```sql fenced block and at most two sentences of explanation.",
    ]
    if default_schema:
        parts.append(f"The editor's current schema is {default_schema}.")
    if hint := docintel_functions.prompt_hint(engine):
        parts.append(hint)
    parts.append("Tables:\n" + schema_text[:14000])
    if current_sql.strip():
        parts.append("The editor currently contains this SQL. Edit it when the request refers to it, otherwise write new SQL:\n```sql\n" + current_sql.strip() + "\n```")
    return "\n\n".join(parts)


def _fallback_notes(failed: list[dict[str, Any]]) -> list[str]:
    return [f"{f['model']} failed ({f['error'][:120]}), so the next model in the route answered." for f in failed]


@router.post("/generate-sql")
async def generate_sql(body: GenerateIn):
    with ai_scope(endpoint=body.model):  # a model picked by name is called through its endpoint, so that endpoint's AI governance policy applies
        return await _generate_sql(body)


async def _generate_sql(body: GenerateIn):
    if body.engine not in engine_names():
        raise HTTPException(status_code=400, detail=f"Unknown engine: {body.engine}")
    try:
        picked = await run_in_threadpool(context.rank_tables, body.engine, body.prompt)
        if not picked:
            raise HTTPException(status_code=400, detail=f"The {body.engine} engine has no tables to write SQL against")
        schema_text = await run_in_threadpool(context.schema_context, body.engine, picked)
        known = {(s.lower(), t.lower()) for s, t in picked}
    except EngineError as e:
        raise HTTPException(status_code=400, detail=str(e))

    messages = [{"role": "system", "content": _build_prompt(body.engine, schema_text, body.current_sql, body.schema_name)},
                {"role": "user", "content": body.prompt}]
    sql, explanation, model, error, v = None, "", None, None, None
    fell_back: list[dict[str, Any]] = []
    try:
        for attempt in (1, 2):
            reply = await chat("sql_assistant", messages, model=body.model, temperature=0.1, max_tokens=900, source="sql-assistant", timeout=300)
            model, text = reply["model"], reply["content"]
            fell_back = reply["failed"] or fell_back
            sql = sqlkit.extract_sql(text)
            if sql is None:
                return {"sql": None, "explanation": text, "model": model, "valid": False, "error": None, "warnings": _fallback_notes(fell_back), "tables": []}
            explanation = sqlkit.explanation_of(text)
            v = await run_in_threadpool(sqlkit.validate, sql, body.engine, allowed=known, allow_writes=True)
            if v.ok:
                break
            error = v.error
            if attempt == 1:
                messages += [{"role": "assistant", "content": text},
                             {"role": "user", "content": f"That SQL was rejected: {error}\nReply with corrected SQL in one ```sql block."}]
    except GatewayError as e:
        raise HTTPException(status_code=502, detail=str(e))
    assert v is not None and sql is not None
    if v.ok and sqlkit.classify(v.sql, body.engine).write and (gate := enforce.write_gate(interactive=True)).refused:  # the person confirms by running it; `never` forbids even proposing it
        return {"sql": v.sql, "explanation": explanation, "model": model, "valid": False, "error": gate.message, "warnings": _fallback_notes(fell_back), "tables": v.tables}
    warnings = _fallback_notes(fell_back)
    if v.ok and v.statement_kind and v.statement_kind not in ("SELECT", "UNION", "INTERSECT", "EXCEPT", "SUBQUERY"):
        warnings.append(f"This is a {v.statement_kind} statement and changes data when you run it.")
    if v.ok and v.transpiled_from:
        warnings.append(f"The model wrote {v.transpiled_from} syntax, translated to {DIALECT_LABEL.get(body.engine, body.engine)}.")
    return {"sql": v.sql if v.ok else sql, "explanation": explanation, "model": model, "valid": v.ok, "error": None if v.ok else error,
            "warnings": warnings, "tables": v.tables}

