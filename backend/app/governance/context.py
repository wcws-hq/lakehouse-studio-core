# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Who is running this statement or action?

`PrincipalContextMiddleware` runs inside the auth middleware and publishes the request's principal in a
ContextVar, so engine-level enforcement (which has no request object) can see it. Worker threads started by
FastAPI copy the context; code running outside any request (scheduled jobs, dashboard refresh timers) falls
back to the workspace owner, which is how those jobs already run.
"""
import time
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from starlette.concurrency import run_in_threadpool

from app.auth import config as auth_config
from app.auth import rbac
from app.auth import scopes as token_scopes
from app.stores import settings as settings_store

_ANON: dict[str, Any] = {"id": None, "username": "anonymous", "groups": [], "roles": [], "anonymous": True}
_current: ContextVar[dict[str, Any] | None] = ContextVar("governance_principal", default=None)
_TTL = 3.0
_identities: dict[str, tuple[float, "Identity"]] = {}


@dataclass(frozen=True)
class Identity:
    """A principal reduced to what policies can match on. Names are compared lower-cased."""
    principal_id: str | None
    username: str
    display_name: str = ""
    groups: frozenset[str] = field(default_factory=frozenset)
    roles: frozenset[str] = field(default_factory=frozenset)
    admin: bool = False
    anonymous: bool = False
    group_names: tuple[str, ...] = ()
    role_names: tuple[str, ...] = ()

    def is_member(self, group: str) -> bool:
        return group.lower() in self.groups

    def has_role(self, role: str) -> bool:
        return role.lower() in self.roles


def identity_of(principal: dict[str, Any]) -> Identity:
    """Groups are every group the principal is in, nested ones included; roles are the ones that apply in this workspace, group-inherited included."""
    if principal.get("anonymous"):
        return Identity(None, "anonymous", anonymous=True)
    pid = principal["id"]
    grant = token_scopes.grant_of(principal) or token_scopes.active()  # a token's request is a different identity from its owner's session: administrator rights come from the scopes too
    key = f"{pid}|{grant.token_id}" if grant is not None and grant.principal_id == pid and not grant.full else pid
    hit = _identities.get(key)
    now = time.monotonic()
    if hit and now - hit[0] < _TTL:
        return hit[1]
    groups = set(rbac.group_names(pid))
    roles = {r["name"] for r in rbac.roles_of(pid)}
    admin = rbac.has_permission(pid, "admin.manage")
    if grant is not None and grant.principal_id == pid and not grant.full:
        admin = admin and "admin.manage" in grant.permissions
    ident = Identity(pid, principal["username"], principal.get("display_name", ""), frozenset(g.lower() for g in groups),
                     frozenset(r.lower() for r in roles), admin, False, tuple(sorted(groups)), tuple(sorted(roles)))
    _identities[key] = (now, ident)
    return ident


def identity_of_group(group: dict[str, Any]) -> Identity:
    """A synthetic member of one group (and of the groups it is nested in), for 'preview as group'. Holds the group's account-scope roles, never a user's admin rights."""
    roles = {r["name"] for r in group.get("roles", [])}
    admin = False
    for r in settings_store.list_roles():
        if r["name"] in roles and "admin.manage" in r["permissions"]:
            admin = True
    names = {group["name"], *rbac.group_names(group["id"])}
    return Identity(None, f"member of {group['name']}", "", frozenset(n.lower() for n in names), frozenset(r.lower() for r in roles), admin,
                    False, tuple(sorted(names)), tuple(sorted(roles)))


@contextmanager
def as_principal(principal: dict[str, Any]) -> Iterator[None]:
    """Runs the body as `principal`: engine policies, audit and permission checks inside see it instead of the caller.
    Dashboards published with the publisher's data permission use this."""
    token = _current.set(principal)
    try:
        yield
    finally:
        _current.reset(token)


@contextmanager
def as_workspace_owner() -> Iterator[None]:
    """Runs the body as the workspace owner (the oldest administrator), for shared work whose result every reader gets, such as an index or a model built
    on demand; each reader's own visibility is applied when they read it. Nothing changes when the workspace has no administrator to name."""
    try:
        owner = settings_store.owner()
    except settings_store.StoreError:
        yield
        return
    with as_principal(owner):
        yield

class IdentityGone(Exception):
    """The account an unattended run is stored to act as no longer exists or is deactivated; the message says which."""


@contextmanager
def as_owner(username: str | None) -> Iterator[None]:
    """For unattended work (scheduled jobs and alerts, quality schedules, a Git push trigger): when no signed-in person published a principal already, run as the
    account named `username`. A credential-less service hook (the anonymous caller) is no person, so a run it started acts as `username` too.
    With sign-in on and no such active account (a deleted or deactivated user, or rows that predate accounts) it raises `IdentityGone` before the body runs: such
    work must fail with that message, never run as the workspace owner and never as an unnamed caller. With sign-in off everyone is the owner."""
    published = _current.get()
    if (published is not None and published is not _ANON) or not auth_config.enabled():
        yield
        return
    principal = settings_store.principal_by_username(username) if username else None
    if principal is None:
        raise IdentityGone(f"The account {username or 'unknown'} that this runs as no longer exists or is deactivated. Ask an administrator to restore it or hand the work to someone else.")
    with as_principal(principal):
        yield


@contextmanager
def as_run_as(username: str) -> Iterator[None]:
    """For a job that names its Run as identity (a user or a service principal): the body runs as that account whoever started it, signed in or not, so table grants, data
    policies, object access lists and the audit trail all see the Run as identity (docs.databricks.com/gcp/en/jobs/privileges: the job runs with the privileges of the Run as
    user, not of the person who pressed Run now). When the account no longer exists or is deactivated it raises `IdentityGone` before the body runs, like `as_owner`."""
    principal = settings_store.principal_by_username(username)
    if principal is None:
        raise IdentityGone(f"The account {username} that this job runs as no longer exists or is deactivated. Ask an administrator to restore it or choose another Run as identity for the job.")
    with as_principal(principal):
        yield


def thread_target(fn: Callable[..., Any]) -> Callable[..., Any]:
    """`fn` wrapped to run in a copy of the current context. Pass the result as a Thread target, so a worker thread started from a
    request keeps that request's principal (a bare Thread starts with an empty context and would fall back to the workspace owner)."""
    ctx = copy_context()
    return lambda *args, **kwargs: ctx.run(fn, *args, **kwargs)


def current_principal() -> dict[str, Any]:
    """The principal of the running request, the anonymous caller for credential-less service hooks, or the owner outside requests."""
    p = _current.get()
    if p is not None:
        return p
    return settings_store.owner()


def current_identity() -> Identity:
    return identity_of(current_principal())


class PrincipalContextMiddleware:
    """Pure ASGI middleware; add it before AuthMiddleware so it sits inside it and sees the resolved principal."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        principal = (scope.get("state") or {}).get("principal")
        if principal is None and auth_config.enabled() and not scope["path"].startswith("/api/auth/"):
            principal = _ANON  # an authenticated-mode request that reached the app without a user: a hosted app hook
        elif principal is None and any(k == b"authorization" for k, _ in scope["headers"]):
            principal = await run_in_threadpool(_bearer_principal, scope)
        token = _current.set(principal)
        bound = token_scopes.bind(token_scopes.grant_of(principal))
        origin = settings_store.bind_origin(*_origin_of(scope))
        try:
            await self.app(scope, receive, send)
        finally:
            settings_store.unbind_origin(origin)
            token_scopes.unbind(bound)
            _current.reset(token)


def _origin_of(scope: dict[str, Any]) -> tuple[str | None, str | None]:
    """The caller's address and User-Agent for the audit trail: the address the control-plane proxy resolved (it signs it into the claim an instance receives,
    `app/clientip.py` decides who may name a caller), else the TCP peer."""
    claim = (scope.get("state") or {}).get("proxy")
    client = scope.get("client")
    ip = claim.get("client") if claim is not None else (client[0] if client else None)
    agent = next((v.decode("latin-1") for k, v in scope["headers"] if k == b"user-agent"), None)
    return ip, agent


def _bearer_principal(scope: dict[str, Any]) -> dict[str, Any] | None:
    """With auth disabled the API still honours a bearer token (see routers.settings.current_principal), so policies see it too."""
    for k, v in scope["headers"]:
        if k == b"authorization":
            scheme, _, token = v.decode("latin-1").partition(" ")
            if scheme.lower() == "bearer":
                try:
                    return settings_store.authenticate_token(token.strip())
                except settings_store.TokenDenied:
                    return None
    return None


def cache_scope() -> str:
    """Key part for caches whose content depends on who reads the data (masked sample rows): the current principal's id."""
    p = _current.get()
    return "anonymous" if p is _ANON else (p["id"] if p is not None else "owner")
