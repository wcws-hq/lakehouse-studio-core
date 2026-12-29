# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`lakehouse catalog ls|describe`."""
from typing import Annotated, Any

import typer

from . import output
from .common import EnvOpt, JsonOpt, ProfileOpt, UrlOpt, open_client, wants_json

app = typer.Typer(help="Browse catalogs, schemas and tables.", no_args_is_help=True)

EngineOpt = Annotated[str | None, typer.Option("--engine", help="Catalog engine. Default: the environment's.")]


@app.command("ls")
def ls(
    ctx: typer.Context,
    path: Annotated[str | None, typer.Argument(help="catalog or catalog.schema. Leave out to list catalogs.")] = None,
    engine: EngineOpt = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """List catalogs, the schemas of a catalog, or the tables, views, volumes and functions of a schema."""
    with open_client(ctx, url, env, profile) as lh:
        entries = lh.catalog_list(path, engine=engine)
    output.print_records(entries, ["name", "kind", "owner", "comment"], as_json=wants_json(ctx, as_json))


def _scalars(info: dict[str, Any], keys: list[str]) -> list[tuple[str, Any]]:
    return [(k, info.get(k)) for k in keys if info.get(k) not in (None, "", [])]


def _tag(tag: Any) -> str:
    if isinstance(tag, dict):
        key, value = tag.get("key"), tag.get("value")
        return f"{key}={value}" if value else str(key)
    return str(tag)


@app.command("describe")
def describe(
    ctx: typer.Context,
    fqn: Annotated[str, typer.Argument(help="Full name: catalog, catalog.schema or catalog.schema.table (or volume, function).")],
    engine: EngineOpt = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Show the details of a catalog object: owner, comment, and the columns of a table."""
    with open_client(ctx, url, env, profile) as lh:
        info = lh.catalog_describe(fqn, engine=engine)
    if wants_json(ctx, as_json):
        output.print_json(info)
        return
    kind = info["kind"]
    output.print_fields(_scalars(info, ["fqn", "kind", "table_type", "owner", "comment", "engine", "data_source", "storage", "size_bytes", "created", "modified"]))
    if info.get("tags"):
        output.print_fields([("tags", ", ".join(_tag(t) for t in info["tags"]))])
    if kind in ("table", "view"):
        output.print_table(["#", "column", "type", "nullable", "comment"],
                           [[c.get("position"), c["name"], c.get("type"), c.get("nullable"), c.get("comment")] for c in info.get("columns", [])])
    elif kind == "catalog":
        output.print_table(["schema", "tables", "views", "volumes", "functions", "owner"],
                           [[s["name"], s["tables"], s["views"], s["volumes"], s["functions"], s.get("owner")] for s in info["schemas"]])
    elif kind == "schema":
        rows = [[t["name"], str(t["kind"]).lower(), t.get("owner")] for t in info["tables"]]
        rows += [[v["name"], "volume", v.get("owner")] for v in info["volumes"]] + [[f["name"], "function", f.get("owner")] for f in info["functions"]]
        output.print_table(["name", "kind", "owner"], rows)
