// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { Tabs, type TabItem } from "@/components/shell";
import { Notice, StatusChip } from "../ui";
import { useViewer } from "./context";
import { DecisionTab } from "./DecisionTab";
import { FieldsTab } from "./FieldsTab";
import { HistoryTab } from "./HistoryTab";
import { JsonTab } from "./JsonTab";
import { LabelsTab } from "./LabelsTab";
import { MarkdownTab } from "./MarkdownTab";
import { RunSelector } from "./RunSelector";
import { StructureTab } from "./StructureTab";
import { TablesTab } from "./TablesTab";

export type TabId = "fields" | "labels" | "decision" | "structure" | "tables" | "markdown" | "json" | "history";
const LABEL: Record<TabId, string> = { fields: "Fields", labels: "Labels", decision: "Decision", structure: "Structure", tables: "Tables", markdown: "Markdown", json: "JSON", history: "History" };
/** The tabs of the document page, and the four of the viewer embedded in the review screen. */
export const PAGE_TABS: TabId[] = ["fields", "labels", "decision", "structure", "tables", "markdown", "json", "history"];
export const INLINE_TABS: TabId[] = ["fields", "labels", "decision", "structure"];

/** The tab strip scrolls sideways when the pane is narrow: a fade marks the side that has more tabs, and the chosen tab is brought into view. */
function TabStrip({ items, tab, onTab }: { items: TabItem<TabId>[]; tab: TabId; onTab: (t: TabId) => void }) {
  const strip = useRef<HTMLDivElement>(null);
  const [more, setMore] = useState({ left: false, right: false });
  useEffect(() => {
    const el = strip.current;
    if (!el) return;
    const measure = () => setMore({ left: el.scrollLeft > 1, right: el.scrollLeft + el.clientWidth < el.scrollWidth - 1 });
    measure();
    el.addEventListener("scroll", measure, { passive: true });
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => { el.removeEventListener("scroll", measure); ro.disconnect(); };
  }, []);
  useEffect(() => { strip.current?.querySelector('[role=tab][aria-selected=true]')?.scrollIntoView({ inline: "nearest", block: "nearest" }); }, [tab]);
  const fade = more.left && more.right ? "linear-gradient(to right, transparent, currentColor 24px, currentColor calc(100% - 24px), transparent)"
    : more.left ? "linear-gradient(to right, transparent, currentColor 24px)" : more.right ? "linear-gradient(to left, transparent, currentColor 24px)" : undefined;
  return (
    <div ref={strip} style={fade ? { maskImage: fade, WebkitMaskImage: fade } : undefined}
      className="overflow-x-auto px-3 pt-1.5 [scrollbar-width:none] [&_[role=tab]]:whitespace-nowrap [&_[role=tablist]]:shrink-0 [&_[role=tablist]]:gap-4">
      <Tabs tabs={items} value={tab} onChange={onTab} />
    </div>
  );
}

/** The right side of the viewer: a banner for the state of the run, the tabs, and the tab being shown. */
export function ViewerPane({ tabs, tab, onTab }: { tabs: TabId[]; tab: TabId; onTab: (t: TabId) => void }) {
  const { mode, run, runs, openRun, fields, parsed } = useViewer();
  const tableCount = useMemo(() => parsed.blocks.filter((b) => b.type === "table" && b.table).length, [parsed]);
  const items: TabItem<TabId>[] = tabs.map((t) => ({ value: t, label: LABEL[t], count: t === "fields" ? Object.keys(fields).length || undefined : t === "tables" ? tableCount || undefined : undefined }));
  return (
    <section aria-label="Document details" className="flex h-full min-h-0 flex-col overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]">
      {mode === "inline" && runs.length > 0 && (
        <div className="flex items-center gap-2 border-b border-[var(--divider)] px-3 py-2">
          <span className="shrink-0 text-[12px] text-[var(--muted)]">Results of</span>
          <RunSelector runs={runs} value={run?.id ?? null} onChange={openRun} />
        </div>
      )}
      {run && (run.status === "queued" || run.status === "running") && (
        <Notice tone="info" className="m-3 mb-0">
          <span className="inline-flex flex-wrap items-center gap-2" role="status"><StatusChip status={run.status} />This run is still going{run.progress.step ? `, now at ${String(run.progress.step)}` : ""}. Its results appear here when it finishes.</span>
        </Notice>
      )}
      {run && run.status === "failed" && (
        <Notice tone="err" className="m-3 mb-0"><span className="font-medium">This run failed.</span> {run.error ? `${run.error.code ? `${run.error.code}: ` : ""}${run.error.message ?? ""}` : ""}</Notice>
      )}
      <TabStrip items={items} tab={tab} onTab={onTab} />
      <div role="tabpanel" aria-label={LABEL[tab]} className="min-h-0 flex-1 overflow-auto">
        {tab === "fields" && <FieldsTab />}
        {tab === "labels" && <LabelsTab />}
        {tab === "decision" && <DecisionTab />}
        {tab === "structure" && <StructureTab />}
        {tab === "tables" && <TablesTab />}
        {tab === "markdown" && <MarkdownTab />}
        {tab === "json" && <JsonTab />}
        {tab === "history" && <HistoryTab />}
      </div>
    </section>
  );
}
