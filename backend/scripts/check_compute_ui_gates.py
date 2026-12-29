# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Static check: every button of the Managed PostgreSQL and Serverless pages that changes something is disabled without engines.manage.

The API refuses these calls with 403 (see routers/serverless.py and routers/lakebase*.py), so a button that stays enabled for an Analyst or Viewer
leads to a raw 403 toast after they filled in a dialog. Run: cd backend && .venv/bin/python scripts/check_compute_ui_gates.py
"""
import re
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "frontend" / "src" / "components"
# file -> labels of Buttons (or aria-labels of IconButtons) that call a changing endpoint
GATED = {
    "lakebase/OverviewTab.tsx": ["Start", "Restart", "Stop", "Delete clone"],
    "lakebase/DatabasesTab.tsx": ["New database", "New schema", "`Drop ${r.name}`"],
    "lakebase/ExtensionsTab.tsx": ["Install", "Update", "Drop"],
    "lakebase/extensions/SearchPanel.tsx": ["Enable", "Disable", "Search"],
    "lakebase/replication/ServerPanel.tsx": ["Restart server", "Save limits"],
    "lakebase/replication/PublicationsPanel.tsx": ["New publication", "Drop"],
    "lakebase/replication/PublicationDialog.tsx": ["Create publication"],
    "lakebase/replication/LoginPanel.tsx": ["Drop login"],
    "lakebase/replication/SlotsPanel.tsx": ["Drop"],
    "lakebase/replication/SubscriptionsPanel.tsx": ["New subscription", "Cutover", "Refresh", "Drop"],
    "lakebase/replication/SubscriptionDialog.tsx": ["Create subscription", "Check the source"],
    "compute/serverless/ServerlessPage.tsx": ["Create pool"],
    "compute/serverless/PoolDetailPage.tsx": ["Start", "Run something", "Edit", "Delete"],
}
problems = 0
for name, labels in GATED.items():
    lines = (SRC / name).read_text().splitlines()
    for label in labels:
        hits = [ln for ln in lines if (f">{label}</Button>" in ln and "disabled=" in ln.split(f">{label}</Button>")[0].rsplit("<Button", 1)[-1]) or (label.startswith("`") and f"label={{{label}}}" in ln)]
        bad = [ln for ln in hits if "canManage" not in ln]
        if not hits or bad:
            problems += 1
            print(f"FAIL {name}: '{label}' is {'not found' if not hits else 'not gated by canManage'}")
for name in ("compute/serverless/ServerlessPage.tsx", "compute/serverless/ClustersTab.tsx"):
    text = (SRC / name).read_text()
    if not re.search(r"canManage", text):
        problems += 1
        print(f"FAIL {name}: no canManage gate")
print(f"{problems} problem(s)")
sys.exit(1 if problems else 0)
