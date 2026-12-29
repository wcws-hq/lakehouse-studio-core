// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { ReactNode } from "react";
import { useRouter } from "next/navigation";
import {
  Bell, Boxes, Cloud, DatabaseZap, FileCode, FileUp, FlaskConical, Folder, GitBranch, LayoutDashboard, LayoutGrid, NotebookText, Plus,
  ServerCog, Blocks, Upload, Waypoints, Workflow,
} from "lucide-react";
import { api } from "@/app/lib";
import { READ_ONLY_REASON, useCanChange, useHeldPermission } from "@/components/auth/session";
import { VyxIcon } from "@/components/ai/vyx/VyxIcon";
import { useCreateJob } from "@/components/jobs/useCreateJob";
import { AI_NAME } from "@/lib/brand";
import { IconTile, type Hue } from "./IconTile";
import { Menu, type MenuEntry } from "./Menu";
import { cx } from "./cx";
import { toast } from "./toast";

const tile = (icon: ReactNode, hue: Hue) => <IconTile size="xs" icon={icon} hue={hue} />;

function stamp(): string {
  const d = new Date();
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

/**
 * The sidebar "New" button and its menu. Notebook, Query, Dashboard, Visual data prep and Folder are created through
 * the existing APIs right away (named with a timestamp, like the reference) and opened. Items that need input open the
 * area's own creation page; list pages open their create dialog when called with ?create=1.
 */
export function NewMenu() {
  const router = useRouter();
  const canChange = useCanChange();
  const canRun = useHeldPermission("code.execute"); // a serving endpoint runs the model's code on the server (see RUN_MODELS_REASON)

  const createJob = useCreateJob();
  const make = (what: string, create: () => Promise<string>) => async () => {
    try {
      const href = await create();
      toast.success(`${what} created`);
      router.push(href);
    } catch (e) { toast.error(e); }
  };
  const notebook = make("Notebook", async () => {
    const n = await api<{ id: string }>("/api/workspace/nodes", { method: "POST", body: JSON.stringify({ parent_id: "home", name: `New Notebook ${stamp()}`, kind: "notebook" }) });
    return `/workspace/notebook/${n.id}`;
  });

  const items: MenuEntry[] = [
    { label: "Add or upload data", icon: tile(<Upload />, "emerald"), href: "/ingestion" },
    { type: "separator" },
    { label: "Notebook", icon: tile(<NotebookText />, "violet"), onSelect: notebook },
    { label: "Query", icon: tile(<FileCode />, "cyan"), href: "/sql?new=1" },
    { label: "Dashboard", icon: tile(<LayoutDashboard />, "amber"), onSelect: make("Dashboard", async () => {
      const d = await api<{ id: string }>("/api/dashboards", { method: "POST", body: JSON.stringify({ name: `New dashboard ${stamp()}` }) });
      return `/dashboards/${d.id}`;
    }) },
    { label: `${AI_NAME} space`, icon: tile(<VyxIcon />, "rose"), href: "/vyx?create=1" },
    { label: "Visual data prep", icon: tile(<Blocks />, "blue"), onSelect: make("Data prep flow", async () => {
      const f = await api<{ id: number | string }>("/api/prep/flows", { method: "POST", body: JSON.stringify({ name: `New flow ${stamp()}`, engine: "duckdb", graph: { nodes: [], edges: [] } }) });
      return `/prep/${f.id}`;
    }) },
    { type: "separator" },
    { label: "Job", icon: tile(<Workflow />, "rose"), onSelect: () => { void createJob("job"); } },
    { label: "ETL pipeline", icon: tile(<DatabaseZap />, "emerald"), onSelect: () => { void createJob("pipeline"); } },
    { label: "Alert", icon: tile(<Bell />, "amber"), href: "/alerts?create=1" },
    { label: "Experiment", icon: tile(<FlaskConical />, "violet"), href: "/experiments?create=1" },
    { label: "Model", icon: tile(<Boxes />, "cyan"), href: "/models?create=1" },
    { label: "Managed PostgreSQL", icon: tile(<Cloud />, "blue"), href: "/compute/postgres" },
    { label: "App", icon: tile(<LayoutGrid />, "rose"), href: "/apps/create" },
    { type: "separator" },
    { label: "More", items: [
      { label: "File", icon: tile(<FileUp />, "emerald"), href: "/ingestion" },
      { label: "Folder", icon: tile(<Folder />, "amber"), onSelect: make("Folder", async () => {
        const f = await api<{ id: string }>("/api/workspace/nodes", { method: "POST", body: JSON.stringify({ parent_id: "home", name: `New folder ${stamp()}`, kind: "folder" }) });
        return `/workspace?f=${f.id}`;
      }) },
      { label: "Git folder", icon: tile(<GitBranch />, "violet"), href: "/workspace/repos?new=1" },
      { label: "SQL warehouse", icon: tile(<ServerCog />, "cyan"), href: "/compute/sql-warehouses?create=1" },
      { label: "Serving endpoint", icon: tile(<Waypoints />, "violet"), href: "/serving/new", disabled: !canRun, description: canRun ? undefined : "Needs code.execute" },
    ] },
  ];

  return (
    <Menu items={items} disabled={!canChange} side="right" sideTop={0} sideGap={4} className="w-[232px]" triggerClassName="w-full"
      trigger={
        <button type="button" aria-label="New" data-tour="new-menu" disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON}
          className={cx("ls-primary flex h-9 w-full items-center justify-center gap-2 rounded-lg text-[13px] font-semibold", canChange ? "cursor-pointer" : "cursor-not-allowed opacity-50")}>
          <Plus size={16} strokeWidth={2.4} />
          New
        </button>
      } />
  );
}
