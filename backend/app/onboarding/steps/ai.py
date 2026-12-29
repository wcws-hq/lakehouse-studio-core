# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Phase 7, AI and Vyx: model providers, routing, AI governance, encryption of AI content, the assistant, MCP servers, agents, AI Search and Document Intelligence.

Checks read stores and settings only (no network, no engines, no key values). Actions call the same public functions the feature routers call."""
from __future__ import annotations

from typing import Any

from app.ai import providers, routing
from app.ai.governance import templates
from app.brand import AI_NAME, AI_SLUG
from app.helpdocs import anchor
from app.onboarding import store as ob_store
from app.onboarding.model import Action, ActionResult, Check, Ctx, Doc, Field, Step, StepError, Where, check, item, plural
from app.stores import agents as agents_store
from app.stores import ai as ai_store
from app.stores import mcp as mcp_store
from app.stores import settings as settings_store
from app.stores import ml as ml_store
from app.stores import vector as vector_store
from app.stores import vyx as vyx_store

# Who may use the Vyx, MCP, agent and search pages for changes: the gate every write route sits behind.
WRITERS = ("catalog.write", "sql.execute", "admin.manage")
_RANK = {"open": 0, "internal": 1, "confidential": 2, "regulated": 3}
_WORDS = ("Open", "Internal", "Confidential", "Regulated")


# ------------------------------------------------------------------------------------------------------------------------------------------------ helpers

def _link(id: str, label: str, href: str, description: str, external: bool = False) -> Action:
    return Action(id, label, "link", href=href, description=description, external=external)


def _usable(kind: str) -> list[dict[str, Any]]:
    return [m for m in ai_store.list_models() if m["enabled"] and m["provider_enabled"] and m["kind"] == kind]


def _text(params: dict[str, Any], key: str, limit: int, required: bool = False) -> str:
    value = params.get(key)
    if value is None or value == "":
        if required:
            raise StepError(422, f"{key} is required.")
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise StepError(422, f"{key} must be text of at most {limit} characters.")
    return value.strip()


def _set_setting(key: str, value: Any) -> bool:
    """Change one workspace setting through the store; True when it changed."""
    try:
        _, changes = settings_store.update_settings({key: value})
    except settings_store.StoreError as e:
        raise StepError(e.status, str(e)) from e
    return bool(changes)


def _setting_action(id: str, label: str, key: str, value: Any, permission: str, description: str, done: str, audit: str, confirm: str | None = None,
                    external: bool = False, after: Any = None) -> Action:
    """An action that sets one setting to `value` and undoes it by putting back the opposite (settings here are switches or a single number)."""
    def run(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
        ctx.require(permission)
        before = settings_store.get_settings()[key]
        if before == value:
            return ActionResult(changed=False, message=f"Already {done}.")
        _set_setting(key, value)
        if after:
            after()
        ctx.audit(audit, "workspace", key, None, {key: {"from": before, "to": value}})
        return ActionResult(message=f"Done: {done}.")

    def undo(ctx: Ctx, params: dict[str, Any]) -> None:
        ctx.require(permission)
        _set_setting(key, not value if isinstance(value, bool) else 0)
        if after:
            after()

    return Action(id, label, "apply", run, (permission,), description=description, example={}, undo=undo, confirm=confirm, external=external)


def _forget_protection() -> None:
    from app import aiprotect
    aiprotect.forget_settings()


# ------------------------------------------------------------------------------------------------------------------------------------------------ providers

def _missing_keys(p: dict[str, Any]) -> bool:
    spec = providers.BY_ID.get(p["kind"])
    return spec is not None and any(f.secret and f.required and f.show_if is None and f.name not in p["secrets"] for f in spec.fields)


def _provider_check() -> Check:
    enabled = [p for p in ai_store.list_providers() if p["enabled"]]
    lacking = sum(1 for p in enabled if _missing_keys(p))
    items = (item("connections", "A model provider is connected", bool(enabled), plural(len(enabled), "connection") if enabled else "None yet"),
             item("keys", "Every connection has its key", bool(enabled) and lacking == 0,
                  "All keys saved" if enabled and not lacking else (f"{plural(lacking, 'connection')} without a key" if enabled else "Not required yet")))
    return check(*items, needs_input=not all(i.ok for i in items),
                 note="A provider key comes from your provider account. Local models (Ollama) need no key.")


def _test_connection(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    pid, model = _text(params, "provider_id", 64), _text(params, "model", 200)
    provs = ai_store.list_providers()
    prov = next((p for p in provs if p["id"] == pid), None) if pid else next((p for p in provs if p["enabled"]), None)
    if prov is None:
        return ActionResult(ok=False, changed=False, message="There is no connection to test yet. Add one in AI Gateway first.")
    out = providers.test_connection(prov, {"upstream": model, "kind": providers.CHAT} if model else None)
    return ActionResult(ok=bool(out.get("ok")), changed=False, message=str(out.get("message") or "The provider did not answer."),
                        data={"stage": out.get("stage"), "latency_ms": out.get("latency_ms")})


def _add_ollama(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    from app.ai.gateway import gateway, ollama_status
    ctx.require("admin.manage")
    raw = _text(params, "names", 2000, required=True)
    names = list(dict.fromkeys(n.strip() for chunk in raw.splitlines() for n in chunk.split(",") if n.strip()))
    if not names or len(names) > 20:
        raise StepError(422, "names must list 1 to 20 model names.")
    st = ollama_status()
    if not st["running"]:
        return ActionResult(ok=False, changed=False, message=f"Ollama is not reachable at {st['url']}. Start it with: ollama serve")
    pulled = {m["name"]: m for m in st["models"]}
    missing = [n for n in names if n not in pulled]
    if missing:
        return ActionResult(ok=False, changed=False, message=f"Not pulled in Ollama: {', '.join(missing)}. Run: ollama pull {missing[0]}")
    existing = {m["alias"] for m in ai_store.list_models()}
    todo = [n for n in names if n not in existing]
    for n in todo:
        import re
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}", n) or n in (routing.AUTO, "create", "routing"):
            raise StepError(422, f"'{n}' cannot be used as a model name here.")
    if not todo:
        return ActionResult(changed=False, message="Already added.")
    spec = providers.BY_ID["ollama"]
    connections = ai_store.list_providers()
    prov = next((x for x in connections if x["kind"] == "ollama" and providers.effective_config(spec, x["config"]).get("api_base") == st["url"]), None)
    if prov is None:
        taken = {x["name"].lower() for x in connections}
        prov = ai_store.create_provider(name="Ollama" if "ollama" not in taken else "Ollama (local)", kind="ollama", config={}, secrets={})
    for n in todo:
        ai_store.create_model(alias=n, provider_id=prov["id"], upstream=n, kind=providers.EMBEDDING if pulled[n]["embedding_only"] else providers.CHAT, created_by=ctx.username)
        ml_store.set_owner("gateway-endpoint", n, ctx.username)
    gateway.apply_config()
    ctx.audit("gateway.model.create", "ai_model", None, ", ".join(todo), {"provider": "Ollama"})
    return ActionResult(message=f"Added {plural(len(todo), 'local model')}.", data={"added": len(todo)})


_PROVIDER = Step(
    "ai.provider", "ai", "Connect a model provider",
    "Vyx, agents, AI Search and Document Intelligence all talk to models through the AI Gateway. Without a connection none of them can answer.",
    ("Open AI Gateway and choose Add connection.", "Pick your provider and paste its key.", "Press Test connection. Fix anything it reports.",
     "Save, then add at least one chat model from the connection.", "No key? Add local models from Ollama instead."),
    _provider_check, Where("/ai-gateway", "nav:/ai-gateway"),
    (_link("open_gateway", "Add a connection", "/ai-gateway/create", "Open the AI Gateway form. Your key is typed there and never passes through this guide.", external=True),
     Action("test_connection", "Test connection", "test", _test_connection, ("admin.manage",),
            (Field("provider_id", "Connection id", "text", help="Leave empty to test the first enabled connection."),
             Field("model", "Model to call", "text", help="Optional. A model name runs one real call. Empty only lists models.")),
            description="Calls the provider with the saved credentials and says whether it accepted them. The key is never shown.", external=True, writes=False),
     Action("add_ollama", "Add local Ollama models", "form", _add_ollama, ("admin.manage",),
            (Field("names", "Model names", "multiline", required=True, help="One per line, for example llama3.2. They must already be pulled in Ollama."),),
            description="Adds models that run on this machine through Ollama. No key is needed.")),
    ("admin.manage",), docs=(Doc("faq", "Vyx says no model is configured", anchor("Vyx says no model is configured.")),), external=True, minutes=5)


# ------------------------------------------------------------------------------------------------------------------------------------------------ models

def _models_check() -> Check:
    chat = _usable(providers.CHAT)
    aliases = {m["alias"] for m in chat}
    default = ai_store.get_kv("default_model")
    chosen = default in aliases or bool(routing.configured_route(AI_SLUG)) or len(chat) == 1
    return check(item("chat", "A chat model is enabled", bool(chat), plural(len(chat), "chat model") if chat else "None yet"),
                 item("default", "A default chat model is chosen", chosen and bool(chat),
                      f"Default: {default}" if default in aliases else ("Only one model, used automatically" if len(chat) == 1 else "Not chosen yet")))


def _set_default(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    alias = _text(params, "alias", 80, required=True)
    if not any(m["alias"] == alias and m["kind"] == providers.CHAT for m in ai_store.list_models()):
        raise StepError(404, "That chat model is not in the AI Gateway.")
    if ai_store.get_kv("default_model") == alias:
        return ActionResult(changed=False, message="Already the default model.")
    ai_store.set_kv("default_model", alias)
    ctx.audit("gateway.default_model", "ai_model", None, alias)
    return ActionResult(message=f"{alias} is now the default chat model.")


_MODELS = Step(
    "ai.models", "ai", "Enable chat models and pick a default",
    "A connection offers many models. Enable the ones people may use and choose the default that features fall back to.",
    ("Open AI Gateway and add models from your connection.", "Check that at least one chat model is enabled.", "Choose the default chat model."),
    _models_check, Where("/ai-gateway", "nav:/ai-gateway"),
    (_link("add_models", "Add models", "/ai-gateway/create", "Open the AI Gateway to add or enable models."),
     Action("set_default", "Set the default model", "form", _set_default, ("admin.manage",),
            (Field("alias", "Chat model name", "text", required=True, help="The name of a chat model in AI Gateway."),),
            description="Makes this chat model the one used when a feature does not name its own.",
            undo=None)),
    ("admin.manage",), depends_on=("ai.provider",), minutes=3)


# ------------------------------------------------------------------------------------------------------------------------------------------------ routing

def _routing_check() -> Check:
    table = ai_store.get_routing()
    own = sum(1 for p in routing.PURPOSES if table.get(p, {}).get("steps"))
    return check(item("routes", "Features have their own routes", own > 0, f"{own} of {len(routing.PURPOSES)} features routed"),
                 note="Without a route every feature uses the default model. Routes add fallbacks and load balancing.")


def _route_plan(alias: str | None) -> dict[str, str]:
    """purpose -> model alias for each purpose that has no route yet and has a usable model of its kind."""
    table = ai_store.get_routing()
    chat = _usable(providers.CHAT)
    chat_alias = alias or (ai_store.get_kv("default_model") if ai_store.get_kv("default_model") in {m["alias"] for m in chat} else (chat[0]["alias"] if chat else None))
    emb = _usable(providers.EMBEDDING)
    plan = {}
    for purpose, spec in routing.PURPOSES.items():
        if "fallback" in spec or table.get(purpose, {}).get("steps"):  # a purpose with a fallback is left unrouted on purpose: it uses its fallback's route
            continue
        pick = chat_alias if spec["kind"] == providers.CHAT else (emb[0]["alias"] if emb else None)
        if pick:
            plan[purpose] = pick
    return plan


def _route_all(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    alias = _text(params, "alias", 80) or None
    if alias and not any(m["alias"] == alias and m["kind"] == providers.CHAT for m in ai_store.list_models()):
        raise StepError(404, "That chat model is not in the AI Gateway.")
    plan = _route_plan(alias)
    if not plan:
        if not _usable(providers.CHAT):
            raise StepError(422, "Add and enable a chat model first.")
        return ActionResult(changed=False, message="Already every feature has a route.")
    table = ai_store.get_routing()
    for purpose, model in plan.items():
        try:
            steps = routing.validate_steps(purpose, [[{"model": model, "weight": 1}]])
        except ValueError as e:
            raise StepError(422, str(e)) from e
        table[purpose] = {"steps": steps}
        ctx.audit("gateway.route.update", "ai_route", purpose, routing.PURPOSES[purpose]["label"], {"models": [model]})
    ai_store.set_routing(table)
    return ActionResult(message=f"Routed {plural(len(plan), 'feature')}.", data={"routed": len(plan)})


def _route_undo(ctx: Ctx, params: dict[str, Any]) -> None:
    ctx.require("admin.manage")
    table = ai_store.get_routing()
    for purpose in list(table):
        steps = table[purpose].get("steps") or []
        if len(steps) == 1 and len(steps[0]) == 1 and steps[0][0].get("weight") == 1:
            table.pop(purpose)
    ai_store.set_routing(table)


_ROUTING = Step(
    "ai.routing", "ai", "Route features to models",
    "Routing decides which model each feature uses and what happens when one fails. A route can list a fallback model.",
    ("Open the Routing tab of AI Gateway.", "For each feature, choose a model and, if you like, a fallback.", "Press Test route to run it for real."),
    _routing_check, Where("/ai-gateway/routing", "nav:/ai-gateway"),
    (Action("route_all", "Route every feature to my default model", "form", _route_all, ("admin.manage",),
            (Field("alias", "Chat model", "text", help="Optional. Empty uses the default chat model."),),
            description="Gives each feature that has no route a route to one model, so it is explicit. Existing routes are kept. Needs an enabled chat model.", undo=_route_undo),
     _link("open_routing", "Open routing", "/ai-gateway/routing", "Fine tune routes, fallbacks and weights.")),
    ("admin.manage",), depends_on=("ai.models",), optional=True, minutes=3)


# ------------------------------------------------------------------------------------------------------------------------------------------------ governance

def _governance_check() -> Check:
    found, default = templates.resolve_rows([("workspace", templates.WORKSPACE_SCOPE_ID)])
    explicit = found[0]
    effective = explicit or default
    rank = _RANK.get(effective["body"].get("classification", "internal"), 1)
    sensitivity = (ob_store.get_profile() or {}).get("sensitivity")
    satisfied = rank >= 3 if sensitivity == "regulated" else (rank >= 2 if sensitivity == "confidential" else True)
    where = "; chosen for this workspace" if explicit else "; the default"
    detail = f"{effective['template_name']}{where}"
    if not explicit and not satisfied:
        detail += "; your profile needs " + ("Regulated" if sensitivity == "regulated" else "Confidential or Regulated")
    return check(item("template", "An AI governance template is in force", explicit is not None or satisfied, detail))


def _assign_template(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("ai.governance.manage")
    word = _text(params, "template", 20, required=True)
    if word not in _WORDS:
        raise StepError(422, "template must be one of Open, Internal, Confidential or Regulated.")
    try:
        out, done = templates.set_assignment(scope_kind="workspace", scope_id=templates.WORKSPACE_SCOPE_ID, template_id=f"builtin-{word.lower()}",
                                             pinned_version=None, actor=ctx.username)
    except templates.TemplateError as e:
        raise StepError(e.status, str(e)) from e
    if not done:
        return ActionResult(changed=False, message=f"Already using the {word} template.")
    ctx.audit("ai.governance.assign", "ai_governance_scope", "workspace:*", out["template_name"],
              {"scope_kind": "workspace", "scope_id": "*", "template_id": out["template_id"], "pinned_version": None})
    return ActionResult(message=f"The {word} template now applies to the whole workspace.")


def _unassign_template(ctx: Ctx, params: dict[str, Any]) -> None:
    ctx.require("ai.governance.manage")
    if templates.delete_assignment("workspace", templates.WORKSPACE_SCOPE_ID):
        ctx.audit("ai.governance.assign", "ai_governance_scope", "workspace:*", None, {"scope_kind": "workspace", "scope_id": "*", "removed": True})


_GOVERNANCE = Step(
    "ai.governance", "ai", "Choose an AI governance template",
    "The template sets what AI may see and do: which models, whether prompts are scanned, how much data goes in and what is kept. Pick the one that matches how sensitive your data is.",
    ("Open AI governance and read the four built-in templates.", "Choose Open, Internal, Confidential or Regulated for the workspace.",
     "Regulated allows local models only. Confidential redacts personal data before external models see it.", "Use Test prompt to see the policy at work."),
    _governance_check, Where("/settings/ai-governance/templates"),
    (Action("assign_template", "Use a template for the workspace", "form", _assign_template, ("ai.governance.manage",),
            (Field("template", "Template", "select", (("Open", "Open (sandbox)"), ("Internal", "Internal (default)"), ("Confidential", "Confidential"),
                                                       ("Regulated", "Regulated (no external AI)")), True, "Internal"),),
            description="Assigns a built-in template to the whole workspace. Spaces, agents and endpoints can still have their own.",
            confirm="This changes what every AI feature in the workspace may do, for example which models may be used.",
            example={"template": "Internal"}, undo=_unassign_template),
     _link("open_templates", "Open AI governance", "/settings/ai-governance/templates", "Read, compare and edit templates.")),
    ("ai.governance.manage",),
    docs=(Doc("ai-governance", "The four built-in templates", anchor("The four built-in templates")),
          Doc("ai-governance", "Assignments and precedence", anchor("Assignments, precedence and pinning"))), minutes=4)


# ------------------------------------------------------------------------------------------------------------------------------------------------ encryption

def _encryption_check() -> Check:
    on = bool(settings_store.get_settings()["ai_protection.enabled"])
    return check(item("sealing", "AI content is encrypted at rest", on, "On" if on else "Off"))


def _history_check() -> Check:
    on = bool(settings_store.get_settings()["ai_protection.seal_query_history"])
    return check(item("history", "AI query history is encrypted", on, "On" if on else "Off"))


_ENCRYPTION = Step(
    "ai.encryption", "ai", "Encrypt AI content",
    "Chats, agent runs and traces can hold personal data. Encryption at rest keeps them unreadable to anyone who copies the files.",
    ("Open AI governance, Encryption.", "Make sure encryption of AI content is on.", "Already sealed content stays sealed if you switch it off later."),
    _encryption_check, Where("/settings/ai-governance/encryption"),
    (_setting_action("encrypt_ai", "Turn on encryption", "ai_protection.enabled", True, "ai.governance.manage", "New AI content is encrypted with this workspace's key.",
                     "on", "ai.protection.settings", after=_forget_protection),
     _link("open_encryption", "Open encryption", "/settings/ai-governance/encryption", "Status, keys and the key service.")),
    ("ai.governance.manage",), docs=(Doc("ai-governance", "What is sealed", anchor("What is sealed")),), minutes=1)

_SEAL_HISTORY = Step(
    "ai.seal_history", "ai", "Encrypt AI query history",
    "Statements written by Vyx show up in the query history. Encrypting them hides the text of what people asked.",
    ("Open AI governance, Encryption.", "Turn on encryption of AI query history.", "Their text is then searchable by whole words only."),
    _history_check, Where("/settings/ai-governance/encryption"),
    (_setting_action("seal_history", "Encrypt query history", "ai_protection.seal_query_history", True, "ai.governance.manage",
                     "AI statements in the query history are encrypted.", "on", "ai.protection.settings", after=_forget_protection),),
    ("ai.governance.manage",), depends_on=("ai.encryption",), optional=True, minutes=1)


def _keys_check() -> Check:
    from app.aiprotect import keyring
    kr = keyring.active()
    if not kr.exists():
        return check(item("data_key", "A data key exists", False, "No keys yet"), item("search_key", "A search key exists", False, "No keys yet"))
    active = [k for k in kr.data_keys_info() if k["state"] == keyring.STATE_ACTIVE]
    search = kr.search_key_info()
    return check(item("data_key", "A data key exists", bool(active), f"Version {max(k['version'] for k in active)} seals new content" if active else "No active key"),
                 item("search_key", "A search key exists", search is not None, "Present" if search else "Missing"))


def _create_keys(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    from app.aiprotect import keyring
    ctx.require("ai.governance.manage")
    kr = keyring.active()
    existed = kr.exists() and bool(kr.data_keys_info()) and kr.search_key_info() is not None
    if existed:
        return ActionResult(changed=False, message="Already created.")
    kr.ensure_keys()
    ctx.audit("onboarding.ai.keys.create", "ai_protection", None, None, {})
    return ActionResult(message="The encryption keys were created.")


_KEYS = Step(
    "ai.keys", "ai", "Create the encryption keys",
    "The key ring holds the keys that lock AI content. It is created the first time AI content is saved, or here.",
    ("Open AI governance, Encryption.", "Check that a data key and a search key exist.", "Back up the workspace so the keys are in your backups."),
    _keys_check, Where("/settings/ai-governance/encryption"),
    (Action("create_keys", "Create the keys", "apply", _create_keys, ("ai.governance.manage",),
            description="Creates the first data key and search key if there are none. Nothing is rotated or replaced."),
     _link("open_keys", "Open encryption", "/settings/ai-governance/encryption", "Rotate keys and see their state.")),
    ("ai.governance.manage",), depends_on=("ai.encryption",), docs=(Doc("ai-governance", "How the keys work", anchor("How the keys work")),), minutes=1)


def _kms_state() -> tuple[str, bool]:
    from app.aiprotect import provider_config
    from app.aiprotect.providers_local import protect_dir
    if not (protect_dir() / "provider.json").exists():
        return provider_config.DEFAULT_KIND, False
    doc = provider_config.current().doc
    return doc["active"]["kind"], bool(doc.get("pending"))


def _kms_check() -> Check:
    kind, pending = _kms_state()
    external = kind != "local"
    return check(item("provider", "The master key is held by a key service", external, kind if external else "A file on this host"),
                 item("switch", "No key service switch is half done", not pending, "A switch is in progress" if pending else "None in progress"),
                 needs_input=not external, note="Needs an AWS, Azure, Google or Vault key you create outside this app.")


def _test_kms(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    from app.aiprotect import provider_config, rotation
    ctx.require("ai.governance.manage")
    kind, _ = _kms_state()
    if kind == "local":
        config, secrets = {}, {}
    else:
        entry = provider_config.current().doc["active"]
        config, secrets = entry.get("config", {}), provider_config.secrets_of(entry)
    out = rotation.test_provider(kind, config, secrets)
    return ActionResult(ok=bool(out.get("ok")), changed=False, message=str(out.get("detail") or ""), data={"kind": kind, "latency_ms": out.get("latency_ms")})


_KMS = Step(
    "ai.kms", "ai", "Move the master key to a key service",
    "By default the master key is a file next to the data. A key service keeps it elsewhere, so a copied disk is not enough to read AI content.",
    ("Create a symmetric key in AWS KMS, Azure Key Vault, Google Cloud KMS or Vault.", "Open AI governance, Encryption, Key provider.", "Enter the key details and press Test.",
     "Switch. You must type change_provider to confirm."),
    _kms_check, Where("/settings/ai-governance/encryption"),
    (_link("open_provider", "Choose a key service", "/settings/ai-governance/encryption", "Secrets are typed on that page only.", external=True),
     Action("test_kms", "Test the key service in use", "test", _test_kms, ("ai.governance.manage",),
            description="Wraps and unwraps a throwaway key with the provider now in use. Nothing is changed.", external=True, writes=False)),
    ("ai.governance.manage",), depends_on=("ai.keys",),
    applies=lambda p: p.get("sensitivity") in (None, "", "confidential", "regulated"), docs=(Doc("ai-governance", "External key services", anchor("External key services (KMS)")),),
    optional=True, external=True, minutes=10)


def _break_glass_check() -> Check:
    from app.auth import rbac
    both = set(rbac.holders("audit.read")) & set(rbac.holders("ai.governance.manage"))
    return check(item("admins", "Someone can open break-glass access", bool(both), plural(len(both), "person", "people") if both else "Nobody holds both permissions"),
                 note="Break-glass lets a named admin read one person's sealed AI history for a short time, with a reason. Nothing is set up for you.")


_BREAK_GLASS = Step(
    "ai.break_glass", "ai", "Know your break-glass access",
    "Sometimes legal or security needs to read a person's AI history. Break-glass access does that for minutes, with a written reason and an audit trail.",
    ("Decide who may do it: they need audit.read and ai.governance.manage.", "Read how a grant works on the Legal access page.", "Do not grant anything now. This is only for real cases."),
    _break_glass_check, Where("/settings/ai-governance/legal-access"),
    (_link("open_legal", "Open legal access", "/settings/ai-governance/legal-access", "Read the rules and the log. Nothing is granted for you."),),
    ("ai.governance.manage",), depends_on=("ai.keys",), docs=(Doc("ai-governance", "Break-glass legal access", anchor("Break-glass legal access")),), optional=True, minutes=2)


# ------------------------------------------------------------------------------------------------------------------------------------------------ Vyx

def _vyx_space_check() -> Check:
    spaces = vyx_store.list_spaces()
    certified = sum(1 for s in spaces if s.get("certification") == "certified")
    return check(item("spaces", f"A {AI_NAME} space exists", bool(spaces), plural(len(spaces), "space") if spaces else "None yet"),
                 item("certified", "A space is certified", certified > 0, plural(certified, "certified space") if certified else "None certified yet"))


_VYX_SPACE = Step(
    "ai.vyx_space", "ai", f"Create a {AI_NAME} space",
    f"A {AI_NAME} space points the assistant at a few tables and tells it how your business talks. People ask questions there and get SQL and answers.",
    (f"Open {AI_NAME} and choose New space.", "Pick the engine and the tables it may use.", "Add instructions, sample questions and example SQL.",
     "Ask a few questions, then certify the space when answers are right."),
    _vyx_space_check, Where("/vyx", "nav:/vyx"),
    (_link("open_vyx", f"Open {AI_NAME}", "/vyx", "A space needs tables you choose, so you create it there."),),
    WRITERS, depends_on=("ai.models",), docs=(Doc("vyx", "Spaces", anchor("Spaces")),), minutes=5)


def _vyx_writes_check() -> Check:
    spaces = vyx_store.list_spaces()
    writing = [s for s in spaces if s["allow_writes"]]
    found, default = templates.resolve_rows([("workspace", templates.WORKSPACE_SCOPE_ID)])
    mode = (found[0] or default)["body"].get("sql_writes", "ask")
    label = {"never": "never", "ask": "ask first", "auto_read": "ask first (reads run on their own)"}.get(mode, mode)
    return check(item("spaces", f"No {AI_NAME} space can change data", not writing, plural(len(writing), "space") + " can change data" if writing else "All spaces are read-only"),
                 note=f"The AI governance policy says SQL that changes data: {label}. A policy can only tighten what a space allows.")


def _read_only_spaces(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    writing = [s for s in vyx_store.list_spaces() if s["allow_writes"]]
    if not writing:
        return ActionResult(changed=False, message="Already every space is read-only.")
    for s in writing:
        vyx_store.update_space(s["id"], {"allow_writes": False})
        ctx.audit("vyx.space.update", "vyx_space", s["id"], s["name"], {"fields": ["allow_writes"], "allow_writes": False})
    return ActionResult(message=f"{plural(len(writing), 'space')} made read-only.", data={"spaces": len(writing)})


_VYX_WRITES = Step(
    "ai.vyx_writes", "ai", f"Decide if {AI_NAME} may change data",
    f"By default {AI_NAME} only reads. A space can allow it to write, and every change still waits for a person to confirm. Keep writing off unless you need it.",
    ("Open each space and check Allow SQL that changes data.", "Turn it off where it is not needed.", "Read the AI governance policy: it can force Never."),
    _vyx_writes_check, Where("/vyx", "nav:/vyx"),
    (Action("read_only", "Make every space read-only", "apply", _read_only_spaces, ("admin.manage",),
            description="Turns off Allow SQL that changes data in every space.", confirm=f"{AI_NAME} spaces will no longer be able to propose SQL that changes data.", example={}),
     _link("open_vyx", f"Open {AI_NAME}", "/vyx", "Change a single space.")),
    ("admin.manage",), docs=(Doc("vyx", "Governance policies and privacy of your history", anchor("Governance policies and privacy of your history")),), optional=True, minutes=2)


# ------------------------------------------------------------------------------------------------------------------------------------------------ MCP, agents, search

def _mcp_check() -> Check:
    servers = mcp_store.list_servers()
    up = sum(1 for s in servers if s["enabled"] and s["status"] == "connected")
    return check(item("servers", "An MCP server is registered", bool(servers), plural(len(servers), "server") if servers else "None yet"),
                 item("connected", "A registered server answers", up > 0, plural(up, "server") + " connected" if up else "None connected"),
                 note="MCP servers give agents and the Playground extra tools. Adding one reaches out to it, so it is done on the page.")


_MCP = Step(
    "ai.mcp", "ai", "Register an MCP server",
    "An MCP server gives agents tools such as search, tickets or files. Skip this if you do not need outside tools.",
    ("Open AI Gateway, MCP servers.", "Add the server URL and its key.", "Press Discover to list its tools.", "Allow only the tools you want agents to use."),
    _mcp_check, Where("/ai-gateway?tab=mcps", "nav:/ai-gateway"),
    (_link("open_mcp", "Open MCP servers", "/ai-gateway?tab=mcps", "Add and test a server. Its credentials are typed there.", external=True),),
    WRITERS, depends_on=("ai.provider",), optional=True, external=True, minutes=4)


def _agents_check() -> Check:
    agents, skills = agents_store.list_agents(), agents_store.list_skills()
    live = sum(1 for a in agents if a.get("deployed"))
    return check(item("skills", "A skill exists", bool(skills), plural(len(skills), "skill") if skills else "None yet"),
                 item("agents", "An agent exists", bool(agents), plural(len(agents), "agent") if agents else "None yet"),
                 item("deployed", "An agent is deployed", live > 0, plural(live, "deployed agent") if live else "None deployed"))


_AGENTS = Step(
    "ai.agents", "ai", "Build a skill and an agent",
    "Skills are reusable instructions and tools. An agent combines a model, tools and skills to do a job, and can be deployed to an endpoint.",
    ("Open AI Gateway, Skills, and create a skill.", "Open Agents and create an agent that uses it.", "Try it in the chat, then deploy it."),
    _agents_check, Where("/ai-gateway?tab=agents", "nav:/ai-gateway"),
    (_link("open_skills", "Open skills", "/ai-gateway?tab=skills", "Create a skill."), _link("open_agents", "Open agents", "/ai-gateway?tab=agents", "Create and deploy an agent.")),
    WRITERS, depends_on=("ai.models",), optional=True, minutes=8)


def _search_check() -> Check:
    emb = _usable(providers.EMBEDDING)
    indexes = vector_store.list_indexes()
    ready = sum(1 for i in indexes if i["status"] == "ready")
    return check(item("embedding", "An embedding model is enabled", bool(emb), plural(len(emb), "embedding model") if emb else "None in AI Gateway"),
                 item("index", "An AI Search index is ready", ready > 0, plural(ready, "ready index", "ready indexes") if ready else "None ready yet"),
                 note="A local Ollama embedding model also works for indexes but is not counted here.")


_SEARCH = Step(
    "ai.search", "ai", "Build an AI Search index",
    "AI Search finds documents and table rows by meaning. Agents and Vyx use it to look things up.",
    ("Add an embedding model in AI Gateway.", "Open AI Search and create an index from a table column or uploaded documents.", "Wait until it is ready, then run a test query."),
    _search_check, Where("/compute/ai-search"),
    (_link("open_search", "Open AI Search", "/compute/ai-search", "Create an index and test queries."),
     _link("add_embedding", "Add an embedding model", "/ai-gateway/create", "Embedding models are added in AI Gateway.")),
    ("catalog.write", "admin.manage"), depends_on=("ai.models",), optional=True, minutes=6)


# ------------------------------------------------------------------------------------------------------------------------------------------------ Document Intelligence

def _docintel_models_check() -> Check:
    from app.docintel.models_adapter import provider_is_local
    allow = bool(settings_store.get_settings()["docintel.allow_external_models"])
    chat = _usable(providers.CHAT)
    provs = {p["id"]: p for p in ai_store.list_providers()}
    ok = [m for m in chat if allow or provider_is_local(provs.get(m["provider_id"]))]
    return check(item("model", "A chat model may read documents", bool(ok), plural(len(ok), "usable model") if ok else "None allowed yet"),
                 note="External models are allowed." if allow else "Only models on this machine may read documents, because external models are off.")


_DOCINTEL_MODELS = Step(
    "ai.docintel_models", "ai", "Choose which models may read documents",
    "Document text can be private. By default it only goes to models on this machine. Allow external models only if your policy lets documents leave.",
    ("Add a local model with Ollama, or allow external models.", "Allowing external models sends document text to your cloud providers.", "Check the AI governance template agrees."),
    _docintel_models_check, Where("/docintel", "nav:/docintel"),
    (_setting_action("allow_external", "Allow external models", "docintel.allow_external_models", True, "admin.manage",
                     "Document Intelligence may send document text to cloud providers in AI Gateway.", "allowed",
                     "settings.update", confirm="Document text will be sent to the cloud providers you added.", external=True),
     _link("add_models", "Add models", "/ai-gateway/create", "Add a local or cloud model.")),
    ("admin.manage",), depends_on=("ai.models",), goals=("docs",), docs=(Doc("docintel", "Settings and privacy", anchor("Settings and privacy")),), minutes=3)


def _docintel_privacy_check() -> Check:
    s = settings_store.get_settings()
    days = int(s["docintel.retention_days"])
    return check(item("encrypt", "Stored documents are encrypted", bool(s["docintel.encrypt_at_rest"]), "On" if s["docintel.encrypt_at_rest"] else "Off"),
                 item("retention", "Documents are purged after a set time", days > 0, f"{days} days" if days else "Kept until deleted"))


def _set_retention(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    days = params.get("days")
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 36500:
        raise StepError(422, "days must be a whole number from 1 to 36500.")
    before = int(settings_store.get_settings()["docintel.retention_days"])
    if before == days:
        return ActionResult(changed=False, message=f"Already {days} days.")
    _set_setting("docintel.retention_days", days)
    ctx.audit("settings.update", "workspace", "docintel.retention_days", None, {"docintel.retention_days": {"from": before, "to": days}})
    return ActionResult(message=f"Documents are now purged after {days} days.")


def _clear_retention(ctx: Ctx, params: dict[str, Any]) -> None:
    ctx.require("admin.manage")
    _set_setting("docintel.retention_days", 0)


_DOCINTEL_PRIVACY = Step(
    "ai.docintel_privacy", "ai", "Protect stored documents",
    "Uploaded documents and their parsed text stay on disk. Encrypt them and decide how long to keep them.",
    ("Turn on encryption of stored documents.", "Set how many days documents are kept, or keep them until deleted.", "A project can set its own period."),
    _docintel_privacy_check, Where("/docintel", "nav:/docintel"),
    (_setting_action("encrypt_docs", "Encrypt stored documents", "docintel.encrypt_at_rest", True, "admin.manage", "Documents stored from now on are encrypted at rest.",
                     "on", "settings.update"),
     Action("set_retention", "Set retention", "form", _set_retention, ("admin.manage",),
            (Field("days", "Keep documents for (days)", "number", required=True, default=365, help="Older documents and parsed text are purged."),),
            description="Stored documents are purged after this many days.", confirm="Documents older than this will be purged for good.",
            example={"days": 365}, undo=_clear_retention)),
    ("admin.manage",), depends_on=("ai.docintel_models",), goals=("docs",), optional=True, docs=(Doc("docintel", "Settings and privacy", anchor("Settings and privacy")),), minutes=2)


def _docintel_projects() -> list[dict[str, Any]]:
    from app.stores import docintel as store
    return store.list_projects()


def _docintel_project_check() -> Check:
    projects = _docintel_projects()
    return check(item("projects", "A Document Intelligence project exists", bool(projects), plural(len(projects), "project") if projects else "None yet"))


def _create_project(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    from pydantic import ValidationError

    from app.docintel import service
    from app.docintel.errors import DocIntelError
    from app.docintel.models import ProjectIn
    from app.governance.context import as_principal
    from app.stores import docintel as store
    ctx.require("docintel.manage")
    name = _text(params, "name", 80, required=True)
    try:
        body = ProjectIn(name=name, description=_text(params, "description", 1000))
    except ValidationError as e:
        raise StepError(422, "name is not a valid project name: " + str(e.errors()[0].get("msg", ""))) from e
    if store.find_project(name):
        return ActionResult(changed=False, message="Already created.")
    try:
        with as_principal(ctx.principal):
            record = service.create_project(body)
    except DocIntelError as e:
        raise StepError(e.status, e.message) from e
    return ActionResult(message=f"Project {record.name} was created.", data={"project": record.name})


def _delete_project(ctx: Ctx, params: dict[str, Any]) -> None:
    from app.docintel import runtime, service
    from app.governance.context import as_principal
    from app.stores import docintel as store
    ctx.require("docintel.manage")
    row = store.find_project(_text(params, "name", 80, required=True))
    if row is None:
        return

    async def go() -> None:
        with as_principal(ctx.principal):
            await service.delete_project(row["id"], row["name"])

    runtime.run_sync(go())


_DOCINTEL_PROJECT = Step(
    "ai.docintel_project", "ai", "Create a Document Intelligence project",
    "A project holds your documents, the schemas that say what to extract, policies, review queues and results.",
    ("Open Document Intelligence and choose New project.", "Give it a short name.", "Upload a few sample documents."),
    _docintel_project_check, Where("/docintel", "nav:/docintel"),
    (Action("create_project", "Create a project", "form", _create_project, ("docintel.manage",),
            (Field("name", "Project name", "text", required=True, default="first-project"), Field("description", "Description", "text")),
            description="Creates an empty project. Access starts open to everyone who can use Document Intelligence.",
            example={"name": "first-project"}, undo=_delete_project),
     _link("open_docintel", "Open Document Intelligence", "/docintel", "Upload documents and build schemas.")),
    ("docintel.manage",), depends_on=("ai.docintel_models",), goals=("docs",),
    docs=(Doc("docintel-guide", "Quick start", anchor("Quick start")),), learn=("document-intelligence",), minutes=3)


def _docintel_workflow_check() -> Check:
    from app.stores import docintel as store
    totals = {"schemas": 0, "policies": 0, "queues": 0, "runs": 0}
    for p in _docintel_projects():
        counts = store.project_counts(p["id"])
        for k in totals:
            totals[k] += counts[k]
    return check(item("schema", "A schema says what to extract", totals["schemas"] > 0, plural(totals["schemas"], "schema")),
                 item("policy", "A policy decides what happens next", totals["policies"] > 0, plural(totals["policies"], "policy", "policies")),
                 item("queue", "A review queue catches doubtful cases", totals["queues"] > 0, plural(totals["queues"], "queue")),
                 item("run", "A document has been processed", totals["runs"] > 0, plural(totals["runs"], "run")))


_DOCINTEL_WORKFLOW = Step(
    "ai.docintel_workflow", "ai", "Build the document workflow",
    "A schema, a policy and a review queue turn documents into checked data. A first run proves it works.",
    ("In your project open Schemas and create one, or let Suggest write it.", "Create a policy and a review queue.", "Process a document and check the result.",
     "Try an evaluation set to measure quality."),
    _docintel_workflow_check, Where("/docintel", "nav:/docintel"),
    (_link("open_docintel", "Open Document Intelligence", "/docintel", "Schemas, policies and queues are built inside your project."),),
    ("docintel.manage", "docintel.run"), depends_on=("ai.docintel_project",), goals=("docs",),
    docs=(Doc("docintel-guide", "Schemas", anchor("Schemas")), Doc("docintel-guide", "The review loop", anchor("The review loop"))), learn=("document-intelligence",), minutes=15)


STEPS: tuple[Step, ...] = (_PROVIDER, _MODELS, _ROUTING, _GOVERNANCE, _ENCRYPTION, _SEAL_HISTORY, _KEYS, _KMS, _BREAK_GLASS, _VYX_SPACE, _VYX_WRITES, _MCP, _AGENTS, _SEARCH,
                           _DOCINTEL_MODELS, _DOCINTEL_PRIVACY, _DOCINTEL_PROJECT, _DOCINTEL_WORKFLOW)
