// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronDown, DatabaseZap, Route, Workflow } from "lucide-react";
import { Button, IconTile, Menu, PageHeader, Tabs, type Hue, type MenuEntry } from "@/components/shell";
import { FeedbackLink } from "@/components/ml/FeedbackLink";
import { LearnMore } from "@/components/help/LearnMore";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import { useCreateJob } from "./useCreateJob";
import type { Kind } from "./types";

/** A card or menu row of the Create menu: a page to open (`href`) or a job or pipeline to create right away (`kind`). */
export const CREATE_OPTIONS: ({ title: string; text: string; icon: typeof Workflow; hue: Hue } & ({ href: string; kind?: undefined } | { kind: Kind; href?: undefined }))[] = [
  { href: "/ingestion", title: "Ingestion pipeline", text: "Ingest data from files, databases and APIs", icon: DatabaseZap, hue: "cyan" },
  { kind: "pipeline", title: "ETL pipeline", text: "Build ETL pipelines that run dbt models", icon: Route, hue: "violet" },
  { kind: "job", title: "Job", text: "Orchestrate dbt commands and SQL tasks", icon: Workflow, hue: "blue" },
];

const TABS = [
  { value: "jobs", label: "Jobs & pipelines", href: "/jobs" },
  { value: "runs", label: "Runs", href: "/jobs/runs" },
] as const;

/** Primary Create button: Job, ETL pipeline and Ingestion pipeline, each with a one-line description. */
export function CreateMenu() {
  const canChange = useCanChange();
  const create = useCreateJob();
  const items: MenuEntry[] = [...CREATE_OPTIONS].reverse().map(({ kind, href, title, text, icon: Icon, hue }) => ({
    label: title, description: text, icon: <IconTile icon={<Icon />} hue={hue} size="sm" />,
    ...(kind ? { onSelect: () => { void create(kind); } } : { href }),
  }));
  return (
    <Menu align="end" width={360} items={items} disabled={!canChange}
      trigger={<Button variant="primary" aria-haspopup="menu" className="pl-3 pr-2" iconRight={<ChevronDown />} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON}>Create</Button>} />
  );
}

/** Page title with the two top-level tabs shared by the list and runs pages. */
export function JobsHeader({ active }: { active: "jobs" | "runs" }) {
  return (
    <PageHeader icon={<Workflow />} iconHue="rose" title="Jobs & Pipelines"
      description="Orchestrate dbt, SQL, Python and notebook tasks on a schedule, and follow every run."
      actions={<><span className="mr-2 inline-flex items-center gap-4 max-lg:hidden"><LearnMore doc="jobs" anchor="tasks" /><FeedbackLink area="Jobs & Pipelines" /></span><CreateMenu /></>}
      tabs={<Tabs tabs={[...TABS]} value={active} />} />
  );
}
