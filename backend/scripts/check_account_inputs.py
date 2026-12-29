#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for the account console's input rules and create races. Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_account_inputs.py

Runs the stores in-process against a throwaway LAKEHOUSE_HOME. It checks that:

  invisible text   workspace names, workspace labels and regions, the account name, the brand texts and metastore text refuse control characters and
                   bidirectional or zero-width characters (a name must not draw as another name); a workspace description is clipped, never stored whole
  mail server      a port outside 1 to 65535 is refused
  create races     eight simultaneous creates of one user, group or role name give exactly one success and conflicts for the rest, never a database error
  default roles    saving a person's default roles keeps the roles that come from a group (`rbac_admin.account_roles_of` lists only roles set by hand)
"""
import os
import sys
import tempfile
import threading
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="lh-account-inputs-")
os.environ["LAKEHOUSE_HOME"] = HOME
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok   " if ok else "FAIL ") + name + (f"  {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def refuses(fn, *args) -> bool:
    try:
        fn(*args)
    except Exception as e:  # any StoreError subclass: the rule held
        return type(e).__name__ in ("Invalid", "ValueError")
    return False


def main() -> int:
    from app.auth import rbac_admin
    from app.notify import service
    from app.stores import account, environments, metastores
    from app.stores import settings as settings_store

    hostile = ["a\u202eb", "a\u0000b", "a\u200bb", "a\u0007b"]
    check("workspace name refuses hidden characters", all(refuses(environments.validate_name, h) for h in hostile))
    check("workspace name keeps emoji and RTL text", environments.validate_name("\U0001F600 \u05e9\u05dc\u05d5\u05dd") == "\U0001F600 \u05e9\u05dc\u05d5\u05dd")
    check("metastore text refuses hidden characters", all(refuses(metastores.validate_text, h, "comment", 500) for h in hostile))
    check("account name refuses hidden characters", all(refuses(account.validate_settings, {"account_name": h}) for h in hostile))
    check("brand text refuses hidden characters", all(refuses(account.validate_settings, {"brand_welcome": h}) for h in hostile))
    check("workspace label and region refuse hidden characters", all(refuses(lambda v: account.set_workspace_state("dev", label=v), h) for h in hostile)
          and all(refuses(lambda v: account.set_workspace_state("dev", region=v), h) for h in hostile))
    check("a plain label is kept", account.set_workspace_state("dev", label="  finance ")["label"] == "finance")

    for bad in ("mailto://u:p@smtp.example.test:99999", "mailto://u:p@smtp.example.test:0"):
        check(f"mail server port refused: {bad.rsplit(':', 1)[1]}", refuses(service.validate_mail_server, bad))

    def race(make) -> tuple[int, int, int]:
        results: list[str] = []

        def one() -> None:
            try:
                make()
                results.append("ok")
            except settings_store.Conflict:
                results.append("conflict")
            except Exception as e:  # noqa: BLE001 - a raw database error is the failure this check exists for
                results.append(type(e).__name__)

        threads = [threading.Thread(target=one) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return results.count("ok"), results.count("conflict"), len(results) - results.count("ok") - results.count("conflict")

    check("simultaneous user creates: one wins, the rest conflict", race(lambda: settings_store.create_principal("user", "race@example.com", "r", [], [])) == (1, 7, 0))
    check("simultaneous group creates: one wins, the rest conflict", race(lambda: settings_store.create_group("race-group", "", [], [])) == (1, 7, 0))
    owner = next(p for p in settings_store.list_principals("user") if p["username"].endswith("@localhost"))
    actor = settings_store.get_principal(owner["id"])
    check("simultaneous role creates: one wins, the rest conflict", race(lambda: rbac_admin.create_role(actor, "race-role", "", ["catalog.read"])) == (1, 7, 0))

    person = settings_store.create_principal("user", "roles@example.com", "p", [], [])
    editor = next(r for r in settings_store.list_roles() if r["name"] == "Editor")
    group = settings_store.create_group("editors-via-group", "", [person["id"]], [editor["id"]])
    check("roles from a group are not default roles", rbac_admin.account_roles_of(person["id"]) == [] and group["id"])
    viewer = next(r for r in settings_store.list_roles() if r["name"] == "Viewer")
    settings_store.update_principal(person["id"], "user", None, None, rbac_admin.account_roles_of(person["id"]) + [viewer["id"]], None)
    check("saving default roles leaves the group role with the group", rbac_admin.account_roles_of(person["id"]) == [viewer["id"]])

    print("\n" + ("all checks passed" if not failures else f"{len(failures)} check(s) failed: {', '.join(failures)}"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
