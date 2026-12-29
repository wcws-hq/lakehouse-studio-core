// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useState } from "react";
import { useParams, usePathname, useRouter, useSearchParams } from "next/navigation";
import { FlaskConical, MoreVertical, Pencil, Play, Trash2 } from "lucide-react";
import { Badge, Button, IconButton, Menu, Page, PageHeader, Skeleton, Tabs, toast, type TabItem } from "@/components/shell";
import { LearnMore } from "@/components/help/LearnMore";
import { ConfirmDialog } from "@/components/ml/ui";
import { send, useDocAccess, useFetch } from "../api";
import { projectCrumbs, projectHref, useProjectCtx } from "../ProjectShell";
import { LoadError, whenShort } from "../ui";
import type { EvalExample, EvalSetRecord } from "../types";
import { EditEvalSetDialog } from "./EditEvalSetDialog";
import { ExamplesTab } from "./ExamplesTab";
import { RunEvalDialog } from "./RunEvalDialog";
import { RunsTab } from "./RunsTab";
import { ThresholdsTab } from "./ThresholdsTab";

const TABS = ["examples", "runs", "thresholds"] as const;
type Tab = (typeof TABS)[number];

/** An evaluation set: its examples, its gate and its runs. The tab is kept in the address (`?tab=runs`) so a link opens the right one. */
export function EvalSetPage() {
  const { project } = useProjectCtx();
  const params = useParams<{ set: string }>();
  const setId = decodeURIComponent(params.set);
  const router = useRouter();
  const path = usePathname();
  const search = useSearchParams();
  const access = useDocAccess();
  const data = useFetch<{ set: EvalSetRecord; examples: EvalExample[] }>(`/api/docintel/eval/sets/${encodeURIComponent(setId)}`);
  const [dialog, setDialog] = useState<null | "run" | "edit" | "delete">(null);
  const [runsKey, setRunsKey] = useState(0);
  const reload = data.reload;
  const onRunsChanged = useCallback(() => { setRunsKey((k) => k + 1); }, []);

  const requested = search.get("tab");
  const tab: Tab = TABS.find((t) => t === requested) ?? "examples";
  const setTab = (next: Tab) => {
    const sp = new URLSearchParams(search.toString());
    if (next === "examples") sp.delete("tab"); else sp.set("tab", next);
    const text = sp.toString();
    router.replace(text ? `${path}?${text}` : path);
  };

  if (data.error) {
    return <Page><LoadError title="This evaluation set could not be opened" message={data.error} onRetry={reload} /></Page>;
  }
  if (!data.data || data.data.set.id !== setId) {
    return (
      <Page>
        <Skeleton className="mb-3 h-3 w-56" />
        <div className="mb-5 flex items-center gap-3"><Skeleton className="size-10 rounded-[10px]" /><Skeleton className="h-6 w-64" /></div>
        <Skeleton className="mb-4 h-5 w-80" /><Skeleton className="h-[300px] rounded-xl" />
      </Page>
    );
  }

  const { set, examples } = data.data;
  const tabs: TabItem[] = [
    { value: "examples", label: "Examples", count: examples.length },
    { value: "runs", label: "Runs" },
    { value: "thresholds", label: "Thresholds" },
  ];

  return (
    <Page>
      <PageHeader icon={<FlaskConical />} iconHue="cyan"
        breadcrumb={projectCrumbs(project, { label: "Evaluation", segment: "evaluation" }, set.name)}
        title={<span className="inline-flex items-center gap-2">{set.name}{set.auto && <Badge tone="info" dot>Fed by review</Badge>}</span>}
        description={set.description || `${examples.length} example${examples.length === 1 ? "" : "s"}, updated ${whenShort(set.updated_at)} by ${set.created_by || "unknown"}`}
        actions={<>
          <LearnMore doc="docintel" anchor="evaluation" />
          <Button variant="primary" icon={<Play />} disabled={!access?.run} title={access && !access.run ? "Your role cannot run evaluations" : undefined} onClick={() => setDialog("run")}>Run evaluation</Button>
          <Menu align="end" trigger={<IconButton label="More actions" icon={<MoreVertical />} />} items={[
            { label: "Edit details", icon: <Pencil />, disabled: !access?.manage, onSelect: () => setDialog("edit") },
            { type: "separator" },
            { label: "Delete set", icon: <Trash2 />, danger: true, disabled: !access?.manage, onSelect: () => setDialog("delete") },
          ]} />
        </>}
        tabs={<Tabs tabs={tabs} value={tab} onChange={(v) => setTab(v as Tab)} />} />
      {tab === "examples" && <ExamplesTab set={set} examples={examples} canManage={!!access?.manage} onChanged={reload} />}
      {tab === "runs" && <RunsTab set={set} refreshKey={runsKey} onStartRun={() => setDialog("run")} />}
      {tab === "thresholds" && <ThresholdsTab set={set} canManage={!!access?.manage} onSaved={reload} />}
      {dialog === "run" && <RunEvalDialog set={set} onClose={() => setDialog(null)} onChanged={onRunsChanged} />}
      {dialog === "edit" && <EditEvalSetDialog set={set} onClose={() => setDialog(null)} onSaved={() => { setDialog(null); reload(); }} />}
      {dialog === "delete" && (
        <ConfirmDialog title="Delete evaluation set" confirmLabel="Delete"
          message={<>Delete <strong>{set.name}</strong> with its {examples.length} examples and all of its runs? This cannot be undone.</>}
          onCancel={() => setDialog(null)}
          onConfirm={async () => {
            await send("DELETE", `/api/docintel/eval/sets/${encodeURIComponent(set.id)}`);
            toast.success(`Deleted ${set.name}`);
            router.push(projectHref(project.id, "evaluation"));
          }} />
      )}
    </Page>
  );
}
