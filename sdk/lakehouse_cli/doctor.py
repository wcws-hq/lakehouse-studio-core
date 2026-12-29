# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`lakehouse doctor`: check this machine's setup and the server it points at."""
import shutil
import sys
from dataclasses import asdict, dataclass
from urllib.parse import urlsplit

import typer
from rich.markup import escape

from lakehouse_sdk import ApiError, AuthError, Client, ConnectionFailed, LakehouseError, NotFound, __version__, config

from . import output
from .common import EXIT_AUTH, EXIT_ERROR, EnvOpt, JsonOpt, ProfileOpt, UrlOpt, globals_of, wants_json

PASS, WARN, FAIL, SKIP = "PASS", "WARN", "FAIL", "SKIP"
_COLORS = {PASS: "green", WARN: "yellow", FAIL: "red", SKIP: "dim"}
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
_TOOLS = (
    ("java", "needed for the Spark engine and Unity Catalog"),
    ("xmlsec1", "needed for SAML single sign-on"),
    ("uv", "installs and runs the backend"),
    ("node", "builds and runs the web app"),
    ("pnpm", "installs the web app's packages"),
)


@dataclass
class Check:
    name: str
    status: str
    detail: str


def _minor(version: str) -> tuple[str, ...]:
    return tuple(version.split(".")[:2])


def run_checks(profile: str | None, url: str | None, env: str | None) -> list[Check]:
    checks: list[Check] = []
    add = lambda name, status, detail: checks.append(Check(name, status, detail))  # noqa: E731

    ok = sys.version_info >= (3, 11)
    add("python", PASS if ok else FAIL, f"{sys.version.split()[0]}" + ("" if ok else " (the SDK needs 3.11 or newer)"))
    add("sdk", PASS, f"lakehouse-sdk {__version__}")

    path = config.config_path()
    try:
        config.load()
        perms = config.permissions_ok()
        if perms is None:
            add("config file", PASS, f"{path} does not exist yet (defaults and environment variables apply)")
        elif perms:
            add("config file", PASS, f"{path} is readable only by you")
        else:
            add("config file", WARN, f"{path} can be read by other users: run chmod 600 {path}")
    except LakehouseError as e:
        add("config file", FAIL, str(e))
        return checks

    try:
        settings = config.resolve(profile, url, env)
    except LakehouseError as e:
        add("settings", FAIL, str(e))
        return checks
    credential = ("API token" if settings.token else "OAuth client credentials" if settings.client_id else "browser sign-in" if settings.refresh_token
                  else "saved session" if settings.session else "none")
    add("settings", PASS, f"profile '{settings.profile}', {settings.url}, environment {settings.env or 'server default'}, credential: {credential}")
    parts = urlsplit(settings.url)
    if parts.scheme == "http" and (parts.hostname or "") not in _LOOPBACK:
        add("transport", WARN, "plain http to another machine: tokens and passwords cross the network unencrypted, use https")
    else:
        add("transport", PASS, "https, or http to this machine")

    store = config.ProfileStore(settings.profile, settings.url) if settings.refresh_token else None
    with Client(settings.url, token=settings.token, client_id=settings.client_id, client_secret=settings.client_secret, refresh_token=settings.refresh_token, token_store=store, env=settings.env,
                session_cookie=settings.session_cookie, session=settings.session, timeout=10.0) as lh:
        try:
            health = lh.health()
            states = health.get("environments")
            add("server", PASS, f"{settings.url}/api/health answers {health.get('status')}" + (f" (environments: {', '.join(f'{k} {v}' for k, v in states.items())})" if states else ""))
        except LakehouseError as e:
            reason = "is not reachable" if isinstance(e, ConnectionFailed) else "answered with an error"
            add("server", FAIL, f"{settings.url} {reason}: {e}. Start it with backend/run.sh or `lakehouse service install`, or fix --url.")
            for name in ("authentication", "environment", "api version"):
                add(name, SKIP, "needs the server")
            checks.extend(_tool_checks())
            return checks

        signed_in = _auth_check(lh, add)
        _environment_check(lh, settings.env, signed_in, add)
        _version_check(lh, signed_in, add)
    checks.extend(_tool_checks())
    return checks


def _auth_check(lh: Client, add) -> bool:
    try:
        status = lh.auth_status()
    except ApiError as e:
        add("authentication", WARN, f"could not read the sign-in mode: {e}")
        status = {}
    if status.get("setup_required"):
        add("authentication", FAIL, "the server has no owner account yet: open the web app once to finish first-run setup")
        return False
    try:
        me = lh.whoami()
    except AuthError:
        add("authentication", FAIL, "not signed in: run `lakehouse login`, or set LAKEHOUSE_TOKEN to an API token")
        return False
    except ApiError as e:
        add("authentication", FAIL, str(e))
        return False
    how = "API token" if lh.token else "OAuth client credentials" if lh.client_id else "browser sign-in" if lh.user_oauth else "session" if lh.session() else "no credential"
    if status.get("mode") == "disabled":
        add("authentication", PASS, f"sign-in is off on this server (single user: {me['username']})")
    else:
        add("authentication", PASS, f"signed in as {me['username']} ({how})")
    return True


def _environment_check(lh: Client, wanted: str | None, signed_in: bool, add) -> None:
    if not signed_in:
        add("environment", SKIP, "needs sign-in")
        return
    try:
        listing = lh.environments()
    except NotFound:
        add("environment", WARN, "this server runs without environments (not started through backend/run.sh)")
        return
    except ApiError as e:
        add("environment", FAIL, str(e))
        return
    slugs = [e["slug"] for e in listing["items"]]
    if wanted and wanted not in slugs:
        add("environment", FAIL, f"'{wanted}' does not exist or is not open to you (available: {', '.join(slugs) or 'none'})")
    elif wanted:
        state = next(e["status"] for e in listing["items"] if e["slug"] == wanted)
        add("environment", PASS if state == "running" else WARN, f"'{wanted}' is {state}" + ("" if state == "running" else " (it starts on first use)"))
    else:
        add("environment", PASS, f"using the server default, '{listing['current']}'")


def _version_check(lh: Client, signed_in: bool, add) -> None:
    if not signed_in:
        add("api version", SKIP, "needs sign-in")
        return
    try:
        about = lh.about()
    except ApiError as e:
        add("api version", WARN, f"could not read /api/about: {e}")
        return
    server = str(about.get("version", "unknown"))
    detail = f"{about.get('name', 'server')} {server}, license: {about.get('license_name') or 'unknown'}"
    if server != "unknown" and _minor(server) != _minor(__version__):
        add("api version", WARN, f"{detail}. This SDK is {__version__}: update whichever is older.")
    else:
        add("api version", PASS, detail)


def _tool_checks() -> list[Check]:
    out = []
    for tool, why in _TOOLS:
        found = shutil.which(tool)
        out.append(Check(f"tool: {tool}", PASS if found else WARN, found or f"not found, {why}"))
    return out


def doctor(ctx: typer.Context, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Check Python, the config file, the server, sign-in, the environment and optional tools. Exits 1 if any check FAILs (3 if only sign-in does)."""
    g = globals_of(ctx)
    checks = run_checks(profile or g.profile, url or g.url, env or g.env)
    if wants_json(ctx, as_json):
        output.print_json([asdict(c) for c in checks])
    else:
        width = max(len(c.name) for c in checks)
        for c in checks:
            output.out().print(f"[{_COLORS[c.status]}]{c.status}[/]  {escape(c.name.ljust(width))}  {escape(c.detail)}", soft_wrap=True)
    failed = [c for c in checks if c.status == FAIL]
    if failed:
        raise typer.Exit(EXIT_AUTH if all(c.name == "authentication" for c in failed) else EXIT_ERROR)
