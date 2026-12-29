# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`lakehouse ai-governance templates|apply|unassign|effective|test-prompt|activity|keys`: AI policies, prompt tests and encryption of AI content from a terminal or a CI job."""
import sys
from enum import Enum
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml

from lakehouse_sdk import LakehouseError
from lakehouse_sdk.ai_governance import scope_of

from . import output
from .common import EXIT_ERROR, EnvOpt, JsonOpt, ProfileOpt, UrlOpt, open_client, wants_json

app = typer.Typer(help="AI policies (templates and where they apply), prompt tests, AI activity and the encryption of AI content.", no_args_is_help=True)
templates_app = typer.Typer(help="List, show, export, import, compare and roll back governance templates.", no_args_is_help=True)
activity_app = typer.Typer(help="What the AI guard allowed, redacted and blocked. Metadata only.", no_args_is_help=True)
keys_app = typer.Typer(help="Encryption of AI content: status, key rotation, migration of older content and the check that nothing is stored in clear.", no_args_is_help=True)
app.add_typer(templates_app, name="templates")
app.add_typer(activity_app, name="activity")
app.add_typer(keys_app, name="keys")

STDIN = "-"
DEFAULT_ACTIVITY_DAYS = 7


class DocFormat(str, Enum):
    yaml = "yaml"
    json = "json"


WorkspaceFlag = Annotated[bool, typer.Option("--workspace", help="The whole workspace.")]
SpaceOpt = Annotated[str | None, typer.Option("--space", help="A Vyx space id.")]
AgentOpt = Annotated[str | None, typer.Option("--agent", help="An agent name.")]
EndpointOpt = Annotated[str | None, typer.Option("--endpoint", help="A gateway endpoint alias.")]
YesOpt = Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation.")]


def _target(workspace: bool, space: str | None, agent: str | None, endpoint: str | None) -> dict[str, Any]:
    """Exactly one of the target options as the keyword arguments of the SDK; anything else is a usage error."""
    try:
        kind, value = scope_of(workspace=workspace, space=space, agent=agent, endpoint=endpoint)
    except LakehouseError as e:
        raise typer.BadParameter(str(e)) from e
    return {"workspace": True} if kind == "workspace" else {kind: value}


def _confirm(yes: bool, question: str) -> None:
    if yes:
        return
    if not (sys.stdin.isatty() and typer.confirm(question)):
        raise typer.BadParameter("confirm with --yes", param_hint="--yes")


def _read_text(source: str) -> str:
    if source == STDIN:
        return sys.stdin.read()
    try:
        return Path(source).read_text(encoding="utf-8")
    except OSError as e:
        raise LakehouseError(f"cannot read {source}: {e}") from e


def _template_row(t: dict[str, Any]) -> dict[str, Any]:
    return {**t, "kind": "built-in" if t.get("builtin") else "custom", "version": t.get("current_version")}


def _scope_text(kind: str | None, scope_id: str | None) -> str:
    return "default" if kind == "default" else "workspace" if scope_id == "*" else f"{kind} {scope_id}"


# ------------------------------------------------------------------------------------------------ templates


@templates_app.command("list")
def templates_list(ctx: typer.Context, archived: Annotated[bool, typer.Option("--archived", help="Include archived templates.")] = False,
                   url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """List templates with their kind, current version and how many scopes use each."""
    with open_client(ctx, url, env, profile) as lh:
        items = lh.ai_governance.templates(include_archived=archived)
    output.print_records([_template_row(t) for t in items], ["name", "kind", "version", "in_use", "description"], as_json=wants_json(ctx, as_json))


@templates_app.command("show")
def templates_show(ctx: typer.Context, name: Annotated[str, typer.Argument(help="Template name or id.")], url: UrlOpt = None, env: EnvOpt = None,
                   profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Show one template: its current version in plain sentences (`--json` has the full body)."""
    with open_client(ctx, url, env, profile) as lh:
        t = lh.ai_governance.template(name)
    if wants_json(ctx, as_json):
        output.print_json(t)
        return
    current = t.get("current") or {}
    output.print_fields([("name", t["name"]), ("id", t["id"]), ("kind", "built-in" if t.get("builtin") else "custom"), ("version", t.get("current_version")),
                         ("used by", f"{t.get('in_use', 0)} scope(s)"), ("description", t.get("description") or None), ("changed", f"{current.get('created_at')} by {current.get('created_by')}")])
    for sentence in current.get("summary") or []:
        sys.stdout.write(f"  {sentence}\n")


@templates_app.command("export")
def templates_export(
    ctx: typer.Context, name: Annotated[str, typer.Argument(help="Template name or id.")],
    fmt: Annotated[DocFormat, typer.Option("--format", "-f", help="yaml or json.")] = DocFormat.yaml,
    version: Annotated[int | None, typer.Option("--version", help="A past version. Default: the current one.")] = None,
    out: Annotated[Path | None, typer.Option("--output", "-o", help="Write here. Default: print to standard output.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None,
) -> None:
    """Write one template version as a document you can keep in git and import into another workspace."""
    with open_client(ctx, url, env, profile) as lh:
        text = lh.ai_governance.template_export(name, fmt=fmt.value, version=version)
    if out is None:
        sys.stdout.write(text)
    else:
        out.write_text(text, encoding="utf-8")
        output.info(f"Wrote {name} to {out}.")


@templates_app.command("import")
def templates_import(
    ctx: typer.Context, file: Annotated[str, typer.Argument(help="Document written by `templates export`, or - for standard input.")],
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Show what would change and write nothing.")] = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Create a custom template, or add a version to the one of the same name. Importing the same document twice changes nothing."""
    document = _read_text(file)
    with open_client(ctx, url, env, profile) as lh:
        r = lh.ai_governance.template_import(document, dry_run=dry_run)
    if wants_json(ctx, as_json):
        output.print_json(r)
        return
    output.print_fields([("template", r["name"]), ("result", r["status"]), ("version", r.get("version")), ("dry run", "yes" if r.get("dry_run") else "no")])
    output.print_records(r.get("diff") or [], ["label", "before", "after"], as_json=False)
    output.info("Dry run: nothing changed." if dry_run else {"created": "Created.", "updated": "Saved as a new version.", "unchanged": "Nothing changed: the template already matches."}.get(r["status"], ""))


@templates_app.command("diff")
def templates_diff(
    ctx: typer.Context, name: Annotated[str, typer.Argument(help="Template name or id.")],
    from_version: Annotated[int, typer.Option("--from", min=1, help="The older version.")], to_version: Annotated[int, typer.Option("--to", min=1, help="The newer version.")],
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """What differs between two versions of a template."""
    with open_client(ctx, url, env, profile) as lh:
        r = lh.ai_governance.template_diff(name, from_version, to_version)
    if wants_json(ctx, as_json):
        output.print_json(r)
        return
    output.print_records(r.get("changes") or [], ["label", "before", "after", "plain"], as_json=False)
    if not r.get("changes"):
        output.info(f"Versions {from_version} and {to_version} are the same.")


@templates_app.command("rollback")
def templates_rollback(
    ctx: typer.Context, name: Annotated[str, typer.Argument(help="Template name or id.")], to: Annotated[int, typer.Option("--to", min=1, help="The version to restore.")],
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Make an old version current again. This adds a new version; history is never rewritten."""
    with open_client(ctx, url, env, profile) as lh:
        t = lh.ai_governance.template_rollback(name, to)
    if wants_json(ctx, as_json):
        output.print_json(t)
    else:
        output.info(f"'{t['name']}' is now at version {t['current_version']} with the content of version {to}.")


# ------------------------------------------------------------------------------------------------ where a template applies


@app.command("apply")
def apply(
    ctx: typer.Context, template: Annotated[str, typer.Option("--template", "-t", help="Template name or id.")],
    workspace: WorkspaceFlag = False, space: SpaceOpt = None, agent: AgentOpt = None, endpoint: EndpointOpt = None,
    pin: Annotated[int | None, typer.Option("--pin", min=1, help="Fix the target to this version instead of following the latest.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Use a template for the workspace, or override it for one space, agent or gateway endpoint. Applying what is already applied changes nothing."""
    target = _target(workspace, space, agent, endpoint)
    with open_client(ctx, url, env, profile) as lh:
        r = lh.ai_governance.template_assign(template, pinned_version=pin, **target)
    if wants_json(ctx, as_json):
        output.print_json(r)
    else:
        output.info(f"{_scope_text(r['scope_kind'], r['scope_id'])} uses '{r['template_name']}' ({'pinned to version ' + str(r['pinned_version']) if r.get('pinned_version') else 'latest version'}).")


@app.command("unassign")
def unassign(
    ctx: typer.Context, workspace: WorkspaceFlag = False, space: SpaceOpt = None, agent: AgentOpt = None, endpoint: EndpointOpt = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Remove a target's own assignment: it follows the next scope up (endpoint, agent, space, workspace, then the built-in default)."""
    target = _target(workspace, space, agent, endpoint)
    with open_client(ctx, url, env, profile) as lh:
        r = lh.ai_governance.template_unassign(**target)
    if wants_json(ctx, as_json):
        output.print_json(r)
    else:
        output.info("Removed." if r.get("removed") else "There was no assignment there.")


@app.command("effective")
def effective(
    ctx: typer.Context, space: SpaceOpt = None, agent: AgentOpt = None, endpoint: EndpointOpt = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """The policy that applies for a space, agent and endpoint (all optional), where it comes from and in plain sentences."""
    with open_client(ctx, url, env, profile) as lh:
        r = lh.ai_governance.effective(space=space, agent=agent, endpoint=endpoint)
    if wants_json(ctx, as_json):
        output.print_json(r)
        return
    output.print_fields([("template", f"{r['template_name']} v{r['version']}"), ("comes from", r["source"]), ("pinned", r.get("pinned_version"))])
    for sentence in r.get("summary") or []:
        sys.stdout.write(f"  {sentence}\n")
    rows = [{"scope": _scope_text(c["scope_kind"], c.get("scope_id")), "template": c.get("template_name"), "version": c.get("version"), "winner": "yes" if c.get("winner") else ""}
            for c in r.get("chain") or [] if c.get("considered")]
    output.print_records(rows, ["scope", "template", "version", "winner"], as_json=False)


# ------------------------------------------------------------------------------------------------ test a prompt


@app.command("test-prompt")
def test_prompt(
    ctx: typer.Context, text: Annotated[str, typer.Argument(help="The prompt to test, or - to read it from standard input.")],
    template: Annotated[str | None, typer.Option("--template", "-t", help="Test against this template instead of the one that applies.")] = None,
    file: Annotated[Path | None, typer.Option("--file", help="Test against an unsaved policy body in this YAML or JSON file.")] = None,
    model: Annotated[str | None, typer.Option("--model", "-m", help="A gateway model alias, to see whether the policy lets it answer.")] = None,
    space: SpaceOpt = None, agent: AgentOpt = None, endpoint: EndpointOpt = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Dry run: what the policy decides for a prompt (allow, warn, redact or block), what it found, the redacted text and which models may answer. No model is called.
    Exit code 1 when the decision is block."""
    if template and file:
        raise typer.BadParameter("give --template or --file, not both.")
    body = None
    if file is not None:
        try:
            body = yaml.safe_load(file.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as e:
            raise LakehouseError(f"cannot read {file}: {e}") from e
        if not isinstance(body, dict):
            raise LakehouseError(f"{file} is not a policy body: expected a mapping.")
    prompt = sys.stdin.read() if text == STDIN else text
    if not prompt.strip():
        raise typer.BadParameter("the prompt is empty.", param_hint="TEXT")
    with open_client(ctx, url, env, profile) as lh:
        r = lh.ai_governance.test_prompt([prompt], template=template, body=body, model=model, space=space, agent=agent, endpoint=endpoint)
    if wants_json(ctx, as_json):
        output.print_json(r)
    else:
        policy = r.get("policy") or {}
        output.print_fields([("decision", r["decision"]), ("reasons", "; ".join(r.get("reasons") or []) or None),
                             ("policy", f"{policy.get('template')} v{policy.get('version')} ({policy.get('source')})" if policy else None)])
        findings = r.get("findings") or []
        output.print_records(findings, ["entity", "start", "end", "score"], as_json=False, title=f"{len(findings)} finding{'' if len(findings) == 1 else 's'}")
        for redacted in r.get("redacted_texts") or []:
            sys.stdout.write(f"\nredacted text:\n{redacted}\n")
        output.print_records([{**m, "eligible": "yes" if m.get("eligible") else "no"} for m in r.get("models") or []], ["alias", "class", "provider", "eligible", "reason"],
                             as_json=False, title="models")
    if r["decision"] == "block":
        raise typer.Exit(EXIT_ERROR)


# ------------------------------------------------------------------------------------------------ activity


@activity_app.command("summary")
def activity_summary(
    ctx: typer.Context, days: Annotated[int, typer.Option("--days", min=1, max=366, help="How many days back.")] = DEFAULT_ACTIVITY_DAYS,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Calls, tokens and the guard's decisions over the last days, by model, template and source. Needs ai.activity.read."""
    with open_client(ctx, url, env, profile) as lh:
        r = lh.ai_governance.activity_summary(days=days)
    if wants_json(ctx, as_json):
        output.print_json(r)
        return
    pre = r.get("preflight_ms") or {}
    output.print_fields([("period", f"last {r['days']} day(s)"), ("calls", r["calls"]), ("tokens in", r["tokens_in"]), ("tokens out", r["tokens_out"]),
                         ("guard time", f"avg {pre.get('avg')} ms, p95 {pre.get('p95')} ms"), ("review queue", f"{r.get('review_open', 0)} open")])
    output.print_table(["decision", "calls"], list((r.get("by_decision") or {}).items()), title="decisions")
    for title, key in (("models", "by_model"), ("templates", "by_template"), ("sources", "by_source")):
        output.print_records(r.get(key) or [], ["key", "calls", "tokens_in", "tokens_out"], as_json=False, title=title)
    output.print_records(r.get("blocked_reasons") or [], ["key", "count"], as_json=False, title="why calls were stopped or changed")
    output.print_records(r.get("entities") or [], ["key", "count"], as_json=False, title="sensitive data found")


# ------------------------------------------------------------------------------------------------ keys


def _job_text(job: dict[str, Any]) -> str:
    if job.get("state") in (None, "none"):
        return "none"
    return f"{job.get('kind')} {job['state']}, {job.get('percent', 0)}%" + (" (dry run)" if job.get("dry_run") else "")


@keys_app.command("status")
def keys_status(ctx: typer.Context, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Sealing switches, key provider and its health, data key versions, rows sealed and still in clear per store, and the re-seal job."""
    with open_client(ctx, url, env, profile) as lh:
        s = lh.ai_governance.protection_status()
    if wants_json(ctx, as_json):
        output.print_json(s)
        return
    provider = s.get("provider") or {}
    health = provider.get("health") or {}
    output.print_fields([("sealing new content", "on" if s.get("enabled") else "off"), ("AI query history", "sealed" if s.get("seal_query_history") else "in clear"),
                         ("provider", f"{provider.get('label')} ({'healthy' if health.get('ok') else 'unhealthy: ' + str(health.get('detail'))})"),
                         ("master key", s.get("master_key_ref")), ("current data key", s.get("current_version")),
                         ("people with keys", s.get("subjects")), ("erased people", s.get("erased_subjects")), ("job", _job_text((s.get("rotation") or {}).get("job") or {}))])
    output.print_records(s.get("data_keys") or [], ["version", "state", "provider", "rows", "created_at", "retired_at"], as_json=False, title="data keys")
    output.print_records(s.get("stores") or [], ["name", "label", "sealed", "plaintext"], as_json=False, title="stores")


@keys_app.command("rotate-data")
def keys_rotate_data(ctx: typer.Context, yes: YesOpt = False, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Create the next data key version: new content uses it at once and older content is re-sealed in the background. Needs a password session."""
    _confirm(yes, "Rotate the data key now? Older content is re-sealed in the background.")
    with open_client(ctx, url, env, profile) as lh:
        r = lh.ai_governance.rotate_data_key()
    if wants_json(ctx, as_json):
        output.print_json(r)
    else:
        output.info(f"Data key version {r['version']} {'created' if r['created'] else 'was already in progress'}. Re-seal job: {_job_text(r.get('job') or {})}.")


@keys_app.command("rotate-master")
def keys_rotate_master(
    ctx: typer.Context, retire_old: Annotated[bool, typer.Option("--retire-old", help="Also drop old master key versions that nothing uses any more (local provider).")] = False,
    yes: YesOpt = False, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Rotate the provider's master key and re-wrap every data key under it. Content is not rewritten. Needs a password session."""
    _confirm(yes, "Rotate the master key now?")
    with open_client(ctx, url, env, profile) as lh:
        r = lh.ai_governance.rotate_master_key(retire_old=retire_old)
    if wants_json(ctx, as_json):
        output.print_json(r)
    else:
        done = "already current" if r.get("already") else f"{r.get('rewrapped')} keys re-wrapped"
        retired = f", {len(r['retired'])} old version(s) retired" if r.get("retired") else ""
        output.info(f"Master key {r['key_ref']}: {done}{retired}.")


@keys_app.command("verify")
def keys_verify(
    ctx: typer.Context, marker: Annotated[str | None, typer.Option("--marker", help="Also search the stores and raw database files for this text.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Check that no store holds AI content in clear and, with --marker, that the text is found nowhere on disk. Exit code 1 when something is found."""
    with open_client(ctx, url, env, profile) as lh:
        r = lh.ai_governance.verify(marker=marker)
    if wants_json(ctx, as_json):
        output.print_json(r)
    else:
        output.print_fields([("result", "clean" if r["ok"] else "plaintext found"), ("files scanned", r.get("scanned_files")), ("bytes scanned", r.get("scanned_bytes")),
                             ("incomplete", "yes" if r.get("incomplete") else "no")])
        output.print_table(["target", "plaintext rows"], [(k, n) for k, n in (r.get("plaintext_rows_by_target") or {}).items() if n], title="plaintext rows")
        if r.get("marker_hits"):
            output.print_records([{"where": h} for h in r["marker_hits"]], ["where"], as_json=False, title="marker found in")
        for e in r.get("errors") or []:
            output.info(f"error: {e}")
    if not r["ok"]:
        raise typer.Exit(EXIT_ERROR)


@keys_app.command("migrate")
def keys_migrate(
    ctx: typer.Context, dry_run: Annotated[bool, typer.Option("--dry-run", help="Only count what would be sealed.")] = False,
    reseal: Annotated[bool, typer.Option("--reseal", help="Re-seal content under the current key version instead of sealing plaintext.")] = False,
    yes: YesOpt = False, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Seal AI content that was stored before encryption was on (or re-seal older key versions). A running job is returned, never doubled."""
    kind = "reseal" if reseal else "migrate"
    if not dry_run:
        _confirm(yes, f"Start the {kind} job? It rewrites stored AI content in batches.")
    with open_client(ctx, url, env, profile) as lh:
        job = lh.ai_governance.migrate(kind=kind, dry_run=dry_run)
    if wants_json(ctx, as_json):
        output.print_json(job)
        return
    output.print_fields([("job", job.get("id")), ("state", job.get("state")), ("kind", job.get("kind")), ("dry run", "yes" if job.get("dry_run") else "no"), ("progress", f"{job.get('percent', 0)}%")])
    output.print_records([{"target": k, **v} for k, v in (job.get("targets") or {}).items()], ["target", "state", "done", "total", "plaintext", "sealed"], as_json=False, title="targets")
