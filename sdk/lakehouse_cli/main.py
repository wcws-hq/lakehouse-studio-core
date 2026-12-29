# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`lakehouse`: command line for Lakehouse Studio. Exit codes: 0 ok, 1 error, 2 usage, 3 authentication, 4 an evaluation missed its quality gate."""
import os
import sys
import webbrowser
from enum import Enum
from pathlib import Path
from typing import Annotated

import httpx
import typer

from lakehouse_sdk import AuthError, Client, LakehouseError, MfaRequired, TokenScopeError, __version__, config, oauth_browser

from . import access_requests, ai_governance, assets, catalog, dbt, diagnostics, docintel, doctor, graph, jobs, lakebase, output, rbac, service, tokens
from .common import EXIT_AUTH, EXIT_ERROR, EnvOpt, Globals, JsonOpt, ProfileOpt, UrlOpt, globals_of, open_client, wants_json

app = typer.Typer(
    name="lakehouse", help="Command line for Lakehouse Studio: SQL, catalog, dbt, jobs, Vyx, documents, AI governance, environments, roles and access, and API tokens.",
    no_args_is_help=True, add_completion=False, pretty_exceptions_enable=False, context_settings={"help_option_names": ["-h", "--help"]})
env_app = typer.Typer(help="List environments and switch between them.", no_args_is_help=True)
vyx_app = typer.Typer(help="Ask Vyx questions about your data.", no_args_is_help=True)

app.add_typer(ai_governance.app, name="ai-governance")
app.add_typer(catalog.app, name="catalog")
app.add_typer(dbt.app, name="dbt")
app.add_typer(diagnostics.app, name="diagnostics")
app.add_typer(docintel.app, name="docintel")
app.add_typer(graph.app, name="graph")
app.add_typer(jobs.app, name="jobs")
app.add_typer(lakebase.app, name="lakebase")
app.add_typer(env_app, name="env")
app.add_typer(rbac.app, name="rbac")
app.add_typer(access_requests.app, name="access-requests")
app.add_typer(tokens.app, name="tokens")
app.add_typer(vyx_app, name="vyx")
app.add_typer(assets.assets_app, name="assets")
app.add_typer(assets.promotions_app, name="promotions")
app.add_typer(service.app, name="service")
app.command(name="doctor")(doctor.doctor)
app.command(name="apply")(assets.apply)
app.command(name="promote")(assets.promote)


class Format(str, Enum):
    table = "table"
    csv = "csv"
    json = "json"


def _version(value: bool) -> None:
    if value:
        typer.echo(f"lakehouse {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    ctx: typer.Context,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
    version: Annotated[bool, typer.Option("--version", callback=_version, is_eager=True, help="Print the version and exit.")] = False,
) -> None:
    ctx.obj = Globals(url=url, env=env, profile=profile, json=as_json)


# ---------------------------------------------------------------------------------------------------- sign in


def _read_sql(sql: str | None, file: Path | None, stdin: bool) -> str:
    given = [x for x in (sql is not None, file is not None, stdin) if x]
    if len(given) != 1:
        raise typer.BadParameter("give the SQL as an argument, with --file PATH, or with --stdin (exactly one of them)")
    text = sql if sql is not None else sys.stdin.read() if stdin else file.read_text(encoding="utf-8")  # type: ignore[union-attr]
    if not text.strip():
        raise typer.BadParameter("the statement is empty")
    return text


def _announce(address: str, only_print: bool) -> None:
    output.info("Open this address in a browser on this computer to sign in:" if only_print else "Opening your browser to sign in. If it does not open, use this address:")
    output.info(f"  {address}")
    output.info("Waiting for you to finish in the browser (Ctrl+C cancels)...")


def _open_browser(address: str) -> bool:
    opened = webbrowser.open(address)
    if not opened:
        output.info("Could not open a browser from here: use the address above in a browser on this computer.")
    return opened


@app.command()
def login(
    ctx: typer.Context,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None,
    token: Annotated[str | None, typer.Option("--token", help="Save an API token instead of signing in with a password.")] = None,
    client_id: Annotated[str | None, typer.Option("--client-id", envvar="LAKEHOUSE_CLIENT_ID", help="Save the OAuth client id (application id) of a service principal, with --client-secret.")] = None,
    client_secret: Annotated[str | None, typer.Option("--client-secret", envvar="LAKEHOUSE_CLIENT_SECRET", help="One of the service principal's OAuth secrets. Prefer the environment variable: a value on the command line shows in the process list.")] = None,
    username: Annotated[str | None, typer.Option("--username", "-u", help="Account to sign in as (asked for when omitted).")] = None,
    password_stdin: Annotated[bool, typer.Option("--password-stdin", help="Read the password from standard input instead of asking for it.")] = False,
    mfa_code: Annotated[str | None, typer.Option("--mfa-code", help="Authenticator or recovery code, when the account has a second factor.")] = None,
    make_default: Annotated[bool, typer.Option("--default", help="Make this the default profile.")] = False,
    browser: Annotated[bool, typer.Option("--browser", help="Sign in in your web browser (OAuth). Works with single sign-on, passkeys and second factors. Acts as you, with your roles.")] = False,
    no_browser: Annotated[bool, typer.Option("--no-browser", help="With --browser: only print the address, do not open a browser.")] = False,
) -> None:
    """Sign in and save the profile (URL, environment and credentials) in ~/.config/lakehouse/config.toml with mode 600."""
    g = globals_of(ctx)
    cfg = config.load()
    name = config.selected_profile_name(cfg, profile or g.profile)
    saved = cfg.profiles.get(name) or config.Profile(name=name)
    chosen_url = config.normalize_url(url or g.url or os.environ.get("LAKEHOUSE_URL") or saved.url or config.DEFAULT_URL)
    chosen_env = env or g.env or os.environ.get("LAKEHOUSE_ENV") or saved.env
    new = config.Profile(name=name, url=chosen_url, env=chosen_env)
    if bool(client_id) != bool(client_secret):
        raise typer.BadParameter("give --client-id and --client-secret together (or set LAKEHOUSE_CLIENT_ID and LAKEHOUSE_CLIENT_SECRET)")
    if token and client_id:
        raise typer.BadParameter("use --token or --client-id with --client-secret, not both")
    if browser and (token or client_id or username or password_stdin or mfa_code):
        raise typer.BadParameter("--browser signs in in the browser: leave out --token, --client-id, --username, --password-stdin and --mfa-code")
    if no_browser and not browser:
        raise typer.BadParameter("--no-browser goes with --browser")
    with Client(chosen_url, token=token, client_id=client_id, client_secret=client_secret, env=chosen_env) as lh:
        status = lh.auth_status()
        if status.get("setup_required"):
            raise LakehouseError("this server has no owner account yet: open the web app once to finish first-run setup")
        if token:
            who = lh.whoami()
            new.token = token
        elif client_id:
            who = lh.whoami()  # fetches the first access token, so a wrong id or secret fails here and nothing is saved
            new.client_id, new.client_secret = client_id, client_secret
        elif status.get("mode") == "disabled":
            who = lh.whoami()
            output.info("Authentication is turned off on this server: no sign-in needed. Saved the profile without credentials.")
        elif browser:
            tokens = oauth_browser.login(chosen_url, open_browser=None if no_browser else _open_browser, announce=lambda address: _announce(address, no_browser))
            with Client(chosen_url, token=tokens.access_token, env=chosen_env) as signed_in:  # the access token is an ordinary bearer token: no refresh yet, so the saved refresh token stays unused
                who = signed_in.whoami()
            new.refresh_token = tokens.refresh_token
        else:
            who = _password_login(lh, username, password_stdin, mfa_code)
            cookie = lh.session()
            if cookie is None:
                raise LakehouseError("the server accepted the sign-in but sent no session cookie")
            new.session_cookie, new.session = cookie
        new.username = who.get("username")
    cfg.profiles[name] = new
    if make_default or not cfg.profiles.keys() - {name} or name == config.DEFAULT_PROFILE:
        cfg.default_profile = name
    path = config.save(cfg)
    output.info(f"Signed in to {chosen_url} as {new.username}. Profile '{name}' saved in {path}.")


def _password_login(lh: Client, username: str | None, password_stdin: bool, mfa_code: str | None) -> dict:
    interactive = sys.stdin.isatty()
    if username is None:
        if not interactive:
            raise typer.BadParameter("give --username (and --password-stdin), or run `lakehouse login` in a terminal")
        username = typer.prompt("Username")
    if password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    elif interactive:
        password = typer.prompt("Password", hide_input=True)
    else:
        raise typer.BadParameter("pass the password on standard input with --password-stdin")
    try:
        return lh.login(username, password)
    except MfaRequired as e:
        if not ({"totp", "recovery"} & set(e.methods)):
            raise AuthError(401, "this account's second factor is a passkey, which the command line cannot use: sign in in the browser, "
                                 "create an API token under your profile, then run `lakehouse login --token`") from e
        code = mfa_code or (typer.prompt("Authenticator or recovery code") if interactive else None)
        if not code:
            raise AuthError(401, "this account has a second factor: pass --mfa-code, or run `lakehouse login` in a terminal") from e
        return lh.login_mfa(e.mfa_token, code.strip())


@app.command()
def logout(ctx: typer.Context, profile: ProfileOpt = None) -> None:
    """Forget the saved credentials of a profile (and end its session on the server)."""
    g = globals_of(ctx)
    cfg = config.load()
    name = config.selected_profile_name(cfg, profile or g.profile)
    saved = cfg.profiles.get(name)
    if saved is None or not (saved.token or saved.session or saved.refresh_token):
        output.info(f"Profile '{name}' has no saved credentials.")
        return
    if saved.session and not saved.token:
        try:
            with Client.from_config(profile=name) as lh:
                lh.logout()
        except LakehouseError:
            output.info("Could not reach the server to end the session; the saved credentials are removed anyway.")
    if saved.refresh_token:
        try:
            oauth_browser.revoke(saved.url or config.DEFAULT_URL, saved.refresh_token)
        except LakehouseError:
            output.info("Could not reach the server to end the browser sign-in; the saved credentials are removed anyway. You can end it under Settings, Access tokens, Authorized applications.")
    saved.clear_credentials()
    config.save(cfg)
    output.info(f"Signed out of profile '{name}'. Revoke an API token with `lakehouse tokens revoke` if you no longer want it to work.")


@app.command()
def whoami(ctx: typer.Context, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Show who the server thinks you are."""
    with open_client(ctx, url, env, profile) as lh:
        me = lh.whoami()
        current = lh.environment()
        credential = ("API token" if lh.token else "OAuth client credentials" if lh.client_id else "browser sign-in (OAuth)" if lh.user_oauth
                      else "session" if lh.session() else "none (authentication is off or not signed in)")
        if wants_json(ctx, as_json):
            output.print_json({**me, "environment": current.get("slug"), "url": lh.url, "credential": credential})
            return
        output.print_fields([("user", me["username"]), ("name", me.get("display_name")), ("roles", ", ".join(me.get("roles", [])) or None),
                             ("groups", ", ".join(me.get("groups", [])) or None), ("url", lh.url),
                             ("environment", current.get("slug") if current.get("managed") else "none (server runs without environments)"),
                             ("credential", credential), ("permissions", ", ".join(me.get("permissions", [])) or None)])


# ---------------------------------------------------------------------------------------------------- SQL


@app.command()
def query(
    ctx: typer.Context,
    sql: Annotated[str | None, typer.Argument(help="The statement. Or use --file or --stdin.")] = None,
    file: Annotated[Path | None, typer.Option("--file", "-f", exists=True, dir_okay=False, readable=True, help="Read the statement from a file.")] = None,
    stdin: Annotated[bool, typer.Option("--stdin", help="Read the statement from standard input.")] = False,
    format: Annotated[Format, typer.Option("--format", help="How to print the rows.")] = Format.table,
    engine: Annotated[str | None, typer.Option("--engine", help="Engine to run on (see `lakehouse catalog ls`). Default: the environment's.")] = None,
    schema: Annotated[str | None, typer.Option("--schema", help="Schema to run in.")] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", min=1, max=100000, help="Most rows to return.")] = 1000,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Run one SQL statement through the governed engine and print the rows."""
    statement = _read_sql(sql, file, stdin)
    fmt = Format.json if wants_json(ctx, as_json) else format
    with open_client(ctx, url, env, profile) as lh:
        r = lh.query(statement, engine=engine, schema=schema, limit=limit, source="CLI")
    output.print_query(r.columns, r.rows, fmt.value)
    if r.truncated:
        output.info(f"Result cut at {limit} rows: raise --limit, or use `lakehouse export` for the full result.")
    if fmt is Format.table:
        output.info(f"{r.row_count} row{'' if r.row_count == 1 else 's'} in {r.duration_ms} ms")


class ExportFormat(str, Enum):
    csv = "csv"
    tsv = "tsv"
    json = "json"
    xlsx = "xlsx"
    parquet = "parquet"


@app.command()
def export(
    ctx: typer.Context,
    output_path: Annotated[Path, typer.Option("--output", "-o", dir_okay=False, help="File to write.")],
    sql: Annotated[str | None, typer.Argument(help="A statement that reads data. Or use --file or --stdin.")] = None,
    file: Annotated[Path | None, typer.Option("--file", "-f", exists=True, dir_okay=False, readable=True, help="Read the statement from a file.")] = None,
    stdin: Annotated[bool, typer.Option("--stdin", help="Read the statement from standard input.")] = False,
    format: Annotated[ExportFormat, typer.Option("--format", help="File format.")] = ExportFormat.csv,
    engine: Annotated[str | None, typer.Option("--engine", help="Engine to run on.")] = None,
    schema: Annotated[str | None, typer.Option("--schema", help="Schema to run in.")] = None,
    max_rows: Annotated[int | None, typer.Option("--max-rows", min=1, help="Stop after this many rows (the server has its own ceiling).")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Download the full result of a read-only statement as csv, tsv, json, xlsx or parquet."""
    statement = _read_sql(sql, file, stdin)
    with open_client(ctx, url, env, profile) as lh:
        r = lh.export(statement, output_path, format=format.value, engine=engine, schema=schema, max_rows=max_rows)
    if wants_json(ctx, as_json):
        output.print_json(r)
        return
    output.info(f"Wrote {r['bytes']:,} bytes to {r['path']}" + (" (cut at the row limit)" if r["truncated"] else ""))


# ---------------------------------------------------------------------------------------------------- Vyx


@vyx_app.command("ask")
def vyx_ask(
    ctx: typer.Context,
    question: Annotated[str, typer.Argument(help="What you want to know, in plain language.")],
    space: Annotated[str | None, typer.Option("--space", help="Vyx space (id or name). Needed when there is more than one.")] = None,
    conversation: Annotated[str | None, typer.Option("--conversation", help="Continue this conversation (the id printed by an earlier answer).")] = None,
    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False,
) -> None:
    """Ask Vyx a question about the data in a space: `lakehouse vyx ask "which month had the most orders?"`."""
    with open_client(ctx, url, env, profile) as lh:
        answer = lh.vyx_answer(question, space=space, conversation_id=conversation, on_step=lambda label: output.info(f"... {label}"))
    if wants_json(ctx, as_json):
        output.print_json(answer)
        return
    if answer.get("error"):
        output.info(f"Vyx could not answer: {answer['error']}")
    if answer.get("content"):
        sys.stdout.write(answer["content"].rstrip() + "\n")
    if answer.get("sql"):
        sys.stdout.write("\nSQL:\n" + answer["sql"].rstrip() + "\n")
    if answer.get("columns"):
        output.print_table([c["name"] for c in answer["columns"]], answer.get("rows") or [])
    output.info(f"conversation: {answer['conversation_id']}")
    if answer.get("error"):
        raise typer.Exit(EXIT_ERROR)


# ---------------------------------------------------------------------------------------------------- environments


@env_app.command("list")
def env_list(ctx: typer.Context, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """The environments you may enter. The one marked * is used when you name none."""
    with open_client(ctx, url, env, profile) as lh:
        r = lh.environments()
    current = r["current"]
    rows = [{**e, "current": "*" if e["slug"] == current else ""} for e in r["items"]]
    output.print_records(rows, ["current", "slug", "name", "status", "protected", "read_only"], as_json=wants_json(ctx, as_json))


@env_app.command("switch")
def env_switch(
    ctx: typer.Context,
    slug: Annotated[str, typer.Argument(help="Environment to use from now on.")],
    url: UrlOpt = None, profile: ProfileOpt = None,
) -> None:
    """Start an environment if it is stopped and make it the profile's environment."""
    cfg = config.load()
    with open_client(ctx, url, None, profile) as lh:
        lh.switch_environment(slug)
        name = config.selected_profile_name(cfg, profile or globals_of(ctx).profile)
        saved = cfg.profiles.get(name)
        if saved is None or (saved.url and config.normalize_url(saved.url) != lh.url):
            if saved is not None:
                raise LakehouseError(f"profile '{name}' belongs to {saved.url}, not {lh.url}: run `lakehouse login --url {lh.url} --profile {name}` first")
            saved = cfg.profiles.setdefault(name, config.Profile(name=name, url=lh.url))
        saved.env = slug
    config.save(cfg)
    output.info(f"Using environment '{slug}' (saved in profile '{name}').")


# ---------------------------------------------------------------------------------------------------- entry point


def run() -> None:
    """Console-script entry: turns the SDK's errors into messages and the documented exit codes."""
    try:
        app(prog_name="lakehouse")
    except AuthError as e:
        output.info(f"error: {e.detail}")
        output.info("Sign in with `lakehouse login` (or `lakehouse login --browser`), or set LAKEHOUSE_TOKEN to an API token.")
        sys.exit(EXIT_AUTH)
    except TokenScopeError as e:
        output.info(f"error: {e.detail}")
        output.info(tokens.scope_hint(e.needs))
        sys.exit(EXIT_ERROR)
    except (LakehouseError, httpx.HTTPError, OSError) as e:
        output.info(f"error: {getattr(e, 'detail', None) or e}")
        sys.exit(EXIT_ERROR)
    except (KeyboardInterrupt, typer.Abort):
        output.info("interrupted")
        sys.exit(130)


if __name__ == "__main__":
    run()
