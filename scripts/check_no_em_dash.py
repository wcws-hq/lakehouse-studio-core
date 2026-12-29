#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fail when the public site and the request-access files contain an em-dash or an en-dash used as a pause.

    python scripts/check_no_em_dash.py            # exit 1 and list file:line when a dash is found
    python scripts/check_no_em_dash.py --root DIR # check another tree laid out like this one (tests run it on a copy)

House style for new user-visible copy and docs: commas, periods and colons, no em-dash (U+2014) and no en-dash (U+2013) between words. An en-dash between two
digits (a range such as 11-50 written with it) is allowed. Old files keep their dashes; this check is scoped to the files written for the public landing page and the
access-request flow, listed in SCOPE below.
"""
import argparse
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCOPE = (
    "frontend/src/app/(public)",
    "frontend/src/app/robots.ts",
    "frontend/src/app/sitemap.ts",
    "frontend/src/app/account/access-requests",
    "frontend/src/proxy.ts",
    "frontend/scripts/test-public-site.mjs",
    "frontend/src/lib/site.ts",
    "frontend/src/components/public",
    "frontend/src/components/account/AccessRequests*",
    "frontend/src/components/account/SettingsAccessRequests*",
    "docs/access-requests.md",
    "backend/app/access_requests",
    "backend/scripts/check_access_requests.py",
    "backend/scripts/check_access_matrix.py",
    "backend/scripts/check_mlflow_parity.py",
    "backend/scripts/check_mlflow_auth.py",
    "backend/app/ml/gateway.py",
    "backend/app/ml/tracking_server.py",
    "backend/app/routers/mlflow_gateway.py",
    "docs/ai-functions.md",
    "backend/app/docintel/sqlfuncs",
    "backend/scripts/check_ai_functions.py",
    "docs/onboarding-contract.md",
    "docs/getting-started.md",
    "backend/app/onboarding",
    "backend/app/routers/onboarding.py",
    "backend/scripts/check_onboarding.py",
    "frontend/src/app/get-started",
    "frontend/src/components/onboarding",
    "docs/diagnostics.md",
    "backend/app/diagnostics",
    "backend/scripts/check_diagnostics.py",
    "backend/scripts/check_direct_route_calls.py",
    "backend/scripts/check_sql_warehouses.py",
    "docs/sql-editor.md",
    "frontend/src/components/diagnostics",
    "docs/scim.md",
    "docs/rest-conventions.md",
    "backend/app/pagination.py",
    "backend/app/pagination_routes.py",
    "backend/scripts/check_pagination.py",
    "backend/scripts/pagination_inventory.py",
    "backend/app/routers/scim.py",
    "backend/scripts/check_scim.py",
    "backend/app/cron.py",
    "backend/scripts/check_jobs.py",
    "backend/scripts/check_discover_parity.py",
    "backend/scripts/check_notebooks.py",
    "backend/scripts/check_workspace_browser.py",
    "backend/scripts/check_git_folders.py",
    "backend/scripts/check_walkcore.py",
    "backend/app/learn_data.py",
    "backend/app/ops/trash_retention.py",
    "frontend/src/components/shell/RouteTitle.tsx",
    "frontend/src/components/learn/SampleDataNotice.tsx",
    "scripts/check_no_em_dash.py",
    "backend/app/errorbody.py",
    "backend/scripts/check_secrets_audit.py",
    "backend/scripts/check_tokens_sso.py",
    "backend/scripts/check_catalog_governance.py",
    "backend/scripts/check_catalog_delta.py",
    "backend/scripts/check_catalog_sharing.py",
    "backend/app/governance/grants_sql.py",
    "backend/app/governance/catalog_views.py",
    "backend/app/lakebase/autostart.py",
    "backend/app/lakebase/search.py",
    "backend/app/lakebase/lakebase_tokenizer.sql",
    "backend/app/routers/lakebase_search.py",
    "backend/scripts/check_lakebase_search.py",
    "frontend/src/components/lakebase/extensions/SearchPanel.tsx",
    "backend/scripts/check_session_envelope.py",
    "backend/scripts/check_catalog_quality.py",
    "docs/data-quality.md",
    "backend/app/quality",
    "backend/app/routers/quality.py",
    "backend/app/routers/pii.py",
    "backend/app/routers/contracts.py",
    "backend/app/routers/anomalies.py",
    "backend/app/routers/profiling.py",
    "backend/app/stores/profiling.py",
    "backend/scripts/check_catalog_profiling.py",
    "frontend/src/components/quality",
    "backend/scripts/check_hostile_inject.py",
    "backend/app/notifier.py",
    "backend/scripts/check_alerts.py",
    "backend/scripts/check_alert_webhook.py",
    "backend/scripts/check_alerts_acl.py",
    "frontend/src/components/sql/lists/AlertOwner.tsx",
    "frontend/src/components/charts/geo",
    "frontend/src/components/charts/option-map.ts",
    "frontend/src/components/charts/option-sunburst.ts",
    "frontend/src/components/charts/option-wordcloud.ts",
    "frontend/src/components/charts/wordcloud-layout.ts",
    "frontend/src/components/charts/describe.ts",
    "frontend/src/components/charts/ViewAsTable.tsx",
    "frontend/src/components/charts/SpecTableView.tsx",
    "frontend/scripts/build_geo.py",
    "frontend/scripts/check-chart-geo.ts",
    "docs/dashboard-visualizations.md",
    "backend/app/marketplace_stage.py",
    "backend/app/limits.py",
    "backend/scripts/check_marketplace_install.py",
    "frontend/src/components/marketplace/GetDataDialog.tsx",
    "backend/app/sharing",
    "backend/app/stores/sharing.py",
    "backend/app/routers/sharing.py",
    "backend/scripts/check_sharing.py",
    "backend/scripts/check_sharing_activation.py",
    "frontend/src/components/sharing",
    "docs/dashboard-pdf.md",
    "backend/app/dashboard_pdf",
    "backend/scripts/check_dashboards_pdf.py",
    "frontend/src/components/dashboards/usePdfDownload.ts",
    "backend/app/dashboard_insights.py",
    "backend/scripts/check_dashboards_insights.py",
    "frontend/src/components/dashboards/InsightsPanel.tsx",
    "backend/app/account/ip_rules.py",
    "backend/app/account/ip_access.py",
    "backend/app/account/api_ip_access.py",
    "backend/app/stores/ip_access.py",
    "backend/scripts/check_ip_access_lists.py",
    "frontend/src/components/account/SettingsIpAccessLists.tsx",
    "frontend/src/components/account/SettingsIpListDialog.tsx",
    "backend/app/account/README.md",
    "docs/security-guide.md",
    "docs/account-console.md",
    "backend/app/stores/oauth_m2m.py",
    "backend/app/auth/oauth_endpoint.py",
    "backend/app/auth/oauth_http.py",
    "backend/app/auth/oauth_u2m.py",
    "backend/app/auth/api_oauth.py",
    "backend/app/stores/oauth_u2m.py",
    "backend/scripts/check_oauth_u2m.py",
    "sdk/lakehouse_sdk/oauth.py",
    "sdk/lakehouse_sdk/oauth_browser.py",
    "frontend/src/components/auth/pages/AuthorizeApp.tsx",
    "backend/app/auth/application_id.py",
    "backend/app/routers/sp_secrets.py",
    "backend/app/account/api_sp_secrets.py",
    "backend/scripts/check_oauth_m2m.py",
    "frontend/src/components/admin/SecretsSection.tsx",
    "sdk/lakehouse_sdk/oauth.py",
    "sdk/tests/test_oauth_client.py",
    "backend/app/workspace_settings.py",
    "backend/app/routers/workspace_conf.py",
    "backend/scripts/check_workspace_conf.py",
    "frontend/src/components/shell/useCapabilities.ts",
    "backend/app/scim_core.py",
    "backend/app/account/api_scim.py",
    "backend/scripts/check_scim_account.py",
    "backend/scripts/check_sql_secret.py",
    "docs/secrets.md",
    "backend/app/governance/system_tables.py",
    "backend/app/governance/fileguard.py",
    "backend/app/engines/relations.py",
    "backend/scripts/check_system_tables.py",
    "backend/app/governance/lineage_capture.py",
    "backend/app/governance/lineage_tables.py",
    "backend/app/stores/lineage_events.py",
    "backend/app/ops/lineage_retention.py",
    "backend/scripts/check_lineage_tables.py",
    "backend/app/governance/job_tables.py",
    "backend/app/stores/jobs.py",
    "backend/scripts/check_job_system_tables.py",
    "docs/jobs.md",
    "docs/jobs-api.md",
    "backend/scripts/check_deployment_settings.py",
    "backend/scripts/check_vyx_prompt.py",
)
SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".css", ".md", ".py", ".json", ".svg", ".sh"}
EM_DASH = "\u2014"
EN_DASH = "\u2013"
EN_PAUSE = re.compile(r"(?<!\d)" + EN_DASH + "|" + EN_DASH + r"(?!\d)")  # not between two digits


def files(root: Path) -> list[Path]:
    found: set[Path] = set()
    for entry in SCOPE:
        for path in root.glob(entry):
            found.update(path.rglob("*") if path.is_dir() else [path])
    return sorted(p for p in found if p.is_file() and p.suffix in SUFFIXES)


def problems(root: Path) -> list[str]:
    bad = []
    for path in files(root):
        rel = path.relative_to(root).as_posix()
        for number, line in enumerate(path.read_text("utf-8").splitlines(), 1):
            if EM_DASH in line:
                bad.append(f"{rel}:{number}: em-dash (U+2014): use a comma, period or colon")
            if EN_PAUSE.search(line):
                bad.append(f"{rel}:{number}: en-dash (U+2013) used as a pause: use a comma, period or colon")
    return bad


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=REPO)
    args = parser.parse_args()
    root = args.root.resolve()
    checked = files(root)
    if not checked:
        print(f"no files in scope under {root}", file=sys.stderr)
        return 1
    bad = problems(root)
    for line in bad:
        print(line)
    print(f"{len(checked)} files checked, {len(bad)} problem(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
