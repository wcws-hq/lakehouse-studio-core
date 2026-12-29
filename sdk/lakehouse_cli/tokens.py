# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`lakehouse tokens list|scopes|create|edit|rotate|revoke`."""
import re
import sys
from typing import Annotated, Any

import typer

from lakehouse_sdk import Client, PermissionDenied

from . import output
from .common import EnvOpt, JsonOpt, ProfileOpt, UrlOpt, open_client, wants_json

app = typer.Typer(help="Create, scope, list, rotate and revoke API tokens.", no_args_is_help=True)

PRESETS = ("readonly", "analyst", "developer", "automation", "all")
_EXPIRY_OPTIONS = "7d, 30d, 90d, 365d, any number of days such as 14d, or never"
_SHOWN_SCOPES = 3

ScopesOpt = Annotated[list[str] | None, typer.Option("--scopes", "-s", help="Scope ids, comma separated or repeated (see `lakehouse tokens scopes`).")]
IpOpt = Annotated[list[str] | None, typer.Option("--ip", help="Only accept this address or CIDR range (repeatable), e.g. 10.0.0.0/8.")]
EnvLimitOpt = Annotated[list[str] | None, typer.Option("--only-env", help="Only work in this environment slug (repeatable). Default: every environment.")]
RateOpt = Annotated[str | None, typer.Option("--rate-class", help="standard, restricted or minimal: how hard the token's request rate is limited.")]
AdminOpt = Annotated[bool, typer.Option("--allow-admin", help="Confirm that admin scopes or all permissions are intended (the workspace policy and your account must allow them).")]


# ------------------------------------------------------------------------------------------------ parsing and rendering helpers


def parse_expiry(text: str, *, allow_never: bool = True) -> tuple[int | None, bool]:
    """`7d`, `30d`, `<N>d` or `never` as (lifetime_days, no_expiry)."""
    value = text.strip().lower()
    if value == "never" and allow_never:
        return None, True
    m = re.fullmatch(r"(\d+)d", value)
    if m and int(m.group(1)) >= 1:
        return int(m.group(1)), False
    raise typer.BadParameter(f"'{text}' is not a lifetime. Use {_EXPIRY_OPTIONS if allow_never else '7d, 30d, 90d, 365d or any number of days such as 14d'}.")


def parse_scopes(values: list[str] | None) -> list[str]:
    """Scope ids from comma separated and repeated options, without blanks or duplicates, in the order given."""
    seen: dict[str, None] = {}
    for value in values or []:
        for part in value.split(","):
            if part.strip():
                seen[part.strip()] = None
    return list(seen)


def check_preset(name: str | None) -> str | None:
    if name is not None and name not in PRESETS:
        raise typer.BadParameter(f"unknown preset '{name}'. Use one of: {', '.join(PRESETS)}.")
    return name


def scope_summary(token: dict[str, Any]) -> str:
    """What a token may do, for one table cell."""
    if token.get("legacy"):
        return "legacy full access"
    if token.get("all_permissions"):
        return "all permissions"
    if token.get("preset"):
        return str(token["preset"])
    scopes = token.get("scopes") or []
    shown = ", ".join(scopes[:_SHOWN_SCOPES])
    return f"{shown} +{len(scopes) - _SHOWN_SCOPES} more" if len(scopes) > _SHOWN_SCOPES else shown or "-"


def restriction_summary(token: dict[str, Any]) -> str:
    """The limits of a token for one table cell; `-` when it has none."""
    parts = []
    if token.get("ip_allowlist"):
        parts.append("ip " + ",".join(token["ip_allowlist"]))
    if token.get("environments"):
        parts.append("env " + ",".join(token["environments"]))
    if token.get("rate_class") and token["rate_class"] != "standard":
        parts.append("rate " + token["rate_class"])
    return "; ".join(parts) or "-"


def token_row(token: dict[str, Any]) -> dict[str, Any]:
    return {**token, "scopes_text": scope_summary(token), "limits": restriction_summary(token), "expires": token.get("expires_at") or "never"}


def scopes_by_area(registry: dict[str, Any]) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """The registry's scopes grouped under their areas, in the registry's order. Areas without scopes are left out."""
    scopes = registry.get("scopes") or []
    grouped = [(area, [s for s in scopes if s.get("area") == area["id"]]) for area in registry.get("areas") or []]
    return [(area, members) for area, members in grouped if members]


def scope_hint(needs: list[str]) -> str:
    if needs:
        return (f"This token lacks: {', '.join(needs)}. Create a token with these scopes (`lakehouse tokens create --scopes {','.join(needs)}`) "
                "or rotate this one (`lakehouse tokens rotate`). `lakehouse tokens scopes` lists every scope.")
    return "Create a token with the scopes this action needs: `lakehouse tokens scopes` lists them."


def _session_error(lh: Client, e: PermissionDenied) -> PermissionDenied:
    if lh.token or lh.client_id or lh.user_oauth:
        return PermissionDenied(e.status, f"{e.detail} Run `lakehouse login` with your password first (it saves a browser-style session), then repeat this "
                                          "command without LAKEHOUSE_TOKEN, the OAuth client credentials or a profile that holds a browser sign-in (`login --browser`).", e.body, e.headers)
    return e


def _print_secret(view: dict[str, Any], as_json: bool) -> None:
    if as_json:
        output.print_json(view)
        return
    sys.stdout.write(view["token"] + "\n")
    output.info(f"Token {view['prefix']}... (id {view['id']}, scopes: {scope_summary(view)}, expires {view.get('expires_at') or 'never'}). "
                "This is the only time the secret is shown: copy it now. Use it with LAKEHOUSE_TOKEN or `lakehouse login --token`.")


# ------------------------------------------------------------------------------------------------ commands


@app.command("list")
def tokens_list(
    ctx: typer.Context,
    everyone: Annotated[bool, typer.Option("--all", help="Every user's tokens (needs the admin.manage permission).")] = False,
    principal: Annotated[str | None, typer.Option("--principal", help="Tokens of this service principal id (needs the admin.manage permission).")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """List API tokens with their scopes, expiry, last use and restrictions. The secret is shown once, when a token is created."""
    with open_client(ctx, url, env, profile) as lh:
        rows = lh.tokens_list(everyone=everyone, principal_id=principal)
    if wants_json(ctx, as_json):
        output.print_json(rows)
        return
    output.print_records([token_row(r) for r in rows], ["id", "prefix", "owner", "comment", "scopes_text", "expires", "last_used_at", "limits"], as_json=False)
    if any(r.get("legacy") for r in rows):
        output.info("Legacy tokens predate scopes and act with every permission of their owner. Replace them with `lakehouse tokens rotate TOKEN_ID --preset NAME`.")


@app.command("scopes")
def tokens_scopes(
    ctx: typer.Context,
    preset: Annotated[str | None, typer.Option("--preset", help="Show what one preset contains: readonly, analyst, developer, automation, custom or all.")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """List the scopes a token can carry, by area, with their risk level, or the contents of a preset."""
    with open_client(ctx, url, env, profile) as lh:
        registry = lh.token_scopes()
    if preset is not None:
        chosen = next((p for p in registry.get("presets") or [] if p["id"] == preset), None)
        if chosen is None:
            raise typer.BadParameter(f"unknown preset '{preset}'. Use one of: {', '.join(p['id'] for p in registry.get('presets') or [])}.")
        if wants_json(ctx, as_json):
            output.print_json(chosen)
            return
        output.print_fields([("preset", chosen["id"]), ("description", chosen.get("description")),
                             ("scopes", "all permissions" if chosen.get("all_permissions") else ", ".join(chosen.get("scopes") or []) or "none: you choose them"),
                             ("warning", chosen.get("warning"))])
        return
    if wants_json(ctx, as_json):
        output.print_json(registry)
        return
    for area, members in scopes_by_area(registry):
        output.print_table(["level", "scope", "description"], ([s["level"], s["id"], s.get("description") or s.get("label")] for s in members),
                           title=f"{area['label']}: {area.get('description') or ''}".rstrip(": "))
    output.info("Presets: " + ", ".join(p["id"] for p in registry.get("presets") or []) + ". Show one with `lakehouse tokens scopes --preset NAME`.")


@app.command("create")
def tokens_create(
    ctx: typer.Context,
    comment: Annotated[str, typer.Option("--comment", "-c", help="What the token is for.")] = "",
    preset: Annotated[str | None, typer.Option("--preset", help="A bundle of scopes: readonly, analyst, developer, automation or all.")] = None,
    scopes: ScopesOpt = None,
    expires: Annotated[str | None, typer.Option("--expires", help=f"Required. How long the token lives: {_EXPIRY_OPTIONS} (never only if the workspace policy allows it).")] = None,
    ip: IpOpt = None, only_env: EnvLimitOpt = None, rate_class: RateOpt = None,
    principal: Annotated[str | None, typer.Option("--principal", help="Create the token for this service principal id (needs the admin.manage permission).")] = None,
    allow_admin: AdminOpt = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Create a scoped API token. With authentication on, this needs a password session (`lakehouse login`), not another token."""
    if expires is None:
        raise typer.BadParameter(f"say how long the token should live with --expires: {_EXPIRY_OPTIONS}.")
    chosen = parse_scopes(scopes)
    if bool(check_preset(preset)) == bool(chosen):
        raise typer.BadParameter("choose the permissions with exactly one of --preset or --scopes (see `lakehouse tokens scopes`).")
    days, never = parse_expiry(expires)
    with open_client(ctx, url, env, profile) as lh:
        try:
            created = lh.token_create(
                comment, lifetime_days=days, no_expiry=never, preset=None if preset == "all" else preset, scopes=chosen or None,
                all_permissions=preset == "all", allow_admin_scopes=allow_admin, ip_allowlist=ip or None, environments=only_env or None,
                rate_class=rate_class, principal_id=principal)
        except PermissionDenied as e:
            raise _session_error(lh, e) from e
    _print_secret(created, wants_json(ctx, as_json))


@app.command("edit")
def tokens_edit(
    ctx: typer.Context,
    token_id: Annotated[str, typer.Argument(help="The id from `lakehouse tokens list`.")],
    comment: Annotated[str | None, typer.Option("--comment", "-c", help="A new description.")] = None,
    scopes: ScopesOpt = None,
    expires: Annotated[str | None, typer.Option("--expires", help="Shorten the remaining life to this many days from now, such as 7d. It cannot be extended.")] = None,
    ip: IpOpt = None, only_env: EnvLimitOpt = None, rate_class: RateOpt = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Narrow a token: fewer scopes, a shorter life, tighter limits. Widening is refused. Needs a password session like `create`."""
    chosen = parse_scopes(scopes)
    days = parse_expiry(expires, allow_never=False)[0] if expires is not None else None
    if not (comment is not None or chosen or days or ip or only_env or rate_class):
        raise typer.BadParameter("nothing to change: give at least one of --comment, --scopes, --expires, --ip, --only-env, --rate-class.")
    with open_client(ctx, url, env, profile) as lh:
        try:
            view = lh.token_edit(token_id, comment=comment, scopes=chosen or None, ip_allowlist=ip, environments=only_env, rate_class=rate_class, lifetime_days=days)
        except PermissionDenied as e:
            raise _session_error(lh, e) from e
    if wants_json(ctx, as_json):
        output.print_json(view)
        return
    output.info(f"Token {view['id']} updated: scopes {scope_summary(view)}, expires {view.get('expires_at') or 'never'}, limits {restriction_summary(view)}.")


@app.command("rotate")
def tokens_rotate(
    ctx: typer.Context,
    token_id: Annotated[str, typer.Argument(help="The id from `lakehouse tokens list`.")],
    expires: Annotated[str | None, typer.Option("--expires", help=f"Lifetime of the new secret: {_EXPIRY_OPTIONS}.")] = None,
    preset: Annotated[str | None, typer.Option("--preset", help="Required for a legacy token: readonly, analyst, developer, automation or all.")] = None,
    scopes: ScopesOpt = None,
    allow_admin: AdminOpt = False,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Replace a token's secret. The old secret stops working at once. Scopes and limits carry over; a legacy token must choose scopes or a preset."""
    chosen = parse_scopes(scopes)
    if check_preset(preset) and chosen:
        raise typer.BadParameter("choose the permissions with either --preset or --scopes, not both.")
    days, never = parse_expiry(expires) if expires is not None else (None, False)
    with open_client(ctx, url, env, profile) as lh:
        try:
            view = lh.token_rotate(token_id, lifetime_days=days, no_expiry=never, preset=None if preset == "all" else preset,
                                   scopes=chosen or None, all_permissions=preset == "all", allow_admin_scopes=allow_admin)
        except PermissionDenied as e:
            raise _session_error(lh, e) from e
    _print_secret(view, wants_json(ctx, as_json))


@app.command("revoke")
def tokens_revoke(
    ctx: typer.Context,
    token_id: Annotated[str, typer.Argument(help="The id from `lakehouse tokens list`.")],
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None,
) -> None:
    """Revoke a token. It stops working at once."""
    with open_client(ctx, url, env, profile) as lh:
        lh.token_revoke(token_id)
    output.info(f"Token {token_id} revoked.")
