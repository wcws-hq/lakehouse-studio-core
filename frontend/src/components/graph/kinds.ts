// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import {
  BookOpen, Boxes, Braces, Bot, Briefcase, Database, FileCode, FlaskConical, Hammer, Layers, LayoutDashboard, Network, NotebookText, Search, Sprout, SquareCheck,
  Table2, Tag, Users, User, Waypoints, Workflow, Box, Sheet, type LucideIcon,
} from "lucide-react";
import { VyxIcon } from "@/components/ai/vyx/VyxIcon";
import type { Hue } from "@/components/shell";

/** One look per entity kind, shared by the canvas, the side panel, the glossary and the insight lists. Colors are design-system hues, so a re-skin follows. */
export const KIND_STYLE: Record<string, { icon: LucideIcon; hue: Hue }> = {
  table: { icon: Table2, hue: "blue" },
  view: { icon: Sheet, hue: "blue" },
  column: { icon: Braces, hue: "cyan" },
  dbt_model: { icon: Hammer, hue: "violet" },
  dbt_seed: { icon: Sprout, hue: "emerald" },
  dbt_source: { icon: Database, hue: "amber" },
  dbt_snapshot: { icon: Box, hue: "cyan" },
  dbt_test: { icon: SquareCheck, hue: "emerald" },
  query: { icon: FileCode, hue: "cyan" },
  notebook: { icon: NotebookText, hue: "amber" },
  dashboard: { icon: LayoutDashboard, hue: "rose" },
  dataset: { icon: Layers, hue: "rose" },
  job: { icon: Workflow, hue: "amber" },
  vyx: { icon: VyxIcon as LucideIcon, hue: "violet" },
  agent: { icon: Bot, hue: "violet" },
  model: { icon: Boxes, hue: "emerald" },
  model_version: { icon: Boxes, hue: "emerald" },
  experiment: { icon: FlaskConical, hue: "emerald" },
  feature_view: { icon: Layers, hue: "cyan" },
  endpoint: { icon: Waypoints, hue: "emerald" },
  vector_index: { icon: Search, hue: "violet" },
  user: { icon: User, hue: "blue" },
  group: { icon: Users, hue: "blue" },
  domain: { icon: Briefcase, hue: "amber" },
  tag: { icon: Tag, hue: "cyan" },
  term: { icon: BookOpen, hue: "rose" },
};

export const FALLBACK_STYLE = { icon: Network, hue: "blue" as Hue };
export const styleOf = (kind: string) => KIND_STYLE[kind] ?? FALLBACK_STYLE;

export const GRAPH_TABS = [
  { value: "explorer", label: "Explorer" },
  { value: "glossary", label: "Glossary" },
  { value: "insights", label: "Insights" },
] as const;
export type GraphTab = (typeof GRAPH_TABS)[number]["value"];

export const SEVERITY_LABEL: Record<string, string> = {
  breaks: "Breaks", may_break: "May break", unverified: "Unverified", cascades: "Affected downstream",
};

