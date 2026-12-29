// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** A short tip for one area of the app. `id` is the hint id kept on the server when the person dismisses it. */
export type Tip = { id: string; route: string; title: string; body: string };

/** Longest route first matters: the first tip whose route is a prefix of the path wins, so list specific routes before general ones. */
export const TIPS: Tip[] = [
  { id: "sql", route: "/sql", title: "Run only part of a query", body: "Select some SQL and press Run: only the selection runs. Press Cmd or Ctrl and Enter to run without leaving the keyboard." },
  { id: "catalog", route: "/catalog", title: "Tables carry their rules with them", body: "Open any table to see its columns, who can read it, its lineage and its quality checks in one place." },
  { id: "dashboards", route: "/dashboards", title: "Dashboards come from queries", body: "Add a dataset from a saved query, drop a chart on the canvas and share the result with a group." },
  { id: "jobs", route: "/jobs", title: "Give every job a retry and an owner", body: "Open a job to set retries, a schedule and who is told when a run fails." },
  { id: "compute", route: "/compute", title: "Warehouses start on demand", body: "A SQL warehouse starts when the first query reaches it and stops when it is idle, so you do not need to manage it by hand." },
  { id: "ai-gateway", route: "/ai-gateway", title: "Test a provider before you rely on it", body: "Add a provider key, press Test connection, and only then route teams to it. Keys are stored sealed." },
  { id: "vyx", route: "/vyx", title: "Vyx works inside your permissions", body: "It can only read what you can read. Pick a permission mode before you let it run anything on its own." },
  { id: "discover", route: "/discover", title: "Add terms and owners", body: "A glossary term and a domain on a table make it easy for others to find it and trust it." },
  { id: "quality", route: "/quality", title: "Start with a few rules", body: "Add checks for nulls and duplicates on your most important tables. A small set that you watch beats a large set nobody reads." },
  { id: "ingestion", route: "/ingestion", title: "Upload first, connect later", body: "A file upload is the quickest way to see real data in the catalog. Connectors can follow once you have a use for them." },
  { id: "ops", route: "/ops", title: "Check backups before you need them", body: "A backup you have never restored is a guess. Run a restore test from the Backups page once the data matters." },
];

/** The tip for a path, or null. A tip that was dismissed is skipped by the caller. */
export function tipFor(path: string): Tip | null {
  return TIPS.find((t) => path === t.route || path.startsWith(`${t.route}/`)) ?? null;
}
