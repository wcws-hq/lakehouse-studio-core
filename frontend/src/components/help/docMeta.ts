// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import {
  Activity, BadgeCheck, Building2, CalendarClock, ChartPie, CircleHelp, Cpu, Database, Download, FileText, KeyRound, Layers, Library, Lightbulb, Lock, Rocket,
  Scale, Server, Share2, ShieldAlert, ShieldCheck, Sparkles, Terminal, TerminalSquare, UserPlus, UserRoundCheck, UsersRound, Workflow, type LucideIcon,
} from "lucide-react";
import type { Hue } from "@/components/shell";

/** The hue of each group of the Help center (the group titles come from backend/app/helpdocs.py GROUPS). Other groups stay blue. */
const GROUP_HUE: Record<string, Hue> = {
  "Get started": "blue",
  "Work with data": "cyan",
  "Administer": "amber",
  "Build and extend": "violet",
  "Self-hosting and licensing": "emerald",
  "Reference": "rose",
};

export const groupHue = (group: string): Hue => GROUP_HUE[group] ?? "blue";

const DOC_ICON: Record<string, LucideIcon> = {
  "getting-started": Rocket,
  "concepts": Lightbulb,
  "sql-editor": TerminalSquare,
  "dashboard-visualizations": ChartPie,
  "ai-functions": Cpu,
  "catalog": Library,
  "managed-postgresql": Database,
  "ingestion": Download,
  "dbt": Workflow,
  "jobs": CalendarClock,
  "vyx": Sparkles,
  "knowledge-graph": Share2,
  "data-quality": ShieldCheck,
  "governance": Scale,
  "environments": Layers,
  "account-console": Building2,
  "sign-in-and-accounts": UserRoundCheck,
  "access-requests": UserPlus,
  "sso-setup": KeyRound,
  "scim": UsersRound,
  "security-guide": ShieldAlert,
  "operations": Activity,
  "sdk-cli": Terminal,
  "secrets": Lock,
  "deploy": Server,
  "licensing": BadgeCheck,
  "faq": CircleHelp,
};

/** Icon of a document; a document the table does not know gets the generic page. */
export const docIcon = (slug: string): LucideIcon => DOC_ICON[slug] ?? FileText;
