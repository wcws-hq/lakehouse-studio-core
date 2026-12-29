# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`lakehouse docintel ...`: Document Intelligence from a terminal or a CI job.

Exit codes are the CLI's usual ones (0 ok, 1 error, 2 usage, 3 authentication) plus 4: an evaluation missed its quality gate."""
import json
import sys
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml

from lakehouse_sdk import Client, LakehouseError
from lakehouse_sdk.docintel import GATE_METRICS, KINDS

from . import output
from .common import EXIT_ERROR, EXIT_GATE, EnvOpt, JsonOpt, ProfileOpt, UrlOpt, open_client, wants_json

app = typer.Typer(help="Parse, extract from, classify and route documents; manage schemas, taxonomies and policies as files; review, evaluate and batch.", no_args_is_help=True)
project_app = typer.Typer(help="Projects group documents, configurations, review queues and results.", no_args_is_help=True)
review_app = typer.Typer(help="Work through the review queue: take the next item, accept it or correct it.", no_args_is_help=True)
eval_app = typer.Typer(help="Measure quality against labeled examples and gate a release on it.", no_args_is_help=True)
batch_app = typer.Typer(help="Process a whole folder, table or list of documents with progress, retries and limits.", no_args_is_help=True)
app.add_typer(project_app, name="project")
app.add_typer(review_app, name="review")
app.add_typer(eval_app, name="eval")
app.add_typer(batch_app, name="batch")

ProjectOpt = Annotated[str | None, typer.Option("--project", "-P", help="Project name or id.")]
ProjectArg = Annotated[str, typer.Argument(help="Project name or id.")]

_CONFIG_FILES = (".yaml", ".yml", ".json")


# ---------------------------------------------------------------------------------------------------- helpers

def _value(text: str) -> Any:
    """`450.5` is a number, `true` a boolean, `[1, 2]` a list; anything that is not JSON stays text."""
    try:
        return json.loads(text)
    except ValueError:
        return text


def _pairs(items: list[str], option: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise typer.BadParameter(f"'{item}' is not name=value", param_hint=option)
        out[key] = _value(value)
    return out


def _short(value: Any, width: int = 48) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str) if isinstance(value, (dict, list)) else "" if value is None else str(value)
    return text if len(text) <= width else text[: width - 1] + "..."


def _pct(value: Any) -> str:
    return "-" if not isinstance(value, (int, float)) else f"{value:.2f}"


def _table(columns: list[str], rows: list[list[Any]], *, title: str | None = None) -> None:
    """A table whose empty cells are a dash (the plain `NULL` of a query result means something else here)."""
    output.print_table(columns, rows, title=title, null="-")


def _load_file(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise LakehouseError(f"cannot read {path}: {e.strerror or e}") from e
    try:
        return json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
    except (ValueError, yaml.YAMLError) as e:
        raise LakehouseError(f"{path} is not valid {'JSON' if path.suffix == '.json' else 'YAML'}: {e}") from e


def _dump_yaml(value: Any) -> str:
    class Dumper(yaml.SafeDumper):
        pass

    def text(dumper: yaml.SafeDumper, data: str) -> Any:  # a multi-line prompt reads as a block, not as one escaped line
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|" if "\n" in data else None)

    Dumper.add_representer(str, text)
    return yaml.dump(value, Dumper=Dumper, sort_keys=False, allow_unicode=True, default_flow_style=False, width=120)


def _write(text: str, dest: Path | None) -> None:
    """To a file (written under a temporary name and renamed when complete) or, without one, to standard output."""
    if dest is None or str(dest) == "-":
        sys.stdout.write(text)
        return
    tmp = dest.with_name(dest.name + ".part")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(dest)


def _config_ref(lh: Client, kind: str, ref: str, project: str | None) -> str:
    """`name`, `name@1.2.0` or an id as the "<id>[@version]" the API takes."""
    name, sep, version = ref.partition("@")
    cfg = lh.docintel.find_config(kind, name, project=project)
    return cfg["id"] + (f"@{version}" if sep else "")


def _doc_project(lh: Client, document: str, project: str | None) -> str | None:
    return project or lh.docintel.document(document).get("project_id")


def _print_run(run: dict[str, Any]) -> None:
    """A run in a form a person can read: what it concluded, the extracted values and the decision."""
    output.print_fields([("run", f"{run['id']}  {run['status']}"), ("document", run.get("document_id")),
                         ("error", (run.get("error") or {}).get("message")),
                         ("tokens", None if not run.get("usage") else f"{run['usage'].get('tokens_in', 0)} in, {run['usage'].get('tokens_out', 0)} out, {run['usage'].get('pages', 0)} pages")])
    label = ((run.get("classification") or {}).get("labels") or [{}])[0]
    if label:
        output.print_fields([("label", f"{label.get('label')} ({_pct(label.get('confidence'))})")])
    fields = (run.get("extraction") or {}).get("fields") or {}
    if fields:
        _table(["field", "value", "confidence", "status"], [[n, _short(f.get("normalized_value", f.get("value"))), _pct(f.get("confidence")), f.get("status")] for n, f in fields.items()])
    decision = run.get("decision") or {}
    if decision:
        output.print_fields([("decision", decision.get("outcome")), ("why", decision.get("explanation") or None)])
        if decision.get("actions"):
            _table(["action", "rule", "executed", "reason"], [[a["action"]["type"], a.get("rule_id"), a.get("executed"), _short(a.get("reason"))] for a in decision["actions"]])
    if run.get("review_item_ids"):
        output.print_fields([("review items", ", ".join(run["review_item_ids"]))])


# ---------------------------------------------------------------------------------------------------- projects

@project_app.command("list")
def project_list(ctx: typer.Context, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """The projects you may see, with how much is in each."""
    with open_client(ctx, url, env, profile) as lh:
        projects = lh.docintel.projects()
    rows = [{"name": p["name"], "id": p["id"], **{k: p.get("counts", {}).get(k) for k in ("documents", "schemas", "taxonomies", "policies", "open_reviews")}} for p in projects]
    if wants_json(ctx, as_json):
        output.print_json(projects)
    else:
        output.print_records(rows, ["name", "id", "documents", "schemas", "taxonomies", "policies", "open_reviews"], as_json=False)


@project_app.command("show")
def project_show(ctx: typer.Context, project: ProjectArg, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """One project with its settings."""
    with open_client(ctx, url, env, profile) as lh:
        found = lh.docintel.find_project(project)
    if wants_json(ctx, as_json):
        output.print_json(found)
    else:
        output.print_fields([("name", found["name"]), ("id", found["id"]), ("description", found.get("description") or None), ("counts", found.get("counts"))])
        sys.stdout.write("\n" + _dump_yaml({"settings": found["settings"]}))


@project_app.command("create")
def project_create(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="Project name (unique).")],
    description: Annotated[str, typer.Option("--description", "-d", help="What the project is for.")] = "",
    settings: Annotated[Path | None, typer.Option("--settings", help="YAML or JSON file with the project settings (parse, extract, defaults, retention ...).")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Create a project."""
    body = _load_file(settings) if settings else {}
    with open_client(ctx, url, env, profile) as lh:
        created = lh.docintel.create_project(name, description=description, settings=body)
    if wants_json(ctx, as_json):
        output.print_json(created)
    else:
        output.info(f"Created project '{created['name']}'.")
        sys.stdout.write(f"{created['id']}\n")


@project_app.command("defaults")
def project_defaults(
    ctx: typer.Context, project: ProjectArg,
    schema: Annotated[str | None, typer.Option("--schema", help="Default schema (name or id), used when a run names none.")] = None,
    taxonomy: Annotated[str | None, typer.Option("--taxonomy", help="Default taxonomy.")] = None,
    policy: Annotated[str | None, typer.Option("--policy", help="Default policy.")] = None,
    queue: Annotated[str | None, typer.Option("--queue", help="Default review queue.")] = None,
    route: Annotated[list[str] | None, typer.Option("--route", help="Schema to use for a classification label, as label=schema. Repeat for several.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Set what `process` uses when nothing is named. Configurations follow their latest version; what you leave out is kept."""
    labels = {k: str(v) for k, v in _pairs(route or [], "--route").items()}
    if not any((schema, taxonomy, policy, queue, labels)):
        raise typer.BadParameter("give at least one of --schema, --taxonomy, --policy, --queue or --route")
    with open_client(ctx, url, env, profile) as lh:
        updated = lh.docintel.set_defaults(project, schema=schema, taxonomy=taxonomy, policy=policy, queue=queue, label_schemas=labels or None)
    if wants_json(ctx, as_json):
        output.print_json(updated)
    else:
        output.info(f"Updated the defaults of '{updated['name']}'.")


@project_app.command("delete")
def project_delete(
    ctx: typer.Context,
    project: ProjectArg,
    confirm: Annotated[str | None, typer.Option("--confirm", help="The project's exact name. Asked for in a terminal when left out.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None,
) -> None:
    """Delete a project with its documents, files, results, configurations, queues, evaluations and batches. This cannot be undone."""
    with open_client(ctx, url, env, profile) as lh:
        found = lh.docintel.find_project(project)
        if confirm is None:
            if not sys.stdin.isatty():
                raise typer.BadParameter(f"type the project name '{found['name']}' with --confirm", param_hint="--confirm")
            confirm = typer.prompt(f"This deletes '{found['name']}' and everything in it. Type its name to confirm")
        lh.docintel.delete_project(found["id"], confirm=confirm)
    output.info(f"Deleted project '{found['name']}'.")


# ---------------------------------------------------------------------------------------------------- documents

@app.command("documents")
def documents(
    ctx: typer.Context, project: ProjectArg,
    search: Annotated[str | None, typer.Option("--search", "-q", help="Only documents whose file name contains this text.")] = None,
    status: Annotated[str | None, typer.Option("--status", help="stored, parsing, parsed, failed or purged.")] = None,
    needs_review: Annotated[bool, typer.Option("--needs-review", help="Only documents whose latest run waits for a person.")] = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """List the documents of a project with the outcome of their latest run."""
    with open_client(ctx, url, env, profile) as lh:
        docs = lh.docintel.documents(project, q=search, status=status, needs_review=True if needs_review else None)
    if wants_json(ctx, as_json):
        output.print_json(docs)
        return
    rows = [{"id": d["id"], "filename": d["filename"], "pages": d.get("pages"), "status": d["status"], "label": (d.get("latest") or {}).get("label"),
             "outcome": (d.get("latest") or {}).get("outcome"), "review": "yes" if (d.get("latest") or {}).get("needs_review") else None} for d in docs]
    output.print_records(rows, ["id", "filename", "pages", "status", "label", "outcome", "review"], as_json=False)


def _files(paths: list[Path], recursive: bool) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        if p.is_dir():
            out.extend(sorted(x for x in (p.rglob("*") if recursive else p.iterdir()) if x.is_file() and not x.name.startswith(".")))
        elif p.is_file():
            out.append(p)
        else:
            raise typer.BadParameter(f"{p} is not a file or folder", param_hint="PATHS")
    return out


@app.command("upload")
def upload(
    ctx: typer.Context, project: ProjectArg,
    paths: Annotated[list[Path], typer.Argument(help="Files, or folders whose files are uploaded.")],
    label: Annotated[list[str] | None, typer.Option("--label", "-l", help="A label to put on the documents. Repeat for several.")] = None,
    meta: Annotated[list[str] | None, typer.Option("--meta", help="Metadata as name=value. Repeat for several.")] = None,
    recursive: Annotated[bool, typer.Option("--recursive", "-r", help="Also upload the files in subfolders of a folder.")] = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Store files as documents of a project. The same content twice is stored once. Exits 1 if any file was refused."""
    files, metadata = _files(paths, recursive), _pairs(meta or [], "--meta")
    if not files:
        raise typer.BadParameter("there are no files to upload", param_hint="PATHS")
    results: list[dict[str, Any]] = []
    failed = 0
    with open_client(ctx, url, env, profile) as lh:
        for f in files:
            try:
                results.append(lh.docintel.upload(project, f, metadata=metadata, labels=label or []))
            except LakehouseError as e:
                failed += 1
                output.info(f"{f}: {getattr(e, 'detail', None) or e}")
    if wants_json(ctx, as_json):
        output.print_json(results)
    else:
        output.print_records([{"id": d["id"], "filename": d["filename"], "pages": d.get("pages"), "size": d.get("size"), "status": d["status"]} for d in results],
                             ["id", "filename", "pages", "size", "status"], as_json=False)
    if failed:
        raise typer.Exit(EXIT_ERROR)


# ---------------------------------------------------------------------------------------------------- operations

@app.command("parse")
def parse(
    ctx: typer.Context,
    document: Annotated[str, typer.Argument(help="Document id.")],
    strategy: Annotated[str, typer.Option("--strategy", help="auto, fast (text only), layout or ocr.")] = "auto",
    reparse: Annotated[bool, typer.Option("--reparse", help="Ignore the cache and parse again.")] = False,
    markdown: Annotated[bool, typer.Option("--markdown", help="Print the parsed document as markdown.")] = False,
    text: Annotated[bool, typer.Option("--text", help="Print the parsed document as plain text.")] = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Parse a document (pages, text, tables, layout). The result is cached by file content and options."""
    options = {"strategy": strategy, "reparse": reparse}
    with open_client(ctx, url, env, profile) as lh:
        result = lh.docintel.parse(document, options=options, include_document=False)
        if markdown or text:
            body = lh.docintel.read_document(document, "markdown" if markdown else "text")
            sys.stdout.write(body if body.endswith("\n") else body + "\n")
            return
    if wants_json(ctx, as_json):
        output.print_json(result)
    else:
        summary = result.get("summary", result)
        output.print_fields([("document", document), ("pages", summary.get("page_count")), ("language", summary.get("language")), ("parser", f"{summary.get('parser')} {summary.get('parser_version')}".strip()),
                             ("strategy", summary.get("strategy")), ("cached", summary.get("cached")), ("run", result.get("run_id"))])


@app.command("extract")
def extract(
    ctx: typer.Context,
    document: Annotated[str, typer.Argument(help="Document id.")],
    schema: Annotated[str, typer.Option("--schema", "-s", help="Schema name, name@1.2.0 or id.")],
    project: ProjectOpt = None,
    engine: Annotated[str | None, typer.Option("--engine", help="auto, rules (no model), llm or hybrid.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Extract structured fields from a document against a schema."""
    with open_client(ctx, url, env, profile) as lh:
        ref = _config_ref(lh, "schema", schema, _doc_project(lh, document, project))
        result = lh.docintel.extract(document, ref, options={"engine": engine} if engine else None)
    if wants_json(ctx, as_json):
        output.print_json(result)
    else:
        _table(["field", "value", "confidence", "status"], [[n, _short(f.get("normalized_value", f.get("value"))), _pct(f.get("confidence")), f.get("status")] for n, f in result["fields"].items()])


@app.command("classify")
def classify(
    ctx: typer.Context,
    document: Annotated[str, typer.Argument(help="Document id.")],
    taxonomy: Annotated[str, typer.Option("--taxonomy", "-t", help="Taxonomy name, name@1.2.0 or id.")],
    project: ProjectOpt = None,
    engine: Annotated[str | None, typer.Option("--engine", help="auto, llm, embedding, local or ensemble.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Classify a document against a taxonomy."""
    with open_client(ctx, url, env, profile) as lh:
        ref = _config_ref(lh, "taxonomy", taxonomy, _doc_project(lh, document, project))
        result = lh.docintel.classify(document, ref, options={"engine": engine} if engine else None)
    if wants_json(ctx, as_json):
        output.print_json(result)
    else:
        _table(["label", "confidence"], [[x["label"], _pct(x.get("confidence"))] for x in result["labels"]], title=f"engine {result.get('engine')}" + (", unknown" if result.get("unknown") else ""))


@app.command("decide")
def decide(
    ctx: typer.Context,
    policy: Annotated[str, typer.Option("--policy", "-p", help="Policy name, name@1.2.0 or id.")],
    facts: Annotated[Path | None, typer.Option("--facts", help="YAML or JSON file with the facts (label, fields, confidence ...). `-` reads standard input.")] = None,
    run: Annotated[str | None, typer.Option("--run", help="Use the results of this run.")] = None,
    document: Annotated[str | None, typer.Option("--document", help="Use the latest run of this document.")] = None,
    project: ProjectOpt = None,
    execute: Annotated[bool, typer.Option("--execute", help="Carry the actions out. Without it the decision is only explained.")] = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Apply a decision policy to facts, a run or a document and explain which rules fired."""
    if sum(x is not None for x in (facts, run, document)) != 1:
        raise typer.BadParameter("give exactly one of --facts, --run or --document")
    body = None
    if facts is not None:
        body = yaml.safe_load(sys.stdin.read()) if str(facts) == "-" else _load_file(facts)
    with open_client(ctx, url, env, profile) as lh:
        ref = _config_ref(lh, "policy", policy, project)
        result = lh.docintel.decide(ref, facts=body, run=run, document=document, project=project, execute=execute)
    if wants_json(ctx, as_json):
        output.print_json(result)
        return
    output.print_fields([("outcome", result["outcome"]), ("why", result.get("explanation") or None), ("executed", execute)])
    if result.get("actions"):
        _table(["action", "rule", "reason"], [[a["action"]["type"], a.get("rule_id"), _short(a.get("reason"))] for a in result["actions"]])


@app.command("process")
def process(
    ctx: typer.Context,
    targets: Annotated[list[str], typer.Argument(help="Files to upload and process, or ids of documents already in the project.")],
    project: Annotated[str, typer.Option("--project", "-P", help="Project name or id.")],
    schema: Annotated[str | None, typer.Option("--schema", help="Schema to use instead of the project's default.")] = None,
    taxonomy: Annotated[str | None, typer.Option("--taxonomy", help="Taxonomy to use instead of the project's default.")] = None,
    policy: Annotated[str | None, typer.Option("--policy", help="Policy to use instead of the project's default.")] = None,
    skip: Annotated[list[str] | None, typer.Option("--skip", help="Leave a step out: classify, extract or decide. Repeat for several.")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Decide without carrying out actions or creating review items.")] = False,
    reuse: Annotated[bool, typer.Option("--reuse/--no-reuse", help="Return an earlier identical run instead of running again.")] = True,
    wait: Annotated[bool, typer.Option("--wait/--no-wait", help="Follow queued runs until they end. With --no-wait the run id is printed.")] = True,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Parse, classify, extract and decide for files or documents with the project's defaults. Exits 1 if any run did not succeed."""
    runs: list[dict[str, Any]] = []
    with open_client(ctx, url, env, profile) as lh:
        options: dict[str, Any] = {"dry_run": dry_run, "reuse": reuse, "skip": skip or []}
        for kind, ref, key in (("schema", schema, "schema_ref"), ("taxonomy", taxonomy, "taxonomy_ref"), ("policy", policy, "policy_ref")):
            if ref:
                options[key] = {"id": (r := _config_ref(lh, kind, ref, project)).partition("@")[0], "version": r.partition("@")[2] or None}
        for target in targets:
            as_file = Path(target).is_file()
            if not as_file and not target.startswith("doc_"):
                raise typer.BadParameter(f"'{target}' is neither a file nor a document id", param_hint="TARGETS")
            runs.append(lh.docintel.process(project, path=target if as_file else None, document=None if as_file else target, options=options, wait=wait,
                                            on_update=None if wants_json(ctx, as_json) else _progress()))
    if wants_json(ctx, as_json):
        output.print_json(runs[0] if len(runs) == 1 else runs)
    elif not wait:
        for r in runs:
            sys.stdout.write(f"{r['id']}\n")
    else:
        for i, r in enumerate(runs):
            if i:
                sys.stdout.write("\n")
            _print_run(r)
    if wait and any(r["status"] not in ("succeeded", "needs_review") for r in runs):
        raise typer.Exit(EXIT_ERROR)


def _progress() -> Any:
    seen: dict[str, str | None] = {"status": None}

    def show(run: dict[str, Any]) -> None:
        step = (run.get("progress") or {}).get("step")
        label = f"{run['status']}" + (f" ({step})" if step else "")
        if label != seen["status"]:
            seen["status"] = label
            output.info(f"run {run['id']}: {label}")

    return show


# ---------------------------------------------------------------------------------------------------- configurations as files

def _config_app(kind: str, plural: str) -> typer.Typer:
    sub = typer.Typer(help=f"List, pull and push {plural} as YAML files, with versions, diffs and rollback.", no_args_is_help=True)
    title = kind

    @sub.command("list")
    def list_(ctx: typer.Context, project: ProjectOpt = None, search: Annotated[str | None, typer.Option("--search", "-q", help="Only names that contain this text.")] = None,
              url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
        with open_client(ctx, url, env, profile) as lh:
            rows = lh.docintel.configs(kind, project=project, q=search)
            owners = {p["id"]: p["name"] for p in lh.docintel.projects()}
        if wants_json(ctx, as_json):
            output.print_json(rows)
            return
        output.print_records([{"name": c["name"], "project": owners.get(c.get("project_id")), "version": (c.get("latest") or {}).get("version"), "versions": c.get("version_count"),
                               "id": c["id"]} for c in rows], ["name", "project", "version", "versions", "id"], as_json=False)

    @sub.command("pull")
    def pull(ctx: typer.Context, name: Annotated[str, typer.Argument(help=f"{title.capitalize()} name or id.")], project: ProjectOpt = None,
             version: Annotated[str | None, typer.Option("--version", "-v", help="A version such as 1.2.0. Default: the latest.")] = None,
             out: Annotated[Path | None, typer.Option("--output", "-o", help="File to write (.yaml, .yml or .json). Default: standard output.")] = None,
             url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None) -> None:
        with open_client(ctx, url, env, profile) as lh:
            doc = lh.docintel.pull_config(kind, name, project=project, version=version)
        _write(json.dumps(doc, indent=2, ensure_ascii=False) + "\n" if out and out.suffix == ".json" else _dump_yaml(doc), out)
        if out:
            output.info(f"Wrote {out} ({title} '{doc['name']}' {doc['version']}).")

    @sub.command("push")
    def push(ctx: typer.Context, paths: Annotated[list[Path], typer.Argument(help="Files, or folders whose .yaml, .yml and .json files are pushed.")], project: ProjectOpt = None,
             bump: Annotated[str, typer.Option("--bump", help="Next version when the body changed: auto (major for removals and changes that can break results, minor for additions, else patch), major, minor or patch.")] = "auto",
             version: Annotated[str | None, typer.Option("--version", help="An explicit next version, such as 2.0.0. Must be greater than the latest.")] = None,
             changelog: Annotated[str | None, typer.Option("--changelog", "-m", help="What changed. Default: the file's `changelog`, else written from the diff.")] = None,
             dry_run: Annotated[bool, typer.Option("--dry-run", help="Validate and report what would happen, change nothing.")] = False,
             url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
        files = [f for p in paths for f in (sorted(x for x in p.iterdir() if x.suffix in _CONFIG_FILES) if p.is_dir() else [p])]
        if not files:
            raise typer.BadParameter("there are no files to push", param_hint="PATHS")
        results, failed = [], 0
        with open_client(ctx, url, env, profile) as lh:
            for f in files:
                try:
                    doc = _load_file(f)
                    if not isinstance(doc, dict):
                        raise LakehouseError(f"{f} must hold a mapping with kind, name and body")
                    if doc.get("kind", kind) != kind:
                        raise LakehouseError(f"{f} is a {doc.get('kind')} file; use `lakehouse docintel {KINDS[doc['kind']]} push` for it" if doc.get("kind") in KINDS else f"{f} has an unknown kind '{doc.get('kind')}'")
                    results.append({**lh.docintel.push_config({**doc, "kind": kind}, project=project, bump=bump, version=version, changelog=changelog, dry_run=dry_run), "file": str(f)})
                except LakehouseError as e:
                    failed += 1
                    results.append({"file": str(f), "action": "failed", "error": getattr(e, "detail", None) or str(e)})
        if wants_json(ctx, as_json):
            output.print_json(results)
        else:
            output.print_records([{"file": r["file"], "name": r.get("name"), "action": ("would be " if dry_run and r["action"] != "failed" else "") + r["action"], "version": r.get("version"), "error": r.get("error")}
                                  for r in results], ["file", "name", "action", "version", "error"], as_json=False)
        if failed:
            raise typer.Exit(EXIT_ERROR)

    @sub.command("versions")
    def versions(ctx: typer.Context, name: Annotated[str, typer.Argument(help=f"{title.capitalize()} name or id.")], project: ProjectOpt = None,
                 url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
        with open_client(ctx, url, env, profile) as lh:
            cfg = lh.docintel.find_config(kind, name, project=project)
            rows = lh.docintel.versions(kind, cfg["id"])
        output.print_records([{"version": v["version"], "created_by": v.get("created_by"), "created_at": v.get("created_at"), "changelog": _short(v.get("changelog"), 60),
                               "hash": (v.get("content_hash") or "")[:12]} for v in rows] if not wants_json(ctx, as_json) else rows,
                             ["version", "created_by", "created_at", "changelog", "hash"], as_json=wants_json(ctx, as_json))

    @sub.command("diff")
    def diff(ctx: typer.Context, name: Annotated[str, typer.Argument(help=f"{title.capitalize()} name or id.")], from_version: Annotated[str, typer.Argument(help="Older version.")],
             to_version: Annotated[str, typer.Argument(help="Newer version.")], project: ProjectOpt = None,
             url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
        with open_client(ctx, url, env, profile) as lh:
            d = lh.docintel.diff(kind, lh.docintel.find_config(kind, name, project=project)["id"], from_version, to_version)
        if wants_json(ctx, as_json):
            output.print_json(d)
            return
        output.print_fields([("from", d["from_version"]), ("to", d["to_version"]), ("breaking", d.get("breaking")), ("suggested bump", d.get("suggested_bump"))])
        _table(["change", "path", "from", "to", "breaking"], [[c["op"], c["path"], _short(c.get("from")), _short(c.get("to")), "yes" if c.get("breaking") else None] for c in d.get("changes", [])])

    @sub.command("rollback")
    def rollback(ctx: typer.Context, name: Annotated[str, typer.Argument(help=f"{title.capitalize()} name or id.")], to_version: Annotated[str, typer.Argument(help="The version whose content to bring back.")],
                 project: ProjectOpt = None, changelog: Annotated[str, typer.Option("--changelog", "-m", help="Why.")] = "",
                 url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None) -> None:
        with open_client(ctx, url, env, profile) as lh:
            made = lh.docintel.rollback(kind, lh.docintel.find_config(kind, name, project=project)["id"], to_version, changelog=changelog)
        output.info(f"{title.capitalize()} '{name}': {to_version} is now also the latest content, as version {made['version']}.")

    @sub.command("validate")
    def validate(ctx: typer.Context, paths: Annotated[list[Path], typer.Argument(help="Files to check.")],
                 url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None) -> None:
        failed = 0
        with open_client(ctx, url, env, profile) as lh:
            for f in paths:
                try:
                    doc = _load_file(f)
                    lh.docintel.validate(kind, doc["body"] if isinstance(doc, dict) and "body" in doc else doc)
                    output.info(f"{f}: ok")
                except (LakehouseError, KeyError) as e:
                    failed += 1
                    output.info(f"{f}: {getattr(e, 'detail', None) or e}")
        if failed:
            raise typer.Exit(EXIT_ERROR)

    @sub.command("delete")
    def delete(ctx: typer.Context, name: Annotated[str, typer.Argument(help=f"{title.capitalize()} name or id.")], project: ProjectOpt = None,
               yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask.")] = False,
               url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None) -> None:
        if not yes and not (sys.stdin.isatty() and typer.confirm(f"Delete {title} '{name}' with all its versions?")):
            raise typer.BadParameter("confirm with --yes", param_hint="--yes")
        with open_client(ctx, url, env, profile) as lh:
            lh.docintel.delete_config(kind, lh.docintel.find_config(kind, name, project=project)["id"])
        output.info(f"Deleted {title} '{name}'.")

    texts = {
        "list": "List {plural}: a project's own and the workspace level ones.",
        "pull": "Write a {title} as a file you can keep in git and `push` back.",
        "push": "Create or update {plural} from files. An unchanged body does nothing, so this is safe to run on every commit; a changed one becomes a new version. Exits 1 if any file failed.",
        "versions": "The versions of a {title}, newest first.",
        "diff": "What changed between two versions of a {title}, and whether it can change existing results.",
        "rollback": "Bring an earlier version's content back as a new version. History is never rewritten.",
        "validate": "Check {plural} files against the server's rules without saving. Exits 1 if any is invalid.",
        "delete": "Delete a {title} with all its versions. Refused while a project still uses it as a default. Past results keep their recorded version.",
    }
    for command in sub.registered_commands:
        command.help = texts[command.name].format(title=title, plural=plural)

    return sub


for _kind, _plural in KINDS.items():
    app.add_typer(_config_app(_kind, _plural), name=_plural)


# ---------------------------------------------------------------------------------------------------- review

def _print_item(detail: dict[str, Any]) -> None:
    item, doc = detail["item"], detail.get("document") or {}
    output.print_fields([("item", item["id"]), ("status", item["status"]), ("priority", item["priority"]), ("due", item.get("due_at")), ("assignee", item.get("assignee")),
                         ("document", f"{doc.get('id')}  {doc.get('filename')}" if doc else item.get("document_id")), ("reason", item.get("reason") or None), ("version", item["version"])])
    proposed = item.get("proposed") or {}
    if proposed.get("labels"):
        output.print_fields([("labels", ", ".join(f"{x['label']} ({_pct(x.get('confidence'))})" if isinstance(x, dict) and "label" in x else str(x) for x in (proposed["labels"] if isinstance(proposed["labels"], list) else [proposed["labels"]])))])
    fields = proposed.get("fields") or {}
    if fields:
        _table(["field", "value", "confidence"], [[n, _short(f.get("normalized_value", f.get("value")) if isinstance(f, dict) else f), _pct(f.get("confidence")) if isinstance(f, dict) else "-"]
                                                   for n, f in fields.items()])


@review_app.command("list")
def review_list(
    ctx: typer.Context, project: ProjectArg,
    queue: Annotated[str | None, typer.Option("--queue", "-Q", help="Queue name or id.")] = None,
    status: Annotated[str | None, typer.Option("--status", help="open, in_review, accepted, corrected, rejected, escalated or closed.")] = None,
    open_only: Annotated[bool, typer.Option("--open", help="Only items still waiting for a decision.")] = False,
    mine: Annotated[bool, typer.Option("--mine", help="Only items assigned to you.")] = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Review items in the order to take them: priority, due date, age."""
    with open_client(ctx, url, env, profile) as lh:
        items = lh.docintel.review_items(project, queue=queue, status=status, open_only=open_only, mine=mine, limit=500)
    output.print_records(items if wants_json(ctx, as_json) else [{"id": i["id"], "status": i["status"], "priority": i["priority"], "assignee": i.get("assignee"), "due": i.get("due_at"),
                                                                  "reason": _short(i.get("reason"), 50)} for i in items],
                         ["id", "status", "priority", "assignee", "due", "reason"], as_json=wants_json(ctx, as_json))


@review_app.command("next")
def review_next(
    ctx: typer.Context, project: ProjectArg,
    queue: Annotated[str | None, typer.Option("--queue", "-Q", help="Queue name or id.")] = None,
    mine: Annotated[bool, typer.Option("--mine", help="Only items assigned to you.")] = False,
    claim: Annotated[bool, typer.Option("--claim", help="Assign the item to you and mark it in review, so nobody else takes it.")] = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Show the item to review next with what the run proposed. Prints nothing (and `null` with --json) when the queue is empty."""
    with open_client(ctx, url, env, profile) as lh:
        detail = lh.docintel.review_next(project, queue=queue, mine=mine, claim=claim)
    if wants_json(ctx, as_json):
        output.print_json(detail)
    elif detail is None:
        output.info("Nothing is waiting for review.")
    else:
        _print_item(detail)


def _acted(ctx: typer.Context, item: dict[str, Any], as_json: bool, verb: str) -> None:
    if wants_json(ctx, as_json):
        output.print_json(item)
    else:
        output.info(f"Review item {item['id']}: {verb} (now {item['status']}).")


@review_app.command("accept")
def review_accept(
    ctx: typer.Context, item: Annotated[str, typer.Argument(help="Review item id.")],
    comment: Annotated[str, typer.Option("--comment", "-m", help="A note for the audit trail.")] = "",
    expected_version: Annotated[int | None, typer.Option("--expected-version", help="Fail unless the item is still at this version (printed by `review next`).")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Accept what the run proposed."""
    with open_client(ctx, url, env, profile) as lh:
        done = lh.docintel.review_action(item, "accept", expected_version=expected_version, comment=comment or None)
    _acted(ctx, done, as_json, "accepted")


@review_app.command("correct")
def review_correct(
    ctx: typer.Context, item: Annotated[str, typer.Argument(help="Review item id.")],
    set_: Annotated[list[str] | None, typer.Option("--set", help="A corrected field as name=value (a number, true, or text). Repeat for several.")] = None,
    label: Annotated[list[str] | None, typer.Option("--label", help="The right label (its full path). Repeat for several.")] = None,
    comment: Annotated[str, typer.Option("--comment", "-m", help="A note for the audit trail.")] = "",
    expected_version: Annotated[int | None, typer.Option("--expected-version", help="Fail unless the item is still at this version.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Correct values and/or labels. Corrections become training, calibration and evaluation data."""
    if not set_ and not label:
        raise typer.BadParameter("give at least one --set name=value or --label")
    corrections = _pairs(set_ or [], "--set")
    with open_client(ctx, url, env, profile) as lh:
        done: dict[str, Any] | None = None
        version = expected_version
        if corrections:
            done = lh.docintel.review_action(item, "correct_value", expected_version=version, corrections=corrections, comment=comment or None)
            version = None
        if label:
            done = lh.docintel.review_action(item, "correct_label", expected_version=version, labels=label, comment=comment or None)
    _acted(ctx, done or {}, as_json, "corrected")


@review_app.command("reject")
def review_reject(
    ctx: typer.Context, item: Annotated[str, typer.Argument(help="Review item id.")],
    comment: Annotated[str, typer.Option("--comment", "-m", help="Why.")] = "",
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Reject the document: it is not processed further."""
    with open_client(ctx, url, env, profile) as lh:
        done = lh.docintel.review_action(item, "reject", comment=comment or None)
    _acted(ctx, done, as_json, "rejected")


@review_app.command("queues")
def review_queues(ctx: typer.Context, project: ProjectArg, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """The review queues of a project with how many items wait in each."""
    with open_client(ctx, url, env, profile) as lh:
        queues = lh.docintel.queues(project)
    output.print_records(queues if wants_json(ctx, as_json) else [{"name": q["name"], "id": q["id"], "priority": q["default_priority"], "sla_hours": q.get("sla_hours"),
                                                                   "open": (q.get("counts") or {}).get("open"), "overdue": (q.get("counts") or {}).get("overdue")} for q in queues],
                         ["name", "id", "priority", "sla_hours", "open", "overdue"], as_json=wants_json(ctx, as_json))


@review_app.command("create-queue")
def review_create_queue(
    ctx: typer.Context, project: ProjectArg, name: Annotated[str, typer.Argument(help="Queue name (unique in the project).")],
    description: Annotated[str, typer.Option("--description", "-d")] = "",
    sla_hours: Annotated[int | None, typer.Option("--sla-hours", min=1, help="Hours until an item is overdue.")] = None,
    priority: Annotated[str, typer.Option("--priority", help="Default priority: low, normal, high or urgent.")] = "normal",
    assignee: Annotated[list[str] | None, typer.Option("--assignee", help="A user name that new items rotate across. Repeat for several.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Create a review queue."""
    with open_client(ctx, url, env, profile) as lh:
        made = lh.docintel.create_queue(project, name, description=description, sla_hours=sla_hours, default_priority=priority, assignees=assignee)
    if wants_json(ctx, as_json):
        output.print_json(made)
    else:
        output.info(f"Created queue '{made['name']}'.")
        sys.stdout.write(f"{made['id']}\n")


# ---------------------------------------------------------------------------------------------------- evaluation

def _gate_settings(**named: float | int | None) -> dict[str, float | int]:
    """The quality thresholds that were given."""
    return {k: v for k, v in named.items() if v is not None and k in GATE_METRICS}


def _metrics_rows(metrics: dict[str, Any], prefix: str = "", depth: int = 0) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for k, v in metrics.items():
        if isinstance(v, bool) or not isinstance(v, (int, float, dict)):
            continue
        if isinstance(v, dict):
            if depth < 1 and k not in ("per_field", "per_label", "confusion"):
                rows.extend(_metrics_rows(v, f"{prefix}{k}.", depth + 1))
        else:
            rows.append([f"{prefix}{k}", round(v, 4) if isinstance(v, float) else v])
    return rows


def _print_gate(gate: dict[str, Any]) -> None:
    _table(["check", "value", "threshold", "result"], [[c["name"], _pct(c.get("value")), c.get("threshold"), "pass" if c.get("passed") else "FAIL"] for c in gate.get("checks", [])],
           title="Quality gate: " + ("passed" if gate["passed"] else "FAILED"))


@eval_app.command("sets")
def eval_sets(ctx: typer.Context, project: ProjectArg, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """The evaluation sets of a project: labeled documents with the thresholds a run must meet."""
    with open_client(ctx, url, env, profile) as lh:
        sets = lh.docintel.eval_sets(project)
    output.print_records(sets if wants_json(ctx, as_json) else [{"name": s["name"], "id": s["id"], "examples": s.get("example_count"), "auto": "yes" if s.get("auto") else None} for s in sets],
                         ["name", "id", "examples", "auto"], as_json=wants_json(ctx, as_json))


@eval_app.command("run")
def eval_run(
    ctx: typer.Context,
    eval_set: Annotated[str, typer.Argument(help="Evaluation set name or id.")],
    project: Annotated[str, typer.Option("--project", "-P", help="Project name or id.")],
    fail_under: Annotated[float | None, typer.Option("--fail-under", min=0, max=1, help="Fail (exit 4) when the primary quality is below this, 0 to 1: field F1 for a set with a schema, label accuracy for a taxonomy only.")] = None,
    min_field_f1: Annotated[float | None, typer.Option("--min-field-f1", min=0, max=1, help="Micro F1 over all fields.")] = None,
    min_field_accuracy: Annotated[float | None, typer.Option("--min-field-accuracy", min=0, max=1)] = None,
    min_label_accuracy: Annotated[float | None, typer.Option("--min-label-accuracy", min=0, max=1)] = None,
    max_ece: Annotated[float | None, typer.Option("--max-ece", min=0, max=1, help="Largest accepted calibration error.")] = None,
    min_citation_precision: Annotated[float | None, typer.Option("--min-citation-precision", min=0, max=1)] = None,
    max_p95_latency_ms: Annotated[int | None, typer.Option("--max-p95-latency-ms", min=1)] = None,
    name: Annotated[str, typer.Option("--name", help="A name for the run, such as the commit.")] = "",
    schema: Annotated[str | None, typer.Option("--schema", help="Evaluate this schema (name, name@1.2.0 or id) instead of the set's.")] = None,
    taxonomy: Annotated[str | None, typer.Option("--taxonomy", help="Evaluate this taxonomy instead of the set's.")] = None,
    engine: Annotated[str | None, typer.Option("--engine", help="Extraction engine: auto, rules, llm or hybrid.")] = None,
    sample: Annotated[int | None, typer.Option("--sample", min=1, help="Only the first N examples.")] = None,
    mlflow: Annotated[bool, typer.Option("--mlflow/--no-mlflow", help="Log the run to MLflow.")] = True,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Run an evaluation and check its quality gate: exit 0 when every threshold is met, 4 when one is missed, 1 when the run failed.

    Thresholds come from the set; the options replace them for this run. In CI: `lakehouse docintel eval run invoices --project Invoices --fail-under 0.9`."""
    with open_client(ctx, url, env, profile) as lh:
        found = lh.docintel.find_eval_set(project, eval_set)
        options: dict[str, Any] = {"name": name or None, "log_to_mlflow": mlflow, "sample": sample, "extract": {"engine": engine} if engine else None}
        for kind, ref, key in (("schema", schema, "schema_ref"), ("taxonomy", taxonomy, "taxonomy_ref")):
            if ref:
                resolved = _config_ref(lh, kind, ref, project)
                options[key] = {"id": resolved.partition("@")[0], "version": resolved.partition("@")[2] or None}
        started = lh.docintel.eval_run_start(found["id"], **options)
        output.info(f"Started evaluation run {started['id']} of '{found['name']}'.")
        run = lh.docintel.eval_wait(started["id"], on_update=_eval_progress())
        if run["status"] != "succeeded":
            raise typer.Exit(_eval_failed(run))
        thresholds = _gate_settings(min_field_f1=min_field_f1, min_field_accuracy=min_field_accuracy, min_label_accuracy=min_label_accuracy, max_ece=max_ece,
                                    min_citation_precision=min_citation_precision, max_p95_latency_ms=max_p95_latency_ms)
        if fail_under is not None:
            thresholds.update(_primary_threshold(found, fail_under, schema, taxonomy, thresholds))
        gate = lh.docintel.eval_gate(run["id"], **thresholds)
    _report_gate(ctx, as_json, run, gate)


def _primary_threshold(eval_set: dict[str, Any], value: float, schema: str | None, taxonomy: str | None, given: dict[str, Any]) -> dict[str, float]:
    """`--fail-under` as the threshold of the set's main metric, unless that metric already has an explicit option."""
    out: dict[str, float] = {}
    if (eval_set.get("schema_ref") or schema) and "min_field_f1" not in given:
        out["min_field_f1"] = value
    if (eval_set.get("taxonomy_ref") or taxonomy) and not (eval_set.get("schema_ref") or schema) and "min_label_accuracy" not in given:
        out["min_label_accuracy"] = value
    if not out and not (eval_set.get("schema_ref") or eval_set.get("taxonomy_ref") or schema or taxonomy):
        raise LakehouseError("the evaluation set has neither a schema nor a taxonomy to measure")
    return out


def _eval_progress() -> Any:
    seen: dict[str, Any] = {"label": None}

    def show(run: dict[str, Any]) -> None:
        progress = run.get("progress") or {}
        label = f"{run['status']}" + (f" {progress.get('done', 0)}/{progress['total']}" if progress.get("total") else "")
        if label != seen["label"]:
            seen["label"] = label
            output.info(f"evaluation {run['id']}: {label}")

    return show


def _eval_failed(run: dict[str, Any]) -> int:
    output.info(f"evaluation {run['id']} {run['status']}" + (f": {(run.get('error') or {}).get('message')}" if run.get("error") else ""))
    return EXIT_ERROR


def _report_gate(ctx: typer.Context, as_json: bool, run: dict[str, Any], gate: dict[str, Any]) -> None:
    if wants_json(ctx, as_json):
        output.print_json({"run": run, "gate": gate})
    else:
        _table(["metric", "value"], _metrics_rows(run.get("metrics") or {}), title=f"evaluation {run['id']}")
        _print_gate(gate)
    if not gate["passed"]:
        raise typer.Exit(EXIT_GATE)


@eval_app.command("gate")
def eval_gate(
    ctx: typer.Context,
    run_id: Annotated[str, typer.Argument(help="Evaluation run id, printed by `eval run`.")],
    min_field_f1: Annotated[float | None, typer.Option("--min-field-f1", min=0, max=1)] = None,
    min_field_accuracy: Annotated[float | None, typer.Option("--min-field-accuracy", min=0, max=1)] = None,
    min_label_accuracy: Annotated[float | None, typer.Option("--min-label-accuracy", min=0, max=1)] = None,
    max_ece: Annotated[float | None, typer.Option("--max-ece", min=0, max=1)] = None,
    min_citation_precision: Annotated[float | None, typer.Option("--min-citation-precision", min=0, max=1)] = None,
    max_p95_latency_ms: Annotated[int | None, typer.Option("--max-p95-latency-ms", min=1)] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Check a finished evaluation run against the set's thresholds again, optionally with different ones. Exit 0 passed, 4 missed."""
    overrides = _gate_settings(min_field_f1=min_field_f1, min_field_accuracy=min_field_accuracy, min_label_accuracy=min_label_accuracy, max_ece=max_ece,
                               min_citation_precision=min_citation_precision, max_p95_latency_ms=max_p95_latency_ms)
    with open_client(ctx, url, env, profile) as lh:
        run = lh.docintel.eval_run(run_id)
        if run["status"] != "succeeded":
            raise typer.Exit(_eval_failed(run))
        gate = lh.docintel.eval_gate(run_id, **overrides)
    _report_gate(ctx, as_json, run, gate)


@eval_app.command("compare")
def eval_compare(ctx: typer.Context, a: Annotated[str, typer.Argument(help="Baseline run id.")], b: Annotated[str, typer.Argument(help="New run id.")],
                 url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None) -> None:
    """Metric changes between two runs of the same project, as JSON."""
    with open_client(ctx, url, env, profile) as lh:
        output.print_json(lh.docintel.eval_compare(a, b))


# ---------------------------------------------------------------------------------------------------- batches

def _batch_line(b: dict[str, Any]) -> str:
    c = b.get("counts") or {}
    return (f"batch {b['id']}: {b['status']}  {c.get('succeeded', 0)} done, {c.get('failed', 0)} failed, {c.get('skipped', 0)} skipped, "
            f"{c.get('review', 0)} to review, {c.get('pending', 0) + c.get('running', 0)} left of {c.get('total', 0)}")


def _batch_progress() -> Any:
    seen: dict[str, Any] = {"line": None}

    def show(b: dict[str, Any]) -> None:
        line = _batch_line(b)
        if line != seen["line"]:
            seen["line"] = line
            output.info(line)

    return show


@batch_app.command("start")
def batch_start(
    ctx: typer.Context, project: ProjectArg,
    volume: Annotated[str | None, typer.Option("--volume", help="A folder of a catalog volume: catalog.schema.volume/folder.")] = None,
    pattern: Annotated[str, typer.Option("--pattern", help="File name pattern inside the folder.")] = "*",
    recursive: Annotated[bool, typer.Option("--recursive/--flat", help="Include subfolders.")] = True,
    table: Annotated[str | None, typer.Option("--table", help="A table whose --column holds volume paths or URLs.")] = None,
    column: Annotated[str | None, typer.Option("--column", help="The column of --table.")] = None,
    where: Annotated[str | None, typer.Option("--where", help="Only rows of --table that match this condition.")] = None,
    documents: Annotated[list[str] | None, typer.Option("--document", help="A document id already in the project. Repeat for several.")] = None,
    name: Annotated[str, typer.Option("--name", help="A name for the batch.")] = "",
    concurrency: Annotated[int | None, typer.Option("--concurrency", min=1, max=16, help="Documents processed at once.")] = None,
    rate_per_minute: Annotated[int | None, typer.Option("--rate-per-minute", min=1, help="Throughput ceiling.")] = None,
    max_items: Annotated[int | None, typer.Option("--max-items", min=1, help="Stop after this many documents.")] = None,
    max_attempts: Annotated[int | None, typer.Option("--max-attempts", min=1, max=8, help="Tries per document.")] = None,
    stop_on_error_rate: Annotated[float | None, typer.Option("--stop-on-error-rate", min=0, max=1, help="Pause when this share of documents fails (checked after 20).")] = None,
    skip_processed: Annotated[bool, typer.Option("--skip-processed/--process-all", help="Skip files that already have a result for the same versions.")] = True,
    wait: Annotated[bool, typer.Option("--wait", help="Follow the batch until it ends; exit 1 if any document failed.")] = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Process a folder, a table of paths or a list of documents through the project."""
    given = [x for x in (volume, table, documents) if x]
    if len(given) != 1:
        raise typer.BadParameter("give exactly one of --volume, --table or --document")
    if table and not column:
        raise typer.BadParameter("--table needs --column")
    source: dict[str, Any] = ({"kind": "volume", "path": volume, "pattern": pattern, "recursive": recursive} if volume
                              else {"kind": "table", "table": table, "column": column, "where": where} if table else {"kind": "documents", "document_ids": documents})
    source["skip_processed"] = skip_processed
    with open_client(ctx, url, env, profile) as lh:
        started = lh.docintel.batch_start(project, source, name=name, concurrency=concurrency, rate_per_minute=rate_per_minute, max_items=max_items, max_attempts=max_attempts,
                                          stop_on_error_rate=stop_on_error_rate)
        final = lh.docintel.batch_wait(started["id"], on_update=_batch_progress()) if wait else started
    if wants_json(ctx, as_json):
        output.print_json(final)
    elif not wait:
        sys.stdout.write(f"{final['id']}\n")
    if wait and (final["status"] != "succeeded" or (final.get("counts") or {}).get("failed")):
        raise typer.Exit(EXIT_ERROR)


@batch_app.command("status")
def batch_status(
    ctx: typer.Context, batch: Annotated[str, typer.Argument(help="Batch id, printed by `batch start`.")],
    wait: Annotated[bool, typer.Option("--wait", help="Follow the batch until it ends; exit 1 if it failed or any document failed.")] = False,
    items: Annotated[bool, typer.Option("--items", help="List the documents that failed.")] = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Where a batch is: counts of done, failed, skipped and waiting documents."""
    with open_client(ctx, url, env, profile) as lh:
        record = lh.docintel.batch_wait(batch, on_update=_batch_progress()) if wait else lh.docintel.batch(batch)
        failed = lh.docintel.batch_items(batch, status="failed") if items else []
    if wants_json(ctx, as_json):
        output.print_json({**record, **({"failed_items": failed} if items else {})})
    else:
        sys.stdout.write(_batch_line(record) + "\n")
        if failed:
            _table(["ref", "attempts", "error"], [[i["ref"], i.get("attempts"), _short((i.get("error") or {}).get("message"), 80)] for i in failed])
    if wait and (record["status"] != "succeeded" or (record.get("counts") or {}).get("failed")):
        raise typer.Exit(EXIT_ERROR)


def _batch_verb(action: str, past: str, summary: str) -> None:
    def command(ctx: typer.Context, batch: Annotated[str, typer.Argument(help="Batch id.")], url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None) -> None:
        with open_client(ctx, url, env, profile) as lh:
            record = lh.docintel.batch_action(batch, action)
        output.info(f"Batch {batch} {past} (now {record['status']}).")

    command.__doc__ = summary
    batch_app.command(action)(command)


for _action, _past, _summary in (("cancel", "cancelled", "Stop a batch. Documents already processed keep their results."),
                                  ("pause", "paused", "Pause a batch; `resume` continues it."),
                                  ("resume", "resumed", "Continue a paused or interrupted batch."),
                                  ("retry", "retrying its failed documents", "Run the failed documents of a batch again.")):
    _batch_verb(_action, _past, _summary)


# ---------------------------------------------------------------------------------------------------- results

@app.command("export")
def export(
    ctx: typer.Context, project: ProjectArg,
    out: Annotated[Path, typer.Option("--output", "-o", help="File to write, or - for standard output.")],
    limit: Annotated[int, typer.Option("--limit", "-n", min=1, max=100000, help="Most rows.")] = 100000,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None,
    as_json: Annotated[bool, typer.Option("--json", help="Write JSON ({columns, rows}) instead of CSV.")] = False,
) -> None:
    """Export the project's results table (read as you, so masks and row filters apply) as CSV, or as JSON with --json."""
    with open_client(ctx, url, env, profile) as lh:
        if as_json:
            data = lh.docintel.results(project, limit=limit)
            text, rows = json.dumps(data, default=str, ensure_ascii=False, indent=2) + "\n", len(data.get("rows") or [])
        else:
            text = lh.docintel.results_csv(project, limit=limit)
            rows = max(text.count(chr(10)) - 1, 0)
    _write(text, out)
    if str(out) != "-":
        output.info(f"Wrote {out} ({rows} rows).")
