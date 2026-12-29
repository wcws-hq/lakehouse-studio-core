// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import {
  Activity, Bell, Blocks, Boxes, Bug, Cloud, CloudCog, Compass, Cpu, DatabaseZap, FileCode, FlaskConical, GitBranch, GraduationCap, Hammer, History, House, Layers,
  LayoutDashboard, ListChecks, Network, PanelLeft, ScanText, Settings, Shapes, Share2, ServerCog, ShieldCheck, Sparkles, SquareTerminal, Store, Waypoints, Workflow, Clock, Rocket,
  type LucideIcon,
} from "lucide-react";
import { VyxIcon } from "@/components/ai/vyx/VyxIcon";

type NavItem = {
  label: string;
  href: string;
  icon: LucideIcon;
  /** Extra path prefixes that also mark this item active (for example the legacy /warehouses detail pages). */
  match?: string[];
};
export type NavSection = { id: string; title?: string; items: NavItem[] };

/**
 * Single source of truth for sidebar navigation: section order, labels and icons mirror the reference workspace.
 * Every href MUST have a page under src/app. The active item is the one with the longest matching prefix.
 */
export const NAV: NavSection[] = [
  { id: "main", items: [
    { label: "Home", href: "/", icon: House },
    { label: "Get started", href: "/get-started", icon: Rocket },
    { label: "Learn", href: "/learn", icon: GraduationCap },
    { label: "Workspace", href: "/workspace", icon: PanelLeft },
    { label: "Recents", href: "/recents", icon: Clock },
    { label: "Catalog", href: "/catalog", icon: Shapes },
    { label: "Jobs & Pipelines", href: "/jobs", icon: Workflow },
    { label: "Compute", href: "/compute", icon: Cloud },
    { label: "Discover", href: "/discover", icon: Compass },
    { label: "Marketplace", href: "/marketplace", icon: Store },
  ] },
  { id: "sql", title: "SQL", items: [
    { label: "SQL Editor", href: "/sql", icon: SquareTerminal },
    { label: "Queries", href: "/queries", icon: FileCode },
    { label: "Dashboards", href: "/dashboards", icon: LayoutDashboard },
    { label: "Vyx", href: "/vyx", icon: VyxIcon },
    { label: "Alerts", href: "/alerts", icon: Bell },
    { label: "Query History", href: "/history", icon: History },
    { label: "SQL Warehouses", href: "/compute/sql-warehouses", icon: ServerCog, match: ["/warehouses"] },
  ] },
  { id: "data-engineering", title: "Data Engineering", items: [
    { label: "Runs", href: "/jobs/runs", icon: ListChecks },
    { label: "Data Ingestion", href: "/ingestion", icon: DatabaseZap },
    { label: "Document Intelligence", href: "/docintel", icon: ScanText },
    { label: "Visual Data Prep", href: "/prep", icon: Blocks },
    { label: "dbt Project", href: "/dbt", icon: Hammer },
    { label: "Lineage", href: "/lineage", icon: GitBranch },
    { label: "Knowledge Graph", href: "/graph", icon: Share2 },
    { label: "Data Quality", href: "/quality", icon: ShieldCheck },
  ] },
  { id: "ai-ml", title: "AI/ML", items: [
    { label: "Playground", href: "/playground", icon: Sparkles },
    { label: "AI Gateway", href: "/ai-gateway", icon: Network },
    { label: "Experiments", href: "/experiments", icon: FlaskConical },
    { label: "Features", href: "/features", icon: Layers },
    { label: "Models", href: "/models", icon: Boxes },
    { label: "Serving", href: "/serving", icon: Waypoints },
  ] },
  { id: "platform", title: "Platform", items: [
    { label: "Cloud", href: "/compute/clouds", icon: CloudCog },
    { label: "Engines", href: "/engines", icon: Cpu },
    { label: "Operations", href: "/ops", icon: Activity },
    { label: "Diagnostics", href: "/ops/diagnostics", icon: Bug },
    { label: "Settings", href: "/settings", icon: Settings },
  ] },
];

/** Routes where the editor needs the full width: the sidebar auto-collapses and the content has no gutter. */
const EDITOR_ROUTES = ["/workspace/notebook/", "/dashboards/", "/prep/"];

export function isEditorRoute(path: string): boolean {
  return EDITOR_ROUTES.some((r) => path.startsWith(r));
}

/** Longest-prefix match of the current path against the nav items. */
export function activeHref(path: string): string | null {
  let best: string | null = null;
  let bestLen = -1;
  for (const s of NAV) {
    for (const it of s.items) {
      for (const p of [it.href, ...(it.match ?? [])]) {
        const hit = p === "/" ? path === "/" : path === p || path.startsWith(p + "/");
        if (hit && p.length > bestLen) { best = it.href; bestLen = p.length; }
      }
    }
  }
  return best;
}

/** Pages that are reachable from menus and links but have no sidebar item. */
const EXTRA_TITLES: [string, string][] = [
  ["/apps", "Apps"], ["/account", "Account console"], ["/help", "Help center"], ["/workspaces", "Workspaces"],
];

/** The page name for the browser tab and history: the sidebar item that is active for the path, else the page families outside the sidebar. */
export function routeTitle(path: string): string | null {
  const href = activeHref(path);
  const hit = NAV.flatMap((s) => s.items).find((i) => i.href === href);
  if (hit) return hit.href === "/" ? null : hit.label;
  return EXTRA_TITLES.find(([p]) => path === p || path.startsWith(p + "/"))?.[1] ?? null;
}
