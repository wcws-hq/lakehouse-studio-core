# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Who may decrypt sealed content. `authorize(subject)` is called by `envelope.open` for every sealed value and raises `Locked` unless one of these holds:

    system(reason)            code running a system task: migration, key rotation re-seal, retention purge, the verifier. NEVER request handlers. Leaving the
                              outermost `system` block writes one audit row `ai.system_access` with the reason and the NUMBER of values opened (never content).
                              Wrap a whole job, not each row.
    subject `user:<id>`       the current principal (governance.context.current_principal(), a ContextVar: asyncio tasks and worker threads started from a request
                              copy it) has that id, or `break_glass(grant_id, owner_id)` is active for that owner (CryptoOps' legal access activates it only after it
                              checked reason, expiry, revocation and rate limit, and audits it as `ai.legal_access`).
    subject `ws` (workspace)  any signed-in principal, unless the caller wrapped the read in `allow_workspace(permission)`, which then requires the principal
                              to hold that RBAC permission. The anonymous caller (an unauthenticated hook) never reads sealed content.
    anything else             Locked.

Administrators and auditors have no standing right to read someone's content: admin.manage does not appear here on purpose.
"""
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator

from app.aiprotect.errors import Locked

WORKSPACE_SUBJECT = "ws"
USER_PREFIX = "user:"
AUDIT_ACTION = "ai.system_access"
log = logging.getLogger("lakehouse.aiprotect")


@dataclass
class _System:
    reason: str
    opens: int = 0


_system: ContextVar[_System | None] = ContextVar("aiprotect_system", default=None)
_grant: ContextVar[tuple[str, str] | None] = ContextVar("aiprotect_break_glass", default=None)
_workspace_permission: ContextVar[str | None] = ContextVar("aiprotect_ws_permission", default=None)


@contextmanager
def system(reason: str) -> Iterator[None]:
    """Run the body as a system task (see module docstring). Nested blocks join the outer one."""
    if not reason or not reason.strip():
        raise ValueError("a system task needs a reason")
    if _system.get() is not None:
        yield
        return
    state = _System(reason.strip())
    token = _system.set(state)
    try:
        yield
    finally:
        _system.reset(token)
        if state.opens:
            _audit_system(state)


def _audit_system(state: _System) -> None:
    from app.stores import settings as store  # lazy: the stores import this package
    try:
        store.record_audit("system", AUDIT_ACTION, "ai_content", None, None, {"reason": state.reason, "entries": state.opens})
    except Exception:  # an audit write failure must not abort a migration half way; it is logged, never silent
        log.exception("could not record the system access audit row")


@contextmanager
def break_glass(grant_id: str, owner_id: str) -> Iterator[None]:
    """Decrypt content of `owner_id` for the body (an active legal access grant). The caller has validated the grant."""
    token = _grant.set((grant_id, owner_id))
    try:
        yield
    finally:
        _grant.reset(token)


@contextmanager
def allow_workspace(permission: str) -> Iterator[None]:
    """Reads of workspace subject content inside the body require `permission` (an RBAC permission key)."""
    token = _workspace_permission.set(permission)
    try:
        yield
    finally:
        _workspace_permission.reset(token)


def authorize(subject: str) -> None:
    state = _system.get()
    if state is not None:
        state.opens += 1
        return
    from app.governance.context import current_principal  # lazy: avoids an import cycle with the stores
    principal = current_principal()
    pid = principal.get("id")
    if subject == WORKSPACE_SUBJECT:
        if principal.get("anonymous") or not pid:
            raise Locked()
        permission = _workspace_permission.get()
        if permission is not None:
            from app.auth import rbac
            if not rbac.has_permission(pid, permission):
                raise Locked()
        return
    if subject.startswith(USER_PREFIX):
        owner = subject[len(USER_PREFIX):]
        if pid and not principal.get("anonymous") and pid == owner:
            return
        grant = _grant.get()
        if grant is not None and grant[1] == owner:
            return
    raise Locked()
