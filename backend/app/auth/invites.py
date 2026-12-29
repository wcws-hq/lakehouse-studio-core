# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Invitations: an administrator invites an email address with roles, groups and workspaces already chosen. The person opens a one-time link,
sets a password (or signs in through single sign-on, which applies the invitation on the first sign-in) and the account is created with exactly
what was granted. Only a SHA-256 hash of the link token is stored, so a copy of the database cannot be turned into working links."""
import csv
import hashlib
import io
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from app.account import assignments, policies
from app.auth import mailer, rbac, rbac_admin, store
from app.stores import environments as control
from app.stores import settings as settings_store

MAX_EMAILS = 100
MAX_BULK_ROWS = 200


class InviteError(ValueError):
    """A problem with the request whose message is safe to show to the administrator."""


def new_token() -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    return token, hash_token(token)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def clean_email(raw: str) -> str:
    try:
        return settings_store.normalize_email(raw)
    except settings_store.Invalid as e:
        raise InviteError(f"'{raw.strip()[:80]}' is not a valid email address ({e})") from e


def _day(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def invite_url(token: str) -> str:
    return mailer.link(f"/invite/{token}")


def _existing_user(email: str) -> dict[str, Any] | None:
    return next((p for p in settings_store.list_principals("user") if p["username"].lower() == email), None)


def vet(actor: dict[str, Any], role_ids: list[str], group_ids: list[str], workspaces: list[str]) -> None:
    """What an invitation may grant is what its creator may hand out. Its roles and groups apply at account scope (every workspace), so the creator needs
    identity.manage there or the account admin role and may not go beyond their own permissions (the Owner role only from the owner, administrative roles through
    approval when that is on); pre-assigning workspaces is for account admins. Raises a StoreError: 403, or 409 when approval is needed."""
    if not (role_ids or group_ids or workspaces):
        return
    with rbac.use_environment(None):  # judged at account scope, whatever workspace the request names
        rbac_admin.guard_role_grant(actor, None, role_ids)
        rbac_admin.guard_group_membership(actor, None, group_ids)
        if workspaces:
            rbac_admin.require_account_admin(actor, "pre-assign workspaces in an invitation")


def recheck(invite: dict[str, Any]) -> None:
    """When the invitation is accepted: its creator, as they are now (a person who lost the role, was deactivated or deleted since cannot have invited with it), may
    still hand out what it grants. Raises InviteError."""
    if not (invite["role_ids"] or invite["group_ids"] or invite["workspaces"]):
        return
    try:
        creator = settings_store.get_principal(invite["created_by"], "user")
        if not creator["active"]:
            raise InviteError("The person who invited you is deactivated")
        vet(creator, invite["role_ids"], invite["group_ids"], invite["workspaces"])
    except settings_store.StoreError as e:
        raise InviteError(str(e)) from e


def check_grants(role_ids: list[str], group_ids: list[str], workspaces: list[str]) -> tuple[list[str], list[str], list[str]]:
    roles = {r["id"] for r in settings_store.list_roles()}
    groups = {g["id"] for g in settings_store.list_groups()}
    bad_roles = [r for r in role_ids if r not in roles]
    bad_groups = [g for g in group_ids if g not in groups]
    bad_ws = [w for w in workspaces if control.find_env(w) is None]
    if bad_roles:
        raise InviteError("One of the chosen roles no longer exists")
    if bad_groups:
        raise InviteError("One of the chosen groups no longer exists")
    if bad_ws:
        raise InviteError(f"Unknown workspace: {bad_ws[0]}")
    return list(dict.fromkeys(role_ids)), list(dict.fromkeys(group_ids)), list(dict.fromkeys(workspaces))


def expiry_for(days: int | None) -> int:
    days = days if days is not None else policies.invite_expiry_days()
    if not 1 <= days <= 30:
        raise InviteError("An invitation can last between 1 and 30 days")
    return int(time.time()) + days * 86400


def create(email: str, role_ids: list[str], group_ids: list[str], workspaces: list[str], note: str, actor: dict[str, Any], expires_at: int) -> tuple[dict[str, Any], str]:
    """Store one invitation (an earlier pending one for the same address is revoked) and return it with its one-time link token."""
    if _existing_user(email):
        raise InviteError("This address already has an account")
    for old in store.pending_invites_for(email):
        store.revoke_invite(old["id"])
    token, digest = new_token()
    row = {"id": secrets.token_hex(6), "token_hash": digest, "email": email, "role_ids": role_ids, "group_ids": group_ids, "workspaces": workspaces,
           "note": note.strip()[:500], "created_by": actor["id"], "created_by_name": actor["display_name"] or actor["username"], "created_at": int(time.time()), "expires_at": expires_at}
    store.create_invite(row)
    return store.get_invite(row["id"]) or row, token


def deliver(invite: dict[str, Any], token: str) -> tuple[bool, str | None]:
    """Email the link when an email server exists. (sent, why it was not)."""
    subject, body = mailer.invite_message(invite["created_by_name"], invite_url(token), _day(invite["expires_at"]), invite["note"])
    sent, error = mailer.send(invite["email"], subject, body)
    store.note_invite_sent(invite["id"], sent, None if sent else error)
    return sent, None if sent else error


def deliver_all(items: list[tuple[dict[str, Any], str]]) -> list[tuple[bool, str | None]]:
    """Send several invitations at once; a slow mail server would otherwise make a 100 row import take minutes."""
    if not mailer.configured():
        for invite, _ in items:
            store.note_invite_sent(invite["id"], False, "No email server is set up")
        return [(False, "No email server is set up")] * len(items)
    with ThreadPoolExecutor(max_workers=min(8, max(len(items), 1))) as pool:
        return list(pool.map(lambda pair: deliver(*pair), items))


def parse_csv(text: str, role_names: dict[str, str], group_names: dict[str, str]) -> list[dict[str, Any]]:
    """Rows of `email[,role][,group][,workspace]` (a header row is optional, several names in one cell are separated by `;`). Names are looked up
    case-insensitively; an unknown name makes that row an error rather than silently granting less."""
    rows = [r for r in csv.reader(io.StringIO(text.strip())) if any(c.strip() for c in r)]
    if rows and rows[0] and rows[0][0].strip().lower() in ("email", "e-mail", "email address"):
        rows = rows[1:]
    if len(rows) > MAX_BULK_ROWS:
        raise InviteError(f"A file can hold at most {MAX_BULK_ROWS} invitations")
    out: list[dict[str, Any]] = []
    for r in rows:
        cells = [c.strip() for c in r] + [""] * 4
        item: dict[str, Any] = {"email": cells[0], "role_ids": [], "group_ids": [], "workspaces": [], "error": None}
        for cell, lookup, key, label in ((cells[1], role_names, "role_ids", "role"), (cells[2], group_names, "group_ids", "group")):
            for name in [n.strip() for n in cell.split(";") if n.strip()]:
                found = lookup.get(name.lower())
                if found is None:
                    item["error"] = f"Unknown {label}: {name}"
                else:
                    item[key].append(found)
        for slug in [n.strip() for n in cells[3].split(";") if n.strip()]:
            if control.find_env(slug) is None:
                item["error"] = f"Unknown workspace: {slug}"
            else:
                item["workspaces"].append(slug)
        out.append(item)
    return out


# ---------------------------------------------------------------- accepting

def grant(principal: dict[str, Any], invite: dict[str, Any], actor: str) -> None:
    """Give an existing account what the invitation grants (roles and groups added to what they have, workspace membership) and mark it accepted."""
    role_ids = list(dict.fromkeys([*(r["id"] for r in principal["roles"]), *invite["role_ids"]]))
    group_ids = list(dict.fromkeys([*(g["id"] for g in principal["groups"]), *invite["group_ids"]]))
    known_roles = {r["id"]: r["name"] for r in settings_store.list_roles()}
    known_groups = {g["id"] for g in settings_store.list_groups()}
    settings_store.update_principal(principal["id"], "user", None, None, [r for r in role_ids if r in known_roles], [g for g in group_ids if g in known_groups])
    names = [known_roles[r] for r in invite["role_ids"] if r in known_roles]
    for slug in invite["workspaces"]:
        if control.find_env(slug) is not None and names:
            assignments.assign(slug, principal["id"], names, actor)


def has_pending(email: str) -> bool:
    return bool(store.pending_invites_for(email))


def apply_pending(email: str, principal: dict[str, Any]) -> None:
    """Single sign-on creates or links the account first; every pending invitation for that address is applied to it then, once its creator may still hand it out."""
    for invite in store.pending_invites_for(email):
        try:
            recheck(invite)
        except InviteError as e:
            store.revoke_invite(invite["id"])
            settings_store.record_audit(principal["username"], "invite.accept", "invite", invite["id"], invite["email"], {"via": "single sign-on", "refused": str(e)}, "denied",
                                        actor_id=principal["id"])
            continue
        if store.accept_invite(invite["id"], principal["id"]):
            grant(principal, invite, invite["created_by_name"])
            settings_store.record_audit(principal["username"], "invite.accept", "user", principal["id"], invite["email"], {"via": "single sign-on"}, actor_id=principal["id"])
