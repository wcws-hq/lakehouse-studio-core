# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The fourteen phases of the setup companion, in order. A step names one of these ids."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Phase:
    id: str
    number: int
    title: str
    summary: str


PHASES: tuple[Phase, ...] = (
    Phase("welcome", 0, "Welcome and profile", "Tell us about your organization so we can recommend the right setup."),
    Phase("workspace", 1, "Workspace basics", "Name the workspace, set the time zone, theme and branding."),
    Phase("security", 2, "Security hardening", "Passwords, second factors, sessions, single sign-on, tokens, audit and a safe way back in."),
    Phase("people", 3, "People and access", "Invite your team, give them roles and groups, and decide how table access works."),
    Phase("compute", 4, "Compute", "Engines, SQL warehouses, serverless pools and environments."),
    Phase("data", 5, "Connect and ingest data", "Sample data, uploads, connectors, cloud connections, volumes, Visual Data Prep and dbt."),
    Phase("governance", 6, "Catalog and governance", "Catalogs, access rules, personal data, masking, contracts, quality, glossary and lineage."),
    Phase("ai", 7, "AI and Vyx", "Model providers, AI governance, encryption, the assistant, MCP servers, AI Search and Document Intelligence."),
    Phase("analytics", 8, "Analytics", "Your first query, notebook and dashboard, alerts, schedules and sharing."),
    Phase("ml", 9, "ML and serving", "Experiments, the feature store, the model registry, serving and evaluations."),
    Phase("automation", 10, "Automation and apps", "Jobs, notifications, apps, Delta Sharing, the marketplace and Git folders."),
    Phase("lakebase", 11, "Managed PostgreSQL", "A managed Postgres instance with extensions, the Data API, backups and pooling."),
    Phase("operations", 12, "Operations and safety", "Backups, diagnostics, monitoring, maintenance, updates and automation access."),
    Phase("golive", 13, "Go live", "Your readiness score, a self-test of the whole platform and a summary you can keep."),
)
BY_ID = {p.id: p for p in PHASES}
IDS = tuple(p.id for p in PHASES)
