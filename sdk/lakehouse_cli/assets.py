# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`lakehouse assets`, `apply`, `promote` and `promotions`: move queries, notebooks, jobs and other assets between environments."""
import json
import sys
from pathlib import Path
from typing import Annotated, Any

import typer

from lakehouse_sdk import Client, ConfirmationRequired, LakehouseError

from . import output
from .common import EXIT_ERROR, EnvOpt, JsonOpt, ProfileOpt, UrlOpt, open_client, wants_json

assets_app = typer.Typer(help="List asset kinds and export assets of an environment as a bundle file.", no_args_is_help=True)
promotions_app = typer.Typer(help="Promotion history and rollback.", no_args_is_help=True)

KindsOpt = Annotated[str, typer.Option("--kinds", help="Comma separated asset kinds (see `lakehouse assets kinds`), or 'all'.")]


def _kind_ids(lh: Client, kinds: str) -> list[str]:
    wanted = [k.strip() for k in kinds.split(",") if k.strip()]
    if wanted == ["all"]:
        return [k["id"] for k in lh.asset_kinds()]
    if not wanted:
        raise typer.BadParameter("name at least one kind", param_hint="--kinds")
    return wanted


def _load_json(path: Path, what: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise LakehouseError(f"cannot read {what} {path}: {e}") from e


@assets_app.command("kinds")
def assets_kinds(ctx: typer.Context, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """The kinds of asset that can be exported, applied and promoted."""
    with open_client(ctx, url, env, profile) as lh:
        kinds = lh.asset_kinds()
    output.print_records(kinds, ["id", "label", "description"], as_json=wants_json(ctx, as_json))


@assets_app.command("export")
def assets_export(
    ctx: typer.Context,
    kinds: KindsOpt,
    output_file: Annotated[Path | None, typer.Option("--output", "-o", dir_okay=False, help="Bundle file to write. Default: standard output.")] = None,
    only: Annotated[list[str] | None, typer.Option("--only", help="Export just this asset, as kind:name. Repeat for several.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None,
) -> None:
    """Write the selected environment's assets to a JSON bundle that `lakehouse apply` can load elsewhere. Secrets are never included."""
    names: dict[str, list[str]] = {}
    for item in only or []:
        kind, sep, name = item.partition(":")
        if not sep or not name:
            raise typer.BadParameter(f"'{item}' is not kind:name", param_hint="--only")
        names.setdefault(kind, []).append(name)
    with open_client(ctx, url, env, profile) as lh:
        items = lh.assets_export(_kind_ids(lh, kinds), names or None)
    text = json.dumps({"items": items}, indent=2, ensure_ascii=False) + "\n"
    if output_file is None:
        sys.stdout.write(text)
        return
    output_file.write_text(text, encoding="utf-8")
    output.info(f"Wrote {len(items)} asset{'' if len(items) == 1 else 's'} to {output_file}")


def _print_results(results: list[dict[str, Any]], as_json: bool) -> None:
    output.print_records(results, ["kind", "name", "status", "error"], as_json=as_json)


def apply(
    ctx: typer.Context,
    bundle: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True, help="Bundle file from `lakehouse assets export`: {\"items\": [...], \"mapping\": {...}}.")],
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Report what would be created or updated without writing anything.")] = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Apply a bundle of assets to the selected environment. Safe to repeat: unchanged assets stay untouched."""
    data = _load_json(bundle, "bundle")
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list) or not all(isinstance(i, dict) and {"kind", "name"} <= i.keys() for i in items):
        raise LakehouseError(f"{bundle} is not a bundle: expected a list of items with kind, name and payload")
    mapping = data.get("mapping") if isinstance(data, dict) else None
    with open_client(ctx, url, env, profile) as lh:
        results = lh.assets_apply(items, mapping=mapping, dry_run=dry_run)
    _print_results(results, wants_json(ctx, as_json))
    if any(r["status"] == "failed" for r in results):
        raise typer.Exit(EXIT_ERROR)


def promote(
    ctx: typer.Context,
    source: Annotated[str, typer.Option("--from", help="Source environment slug.")],
    target: Annotated[str, typer.Option("--to", help="Target environment slug.")],
    kinds: KindsOpt,
    preview: Annotated[bool, typer.Option("--preview", help="Only show what would change (new, changed or unchanged), nothing is recorded.")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Run the promotion without writing; it is recorded in the history.")] = False,
    only: Annotated[list[str] | None, typer.Option("--only", help="Promote just this asset, as kind:name. Repeat for several.")] = None,
    mapping_file: Annotated[Path | None, typer.Option("--mapping", exists=True, dir_okay=False, readable=True,
                                                       help="JSON file that rewrites names for the target: {\"catalog\": {\"dev\": \"prod\"}, \"schema\": {...}, \"engine\": {...}, \"warehouse\": {...}, \"text\": [{\"find\": \"..\", \"replace\": \"..\"}]}.")] = None,
    confirm: Annotated[str | None, typer.Option("--confirm", help="Type the target's name when it is protected and asks for confirmation.")] = None,
    note: Annotated[str, typer.Option("--note", help="A note kept with the promotion.")] = "",
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Promote assets from one environment to another (for example dev to prod), with the option to preview first."""
    mapping = _load_json(mapping_file, "mapping") if mapping_file else None
    selected = []
    for item in only or []:
        kind, sep, name = item.partition(":")
        if not sep or not name:
            raise typer.BadParameter(f"'{item}' is not kind:name", param_hint="--only")
        selected.append({"kind": kind, "name": name})
    with open_client(ctx, url, env, profile) as lh:
        kind_ids = _kind_ids(lh, kinds)
        if preview:
            result = lh.promote_preview(source, target, kind_ids, mapping=mapping)
            shown = [i for i in result["items"] if not selected or {"kind": i["kind"], "name": i["name"]} in selected]
            counts = {s: sum(1 for i in shown if i["status"] == s) for s in ("new", "changed", "unchanged")}
            if wants_json(ctx, as_json):
                output.print_json({**result, "items": shown, "counts": counts})
                return
            _print_results(shown, False)
            for e in result.get("excluded", []):
                output.info(f"not promoted: {e['kind']}:{e['name']}: {e['reason']}")
            output.info(f"{counts['new']} new, {counts['changed']} changed, {counts['unchanged']} unchanged")
            return
        try:
            result = lh.promote(source, target, kind_ids, mapping=mapping, selected=selected or None, dry_run=dry_run, confirm=confirm, note=note)
        except ConfirmationRequired as e:
            if confirm or not sys.stdin.isatty():
                raise LakehouseError(f"{e.detail} Pass --confirm {e.required or target}.") from e
            typed = typer.prompt(f"Type '{e.required or target}' to promote into it")
            result = lh.promote(source, target, kind_ids, mapping=mapping, selected=selected or None, dry_run=dry_run, confirm=typed, note=note)
    if wants_json(ctx, as_json):
        output.print_json(result)
    else:
        _print_results(result["results"], False)
        output.info(f"promotion {result['id']}: {result['status']}" + ("; roll it back with `lakehouse promotions rollback " + result["id"] + "`" if result["rollback_available"] else ""))
    if result["status"] in ("failed", "partial"):
        raise typer.Exit(EXIT_ERROR)


@promotions_app.command("list")
def promotions_list(
    ctx: typer.Context,
    limit: Annotated[int, typer.Option("--limit", "-n", min=1, max=500, help="How many to show.")] = 20,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Recent promotions, newest first."""
    with open_client(ctx, url, env, profile) as lh:
        rows = lh.promotions(limit)
    output.print_records(rows, ["id", "ts", "actor", "source", "target", "status", "rollback_available"], as_json=wants_json(ctx, as_json))


@promotions_app.command("rollback")
def promotions_rollback(
    ctx: typer.Context,
    promotion_id: Annotated[str, typer.Argument(help="Promotion id from `lakehouse promotions list`.")],
    confirm: Annotated[str | None, typer.Option("--confirm", help="The target's name, when it is protected.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Restore what a promotion overwrote and remove what it created."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.promotion_rollback(promotion_id, confirm=confirm)
    if wants_json(ctx, as_json):
        output.print_json(result)
        return
    _print_results(result.get("results", []), False)
    output.info(f"promotion {promotion_id} rolled back")
