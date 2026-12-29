# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What an account admin does with a request: approve, decline, delete, in bulk.

Approving is the existing invitation flow, nothing parallel: the same checks as Settings > Users > Invite (`invites.check_grants`, `invites.vet` against the approving admin,
`invites.expiry_for`, `invites.create`, `invites.deliver`), with the account's default role for access requests and no groups or workspaces. The approving admin is the
creator of the invitation, so `invites.recheck` applies again when it is accepted. The invitation link is returned to the admin only when the email could not be sent, and
is never stored.

Double clicks and two admins are safe: a request is decided under a per-request lock and approving one that already has an invitation answers with that invitation and
makes nothing. A request first becomes `approved` (the claim), then `invited` once the invitation exists; `approved` is therefore only left behind when the process died in
between, and approving again finishes the job (`invites.create` revokes an earlier pending invitation to the same address, so an address is never invited twice).
"""
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from app.access_requests import store
from app.account import policies
from app.auth import common, invites, mailer
from app.auth import store as auth_store
from app.routers.settings import audit as identity_audit
from app.stores import account as account_store
from app.stores import settings as settings_store

_locks = [threading.Lock() for _ in range(64)]


class Refused(Exception):
    """A decision that cannot be made, with the HTTP status and a message safe to show to the administrator."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass
class Prepared:
    request: dict[str, Any]
    invite: dict[str, Any] | None  # None: the request already had an invitation and nothing was made
    token: str | None = None


def _actor_name(actor: dict[str, Any]) -> str:
    return actor["display_name"] or actor["username"]


def _audit(actor: dict[str, Any], action: str, row: dict[str, Any], extra: dict[str, Any] | None = None) -> None:
    account_store.audit(actor["username"], action, "access_request", row["id"], {"email": common.mask_email(row["email"]), **(extra or {})})


def view(row: dict[str, Any], *, with_history: bool = False) -> dict[str, Any]:
    """The request as the admin API shows it, with the live status of its invitation."""
    invite = auth_store.get_invite(row["invite_id"]) if row["invite_id"] else None
    out = {**row, "invite_status": invite["status"] if invite else None}
    if with_history:
        out["history"] = store.history(row["id"])
    return out


def require(rid: str) -> dict[str, Any]:
    row = store.get(rid)
    if row is None:
        raise Refused(404, "Access request not found")
    return row


def _invite_of(row: dict[str, Any]) -> dict[str, Any]:
    invite = auth_store.get_invite(row["invite_id"]) if row["invite_id"] else None
    return {"id": row["invite_id"], "expires_at": invite["expires_at"] if invite else None}


# ---------------------------------------------------------------- approve

def prepare_approve(actor: dict[str, Any], rid: str, message: str) -> Prepared:
    """Make the invitation and mark the request invited; sending the email is the caller's next step (`finish_approve`). Raises Refused."""
    with _locks[hash(rid) % len(_locks)]:
        row = require(rid)
        if row["status"] == "invited":
            return Prepared(row, None)
        default_role = policies.access_requests()["default_role"]
        try:
            grants = invites.check_grants([default_role], [], [])
            invites.vet(actor, *grants)
            expires_at = invites.expiry_for(None)
        except invites.InviteError as e:
            raise Refused(409, f"{e}. Choose another role for access requests in Account settings.") from e
        except settings_store.StoreError as e:  # the admin may not hand this role out (403), or it would need a second administrator's approval (409)
            raise Refused(e.status, str(e)) from e
        if settings_store.username_in_use(row["email"]):
            raise Refused(409, "This address already has an account")
        name = _actor_name(actor)
        previous = store.begin_approval(rid, actor["id"], name, message)
        _audit(actor, "access_request.approved", row, {"role": default_role})
        try:
            invite, token = invites.create(row["email"], *grants, message, actor, expires_at)
        except invites.InviteError as e:
            store.revert_approval(rid, previous or "pending", name, str(e))
            raise Refused(409, str(e)) from e
        try:
            updated = store.finish_invited(rid, invite["id"], name)
        except Exception:
            auth_store.revoke_invite(invite["id"])  # no invitation without a request that points at it
            raise
        identity_audit(actor, "invite.create", "invite", invite["id"], row["email"], {"roles": grants[0], "groups": [], "workspaces": [], "expires_at": expires_at, "via": "access request"})
        _audit(actor, "access_request.invited", row, {"invite_id": invite["id"]})
        return Prepared(updated, invite, token)


def _already(prep: Prepared) -> dict[str, Any]:
    return {"request": view(prep.request), "invite": _invite_of(prep.request), "link": None, "emailed": False, "email_error": None}


def finish_approve(actor: dict[str, Any], prep: Prepared, sent: bool, error: str | None) -> dict[str, Any]:
    """Record how the email went and build the answer; the link goes back to the admin only when nobody emailed it."""
    assert prep.invite is not None and prep.token is not None
    store.note(prep.request["id"], _actor_name(actor), "email_sent" if sent else "email_failed", "" if sent else (error or ""))
    row = store.get(prep.request["id"]) or prep.request
    return {"request": view(row), "invite": {"id": prep.invite["id"], "expires_at": prep.invite["expires_at"]}, "link": None if sent else invites.invite_url(prep.token),
            "emailed": sent, "email_error": None if sent else error}


def approve(actor: dict[str, Any], rid: str, message: str) -> dict[str, Any]:
    prep = prepare_approve(actor, rid, message)
    if prep.invite is None:
        return _already(prep)
    sent, error = invites.deliver(prep.invite, prep.token or "")
    return finish_approve(actor, prep, sent, error)


# ---------------------------------------------------------------- decline and delete

def decline(actor: dict[str, Any], rid: str, message: str) -> dict[str, Any]:
    with _locks[hash(rid) % len(_locks)]:
        row = require(rid)
        if row["status"] == "invited":
            raise Refused(409, "This request already has an invitation. Revoke the invitation first, or leave it.")
        updated, changed = store.decline(rid, actor["id"], _actor_name(actor), message)
    emailed = False
    if changed:
        _audit(actor, "access_request.declined", row, {"message": bool(message)})
        if message and mailer.configured():
            emailed, error = mailer.send(row["email"], *mailer.access_declined_message(message))
            store.note(rid, _actor_name(actor), "email_sent" if emailed else "email_failed", "" if emailed else (error or ""))
            updated = store.get(rid)
    return {"request": view(updated or row), "emailed": emailed}


def delete(actor: dict[str, Any], rid: str) -> None:
    """Only a declined request is deleted; a missing one is fine (a second click)."""
    row = store.get(rid)
    with _locks[hash(rid) % len(_locks)]:
        outcome = store.delete_declined(rid)
    if outcome == "refused":
        raise Refused(409, "Only a declined request can be deleted")
    if outcome == "deleted" and row is not None:
        _audit(actor, "access_request.deleted", row)


# ---------------------------------------------------------------- bulk

def _failure(rid: str, e: Refused) -> dict[str, Any]:
    row = store.get(rid)
    return {"id": rid, "ok": False, "status": row["status"] if row else None, "link": None, "emailed": False, "error": e.detail}


def bulk(actor: dict[str, Any], action: str, ids: list[str], message: str) -> list[dict[str, Any]]:
    """One result per id, in order; a failure never stops the rest. Approvals make their invitations one after the other and send the emails together."""
    if action == "decline":
        def one(rid: str) -> dict[str, Any]:
            try:
                done = decline(actor, rid, message)
            except Refused as e:
                return _failure(rid, e)
            return {"id": rid, "ok": True, "status": done["request"]["status"], "link": None, "emailed": done["emailed"], "error": None}

        with ThreadPoolExecutor(max_workers=min(8, len(ids))) as pool:
            return list(pool.map(one, ids))
    results: list[dict[str, Any] | None] = [None] * len(ids)
    made: list[tuple[int, Prepared]] = []
    for i, rid in enumerate(ids):
        try:
            prep = prepare_approve(actor, rid, message)
        except Refused as e:
            results[i] = _failure(rid, e)
            continue
        if prep.invite is None:
            results[i] = {"id": rid, "ok": True, "status": "invited", "link": None, "emailed": False, "error": None}
        else:
            made.append((i, prep))
    sent = invites.deliver_all([(p.invite, p.token or "") for _, p in made if p.invite is not None])
    for (i, prep), (ok, error) in zip(made, sent):
        done = finish_approve(actor, prep, ok, error)
        results[i] = {"id": ids[i], "ok": True, "status": done["request"]["status"], "link": done["link"], "emailed": ok, "error": None}
    return [r for r in results if r is not None]
