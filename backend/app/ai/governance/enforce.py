# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The parts of an AI governance policy that are not model-call preflight: SQL writes, tool and MCP allow-lists, and export controls.

Every check reads the policy that applies to the work in hand (`effective.resolve()`, which follows the ContextVar scope set by `ai_scope`) and answers
with a refusal text that names the policy, so the person (or the model reading a tool error) knows what to ask an administrator to change.

SQL writes (`sql_writes`) combine with the switch a space already has (`allow_writes`) like this: the policy can only tighten, never loosen.
  * the space forbids writes (`allow_writes` false): refused, whatever the policy says (the space check in `sqlkit.validate` refuses it first).
  * policy `never`: refused.
  * policy `ask` or `auto_read`: reads run on their own, every statement that changes data (INSERT, UPDATE, DELETE, MERGE, DDL) waits for a person to
    confirm it. The two values enforce the same thing; `auto_read` only states that reads need no confirmation, which is also the case under `ask`.
  * a caller that cannot ask a person (an agent, the hosted MCP server, a benchmark run) has nobody to confirm, so the write is refused there.
"""
from dataclasses import dataclass
from typing import Any, Iterable, Literal

from fastapi import HTTPException

from app.ai.governance import effective
from app.ai.governance.scope import AiScope

WriteMode = Literal["confirm", "refuse"]
EXPORT_REFUSED_STATUS = 403


def label(policy: effective.Effective) -> str:
    """How a policy is named in messages: `Regulated (no external AI) v3 (space override)`."""
    where = f", {policy.source} override" if policy.source in ("endpoint", "agent", "space") else ""
    return f"{policy.template_name} v{policy.version}{where}"


# ---------- SQL writes ----------

@dataclass(frozen=True)
class WriteGate:
    mode: WriteMode
    message: str | None  # why the write is refused, or what the person confirms; None when nothing needs saying

    @property
    def refused(self) -> bool:
        return self.mode == "refuse"


def write_gate(*, interactive: bool, who: str = "Vyx", policy: effective.Effective | None = None) -> WriteGate:
    """What may happen to a statement that changes data, written by `who` (a model). `interactive` is true when a person is looking at the answer and can
    press a confirm button (the Vyx chat); false for agents, MCP calls and benchmark runs. The space's own `allow_writes` is checked before this by
    `sqlkit.validate`, so a write that reaches this point is one the space permits."""
    pol = policy or effective.resolve()
    mode = pol.body.sql_writes
    name = label(pol)
    if mode == "never":
        return WriteGate("refuse", f"The AI governance policy '{name}' does not let {who} run statements that change data. Run the statement yourself in the SQL editor.")
    if not interactive:
        return WriteGate("refuse", f"The AI governance policy '{name}' requires a person to confirm every statement that changes data, and {who} cannot ask in this "
                                   "context. Run the statement yourself in the SQL editor or in the Vyx chat.")
    return WriteGate("confirm", f"The AI governance policy '{name}' asks for your confirmation before a statement changes data. Review it and press Run to confirm.")


# ---------- tools and MCP servers ----------

def tool_refusal(name: str, *, mcp_server: str | None = None, policy: effective.Effective | None = None) -> str | None:
    """None when the tool may be offered or called, else the refusal text. `allowed_tools` names the tools that are not MCP tools (built-in, SQL, search,
    skill and agent tools); an MCP tool is governed by `allowed_mcp_servers` (server names) alone. A list of None allows everything."""
    pol = policy or effective.resolve()
    rules = pol.body.tools
    if mcp_server is not None:
        if rules.allowed_mcp_servers is not None and mcp_server not in rules.allowed_mcp_servers:
            return f"The AI governance policy '{label(pol)}' does not allow the MCP server '{mcp_server}'"
        return None
    if rules.allowed_tools is not None and name not in rules.allowed_tools:
        return f"The AI governance policy '{label(pol)}' does not allow the tool '{name}'"
    return None


def filter_specs(specs: list[Any], warnings: list[str], policy: effective.Effective | None = None) -> list[Any]:
    """The tool specs (`app.agents.tools.ToolSpec`) the policy allows. A refused one is left out and named once in `warnings`."""
    pol = policy or effective.resolve()
    kept: list[Any] = []
    said: set[str] = set()
    for s in specs:
        why = tool_refusal(s.name, mcp_server=s.source if s.kind == "mcp" else None, policy=pol)
        if why is None:
            kept.append(s)
        elif why not in said:
            said.add(why)
            warnings.append(f"{why}, so it was left out")
    return kept


# ---------- export ----------

def export_refusal(scopes: Iterable[AiScope | None], what: str) -> str | None:
    """None when every given scope's policy allows downloading AI content, else the refusal text naming the first policy that does not."""
    for scope in scopes:
        pol = effective.resolve(scope or AiScope())
        if not pol.body.allow_export:
            return f"The AI governance policy '{label(pol)}' does not allow downloading {what}."
    return None


def require_export(scopes: Iterable[AiScope | None], what: str) -> None:
    """Raise HTTP 403 when a policy forbids downloading `what` (for example 'this conversation')."""
    why = export_refusal(scopes, what)
    if why is not None:
        raise HTTPException(status_code=EXPORT_REFUSED_STATUS, detail=why)


# ---------- what the allow-lists can name ----------

def tool_catalog() -> dict[str, Any]:
    """The exact names `tool_refusal` compares, for the policy editor: the tools an agent or the Playground can be given (`tools`, with `kind` sql, vyx, vector,
    skill, builtin or agent) and the registered MCP servers (`mcp_servers`, by the name `allowed_mcp_servers` holds). MCP tools are not listed: a server is the unit."""
    from app.agents import skills as skill_mod
    from app.agents import tools as agent_tools
    from app.ai import playground_tools
    from app.stores import agents as agent_store
    from app.stores import mcp as mcp_store
    from app.stores import vector as vector_store
    from app.stores import vyx as vyx_store

    out: list[dict[str, str]] = [{"name": n, "kind": "sql", "source": "sql", "description": d} for n, d in (
        ("run_sql", "Run one read-only SQL SELECT"), ("list_tables", "List tables and views"), ("describe_table", "Describe the columns of a table"))]
    out += [{"name": f"ask_vyx_{agent_tools._slug(s['name'])}", "kind": "vyx", "source": s["name"], "description": s["description"] or f"Ask the Vyx space {s['name']}"}  # noqa: SLF001
            for s in vyx_store.list_spaces()]
    out += [{"name": f"search_{i['name']}", "kind": "vector", "source": i["name"], "description": i["description"] or f"Search the {i['name']} index"} for i in vector_store.list_indexes()]
    for sk in agent_store.list_skills():
        full = agent_store.get_skill(sk["name"])
        for t in skill_mod.introspect((full or {}).get("python_code"))[0]:
            out.append({"name": skill_mod.tool_name(sk["name"], t["name"]), "kind": "skill", "source": sk["name"], "description": t["description"]})
    out += [{"name": n, "kind": "builtin", "source": "playground", "description": t["description"]} for n, t in playground_tools.TOOLS.items()]
    out += [{"name": f"agent__{a['name']}", "kind": "agent", "source": a["name"], "description": a.get("description", "")} for a in agent_store.list_agents()]
    return {"tools": out, "mcp_servers": [{"name": s["name"], "enabled": s["enabled"]} for s in mcp_store.list_servers()]}
