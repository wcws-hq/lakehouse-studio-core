# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Account recovery from the server's own shell, for the case where nobody can sign in any more (lost password, lost authenticator).

    cd backend && .venv/bin/python -m app.auth.recover                       # prompts for a new password for the workspace owner
    .venv/bin/python -m app.auth.recover --user alice@example.com --reset-mfa
    .venv/bin/python -m app.auth.recover --reset-mfa --keep-password         # only remove the second factors
    .venv/bin/python -m app.auth.recover --grant-admin alice@example.com     # break-glass: make this user the active owner again (every role, no deny)
    .venv/bin/python -m app.auth.recover --disable-ip-access-lists           # the account IP access lists locked everybody out: switch them off
    LAKEHOUSE_HOME=/srv/lakehouse .venv/bin/python -m app.auth.recover       # same data directory the service uses

It works on the same files as the running service (the control directory under the launcher, the data directory otherwise), so
it needs shell access to the machine and the same LAKEHOUSE_HOME / LAKEHOUSE_CONTROL_DIR the service runs with.
Every session of the account is revoked. Nothing is sent over the network and no API token is needed.
"""
import argparse
import getpass
import os
import sys

from app.paths import DEFAULT_DATA_ROOT, control_dir


def _point_at_service_files() -> None:
    """Mirror the launcher's environment so the stores open the files the service uses. Must run before the stores are imported."""
    control = control_dir()
    if (control / "identity.sqlite").exists():
        os.environ.setdefault("LAKEHOUSE_DATA_ROOT", str(control))
        os.environ.setdefault("LAKEHOUSE_AUTH_DIR", str(control))
        os.environ.setdefault("LAKEHOUSE_IDENTITY_DB", str(control / "identity.sqlite"))
    else:  # a bare (launcher-less) install keeps everything in the data directory
        os.environ.setdefault("LAKEHOUSE_DATA_ROOT", str(DEFAULT_DATA_ROOT))


def _grant_admin(username: str) -> int:
    """Last resort when no administrator can sign in or administrators were locked out by role changes: needs shell access, like every recovery option."""
    _point_at_service_files()
    from app.auth import rbac_schema
    from app.stores import settings as settings_store

    user = next((u for u in settings_store.list_principals("user") if u["username"].lower() == username.strip().lower()), None)
    if user is None:
        print(f"error: no user named {username!r}", file=sys.stderr)
        return 1
    with settings_store._idb() as c:
        c.execute("update principals set active=1 where id=?", (user["id"],))
        c.execute("delete from role_assignments where principal_id=? and effect='deny'", (user["id"],))
        rbac_schema.seed_owner(c, user["id"])
    settings_store.record_audit("recovery", "rbac.recover.grant_admin", "user", user["id"], user["username"], {"via": "shell"}, actor_id=None)  # after the commit: a plain install keeps both in one file
    print(f"{user['username']} is now the workspace owner (Owner role, account scope).")
    return 0


def _disable_ip_access_lists() -> int:
    """The IP access lists are enforced before sign-in, so an administrator whose address changed cannot reach the page that edits them: this switches them off and disables every
    list from the shell. Nothing is deleted, so the lists can be turned on again from Settings once the right addresses are in them."""
    from app.account import ip_access

    was_on, enabled_lists = ip_access.disable_all(ip_access.Actor("recovery", "recovery"))
    if was_on or enabled_lists:
        print(f"IP access lists switched off; {enabled_lists} enabled list{'' if enabled_lists == 1 else 's'} disabled. Turn them on again in Settings, Security, IP access lists.")
    else:
        print("The IP access lists are already off and no list is enabled.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.auth.recover", description=__doc__.split("\n\n")[0])
    parser.add_argument("--user", help="username of the account to recover (default: the workspace owner)")
    parser.add_argument("--reset-mfa", action="store_true", help="also remove the account's authenticator app, passkeys and recovery codes")
    parser.add_argument("--keep-password", action="store_true", help="do not change the password (use with --reset-mfa)")
    parser.add_argument("--grant-admin", metavar="USER", help="break-glass: make USER the workspace owner (Owner role at account scope, active, deny assignments removed); changes nothing else")
    parser.add_argument("--disable-ip-access-lists", action="store_true", help="switch the account's IP access lists off and disable every list, deleting none (when a changed address locked everybody out); changes nothing else")
    args = parser.parse_args(argv)
    if args.disable_ip_access_lists:
        return _disable_ip_access_lists()
    if args.grant_admin:
        return _grant_admin(args.grant_admin)
    if args.keep_password and not args.reset_mfa:
        parser.error("--keep-password only makes sense together with --reset-mfa")

    _point_at_service_files()
    from app.auth import passwords, store
    from app.stores import settings as settings_store

    try:
        users = settings_store.list_principals("user")
        user = next((u for u in users if u["username"].lower() == args.user.strip().lower()), None) if args.user else settings_store.owner()
    except settings_store.StoreError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if user is None:
        print(f"error: no user named {args.user!r}. Known users: {', '.join(sorted(u['username'] for u in users)) or 'none'}", file=sys.stderr)
        return 1
    if not user["active"]:
        print(f"error: {user['username']} is disabled. Enable the account in Settings from another administrator first.", file=sys.stderr)
        return 1

    if not args.keep_password:
        first = getpass.getpass(f"New password for {user['username']}: ")
        if first != getpass.getpass("Repeat the password: "):
            print("error: the passwords do not match", file=sys.stderr)
            return 1
        problem = passwords.check_policy(first, user["username"])
        if problem:
            print(f"error: {problem}", file=sys.stderr)
            return 1
        store.set_hash(user["id"], passwords.hash_password(first))
    if args.reset_mfa:
        store.clear_mfa(user["id"])
    store.revoke_principal_sessions(user["id"])
    done = [] if args.keep_password else ["password set"]
    done += ["two-step verification removed"] if args.reset_mfa else []
    print(f"{user['username']}: {', '.join(done)}; all sessions signed out. Sign in at the web app.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
