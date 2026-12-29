# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check: identity and role create dialogs close themselves before they navigate, and the account test email uses the branded product name.

next.config.ts sets `cacheComponents: true`, so the list page stays mounted (hidden) behind a `router.push`. A dialog left open with `busy` true would be back on its
spinner, frozen, when the person presses Back. Run: `cd backend && .venv/bin/python scripts/check_account_dialogs.py`."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "frontend" / "src" / "components"
# file -> the line of the navigation that follows a successful create or clone
DIALOGS = {
    "account/IdentityPrincipalsPage.tsx": r"router\.push\(accountHref\(kind, created\.id\)\)",
    "account/IdentityGroupsPage.tsx": r"router\.push\(`/account/groups/\$\{g\.id\}`\)",
    "admin/PrincipalsPage.tsx": r"router\.push\(`/settings/workspace/identity-and-access/",
    "admin/GroupsPage.tsx": r"router\.push\(`\$\{GROUP_HREF\}/\$\{g\.id\}`\)",
    "rbac/RolesPage.tsx": r"router\.push\(roleHref\(r\.id\)\)",
    "rbac/RoleEditor.tsx": r"setCloning\(false\); router\.push\(roleHref\(r\.id\)\)",
}


def main() -> int:
    problems: list[str] = []
    for rel, nav in DIALOGS.items():
        text = (SRC / rel).read_text()
        lines = text.splitlines()
        hits = [i for i, line in enumerate(lines) if re.search(nav, line)]
        if not hits:
            problems.append(f"{rel}: navigation after create not found (update this check)")
            continue
        for i in hits:
            window = lines[i - 1] + lines[i]
            if not re.search(r"onClose\(\)|setCloning\((null|false)\)", window):
                problems.append(f"{rel}:{i + 1}: router.push without closing the dialog first")
    branding_api = (ROOT / "backend" / "app" / "account" / "api_branding.py").read_text()
    if '"Lakehouse Studio test email"' in branding_api:
        problems.append("api_branding.py: the test email must use branding.product_name()")
    for p in problems:
        print("FAIL", p)
    print(f"{len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
