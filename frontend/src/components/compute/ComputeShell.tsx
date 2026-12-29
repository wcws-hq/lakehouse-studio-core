// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { Cloud, Cpu, Database, ScanSearch, Server, Warehouse, Zap } from "lucide-react";
import { Page, PageHeader, Tabs, type Hue, type TabItem } from "@/components/shell";

type Section = { label: string; href: string; blurb: string; icon: ReactNode; hue: Hue };

const SECTIONS: Section[] = [
  { label: "Compute resources", href: "/compute", blurb: "Engines and hosts that run queries, jobs and dbt for this workspace.", icon: <Cpu />, hue: "blue" },
  { label: "SQL warehouses", href: "/compute/sql-warehouses", blurb: "SQL-optimized compute for querying and exploring your data.", icon: <Warehouse />, hue: "cyan" },
  { label: "Managed PostgreSQL", href: "/compute/postgres", blurb: "Managed PostgreSQL: databases, extensions, Data API, backups and recovery, and connections.", icon: <Database />, hue: "emerald" },
  { label: "AI Search", href: "/compute/ai-search", blurb: "Vector indexes over your tables and documents for agents, MCP and retrieval.", icon: <ScanSearch />, hue: "violet" },
  { label: "Cloud connections", href: "/compute/clouds", blurb: "Cloud accounts, VPS providers and SSH hosts that jobs, engines and dbt can run on.", icon: <Cloud />, hue: "cyan" },
  { label: "Instances", href: "/compute/instances", blurb: "Virtual machines across your connected clouds: launch, start, stop and terminate.", icon: <Server />, hue: "amber" },
  { label: "Serverless", href: "/compute/serverless", blurb: "On-demand workers that start when work arrives and scale to zero when idle.", icon: <Zap />, hue: "rose" },
];

const TABS: TabItem[] = SECTIONS.map((s) => ({ value: s.href, label: s.label, href: s.href }));

/** A detail page (/compute/clouds/<id>, /compute/ai-search/<name>) brings its own breadcrumb header instead of the tab strip. */
const DETAIL = /^\/compute\/(clouds|serverless|ai-search)\/[^/]+/;

export default function ComputeShell({ children }: { children: ReactNode }) {
  const path = usePathname();
  if (DETAIL.test(path)) return <Page>{children}</Page>;
  const active = [...SECTIONS].reverse().find((t) => (t.href === "/compute" ? path === "/compute" : path.startsWith(t.href))) ?? SECTIONS[0];
  return (
    <Page>
      <PageHeader title="Compute" description={active.blurb} icon={active.icon} iconHue={active.hue}
        tabs={<div className="overflow-x-auto"><Tabs tabs={TABS} value={active.href} /></div>} className="mb-0" />
      <div className="pt-4">{children}</div>
    </Page>
  );
}
