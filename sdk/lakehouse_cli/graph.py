# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`lakehouse graph path|impact`: ask the knowledge graph how assets connect and what a change would break."""
from enum import Enum
from typing import Annotated, Any

import typer

from . import output
from .common import EnvOpt, JsonOpt, ProfileOpt, UrlOpt, open_client, wants_json

app = typer.Typer(help="Explore how tables, views, dashboards and jobs connect.", no_args_is_help=True)


class Direction(str, Enum):
    down = "down"
    up = "up"


class Change(str, Enum):
    drop = "drop"
    rename = "rename"
    type = "type"


def _label(node: dict[str, Any]) -> str:
    return f"{node.get('fqn') or node['name']} ({node['kind']})"


@app.command("path")
def graph_path(
    ctx: typer.Context,
    source: Annotated[str, typer.Argument(help="First asset: catalog.schema.table, a graph id or an unambiguous name.")],
    target: Annotated[str, typer.Argument(help="Second asset.")],
    k: Annotated[int, typer.Option("-k", min=1, max=5, help="How many shortest connections to show.")] = 3,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Show the shortest connections between two assets (data flow first)."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.graph_path(source, target, k=k)
    if wants_json(ctx, as_json):
        output.print_json(result)
        return
    if not result["paths"]:
        output.info(f"No connection found between {source} and {target}. Refresh the graph if one of them was just created.")
        raise typer.Exit(1)
    for i, p in enumerate(result["paths"], 1):
        how = p.get("direction") or p["mode"]
        output.info(f"{i}. {p['mode']}, {p['length']} hop{'' if p['length'] == 1 else 's'}: {how}")
        by_id = {n["id"]: n for n in p["nodes"]}
        output.print_table(["step"], [[f"{_label(by_id[e['subject']])} {str(e.get('label') or e['kind']).lower()} {_label(by_id[e['object']])}"] for e in p["edges"]])


@app.command("impact")
def graph_impact(
    ctx: typer.Context,
    node: Annotated[str, typer.Argument(help="The asset: catalog.schema.table, a graph id or an unambiguous name.")],
    column: Annotated[str | None, typer.Option("--column", help="Simulate changing this column of the table.")] = None,
    direction: Annotated[Direction, typer.Option("--direction", help="down: what depends on it. up: what it depends on.")] = Direction.down,
    change: Annotated[Change, typer.Option("--change", help="The kind of change to simulate.")] = Change.drop,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """List what a change to an asset (or one of its columns) would affect."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.graph_impact(node, column=column, direction=direction.value, change=change.value)
    if wants_json(ctx, as_json):
        output.print_json(result)
        return
    summary = result["summary"]
    output.print_fields([("target", _label(result["target"])), ("direction", result["direction"]), ("change", result["change"]), ("affected", summary["total"]),
                         ("by severity", ", ".join(f"{n} {s}" for s, n in sorted(summary["by_severity"].items())) or None)])
    output.print_table(["distance", "severity", "asset", "why"], [[a["distance"], a["severity"], _label(a["node"]), a["reason"]] for a in result["affected"]])
