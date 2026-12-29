// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import {
  BadgeCheck, BookOpen, Briefcase, ChartPie, Database, Factory, Gauge, Globe, GraduationCap, HeartPulse, Landmark, Leaf, Megaphone, Scale, Server,
  ShieldCheck, ShoppingBasket, Truck, Users, type LucideIcon,
} from "lucide-react";
import { IconTile, type Hue } from "@/components/shell";
import { ASSET_ICON } from "@/components/shell/assetIcons";
import type { AssetType } from "./types";

export const DOMAIN_ICONS: Record<string, LucideIcon> = {
  briefcase: Briefcase, landmark: Landmark, users: Users, "chart-pie": ChartPie, megaphone: Megaphone, "shopping-basket": ShoppingBasket, truck: Truck,
  gauge: Gauge, scale: Scale, server: Server, leaf: Leaf, database: Database, "book-open": BookOpen, "shield-check": ShieldCheck, "heart-pulse": HeartPulse,
  "graduation-cap": GraduationCap, factory: Factory, globe: Globe,
};

/** Domain colors are stored with the domain as hex (the API only accepts #rrggbb), so they follow the OLED accent hues. */
export const DOMAIN_COLORS = ["#4f9dff", "#34d399", "#fbbf24", "#fb7185", "#a78bfa", "#22d3ee", "#f472b6", "#94a3b8"];
export const DEFAULT_DOMAIN_COLOR = DOMAIN_COLORS[0];

/** One accent hue per asset type, shared by Discover cards, previews and the lineage graph. */
export const TYPE_HUE: Record<string, Hue> = {
  table: "blue", view: "cyan", column: "violet", dbt_model: "amber", notebook: "amber", query: "violet", dashboard: "emerald", vyx: "rose", job: "cyan",
  docintel_project: "violet", docintel_schema: "violet", docintel_taxonomy: "violet", docintel_policy: "violet",
};

export const TYPE_SINGULAR: Record<string, string> = {
  table: "Table", view: "View", column: "Column", dbt_model: "dbt model", notebook: "Notebook", query: "Query", dashboard: "Dashboard", vyx: "Vyx space", job: "Job",
  docintel_project: "Document project", docintel_schema: "Extraction schema", docintel_taxonomy: "Taxonomy", docintel_policy: "Decision policy",
};
export const TYPE_PLURAL: Record<string, string> = {
  table: "Tables", view: "Views", column: "Columns", dbt_model: "dbt models", notebook: "Notebooks", query: "Queries", dashboard: "Dashboards", vyx: "Vyx spaces", job: "Jobs",
  docintel_project: "Document projects", docintel_schema: "Extraction schemas", docintel_taxonomy: "Taxonomies", docintel_policy: "Decision policies",
};
export const TYPE_ORDER: AssetType[] = ["table", "view", "column", "dbt_model", "notebook", "query", "dashboard", "vyx", "job", "docintel_project", "docintel_schema", "docintel_taxonomy", "docintel_policy"];

export function AssetIcon({ type, size = 16, className }: { type: string; size?: number; className?: string }) {
  const I = ASSET_ICON[type] ?? Briefcase;
  return <I size={size} className={className} aria-hidden />;
}

/** Tinted tile behind an asset type icon (cards, previews), in the hue of the type. */
export function TypeTile({ type, size = "md" }: { type: string; size?: "xs" | "sm" | "md" | "lg" }) {
  const I = ASSET_ICON[type] ?? Briefcase;
  return <IconTile icon={<I aria-hidden />} hue={TYPE_HUE[type] ?? "blue"} size={size} />;
}

/** Glyph color of a stored domain color: pulled towards the text color so it stays readable on both dark and light surfaces. */
export const domainInk = (color: string) => `color-mix(in srgb, ${color} 70%, var(--text))`;

export function DomainTile({ icon, color, size = 40 }: { icon: string; color: string; size?: number }) {
  const I = DOMAIN_ICONS[icon] ?? Briefcase;
  return (
    <span style={{ width: size, height: size, background: `color-mix(in srgb, ${color} 16%, transparent)`, color: domainInk(color), boxShadow: `inset 0 0 0 1px color-mix(in srgb, ${color} 38%, transparent)` }}
      className="grid shrink-0 place-items-center rounded-lg">
      <I size={Math.round(size * 0.45)} aria-hidden />
    </span>
  );
}

export function CertifiedMark({ size = 14 }: { size?: number }) {
  return <span title="Certified" className="inline-flex shrink-0 text-[var(--link)]"><BadgeCheck size={size} aria-label="Certified" /></span>;
}

const DAY = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" });
export const fmtDay = (ms: number | null | undefined) => (ms == null ? "" : DAY.format(new Date(ms)));

/** Where an asset lives: catalog.schema for tables and views, the table for columns, the folder or kind path otherwise. */
export function locationOf(a: { type: string; fqn: string; schema: string | null; parent: string | null }): string {
  if (a.type === "table" || a.type === "view") return a.fqn.split(".").slice(0, -1).join(".");
  if (a.type === "column") return a.parent ?? a.fqn;
  return a.schema ?? a.fqn;
}
