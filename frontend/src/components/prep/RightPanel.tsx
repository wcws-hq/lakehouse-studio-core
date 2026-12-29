// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { CircleAlert, CircleCheck, X } from "lucide-react";
import { EmptyState } from "@/components/shell/EmptyState";
import { IconButton } from "@/components/shell/IconButton";
import { Select } from "@/components/shell/Select";
import { Spinner } from "@/components/shell/Spinner";
import { formatDate, timeAgo } from "@/components/workspace/ui";
import { ENGINES, type FlowRun, type FlowSummary } from "./types";

export type RightTab = "configure" | "details" | "runs";
const TITLES: Record<RightTab, string> = { configure: "Configure", details: "Flow details", runs: "Run results" };

export function RightShell({ tab, onClose, children }: { tab: RightTab; onClose: () => void; children: React.ReactNode }) {
  return (
    <aside className="flex w-[clamp(300px,26vw,340px)] shrink-0 flex-col border-l border-[var(--divider)]" aria-label={TITLES[tab]}>
      {tab !== "configure" && (
        <div className="flex h-10 items-center justify-between pl-4 pr-2">
          <h2 className="text-[13px] font-semibold">{TITLES[tab]}</h2>
          <IconButton size="sm" label="Close panel" icon={<X />} onClick={onClose} />
        </div>
      )}
      {children}
    </aside>
  );
}

export function EmptyConfigure({ onClose }: { onClose: () => void }) {
  return (
    <>
      <div className="flex h-10 items-center justify-between pl-4 pr-2">
        <h2 className="text-[13px] font-semibold">Configure</h2>
        <IconButton size="sm" label="Close panel" icon={<X />} onClick={onClose} />
      </div>
      <EmptyState compact art="folder" title="No step selected" description="Select a step on the canvas to change its settings, or add one from the Operators panel." />
    </>
  );
}

export function FlowDetails({ flow, engine, onEngine, steps, onShortcuts }: { flow: FlowSummary; engine: string; onEngine: (e: string) => void; steps: number; onShortcuts: () => void }) {
  const row = (k: string, v: React.ReactNode) => <><dt className="text-[var(--muted)]">{k}</dt><dd className="min-w-0 break-words">{v}</dd></>;
  return (
    <div className="min-h-0 flex-1 overflow-auto px-4 py-2">
      <div className="mb-4">
        <div className="mb-1 font-semibold">Engine</div>
        <Select<string> className="w-full" value={engine} onChange={onEngine} options={ENGINES.map((e) => ({ value: e, label: e }))} aria-label="Engine" />
        <p className="mt-1 text-[12px] text-[var(--muted)]">Previews, saved tables and exported SQL run on this engine.</p>
      </div>
      <dl className="grid grid-cols-[96px_1fr] gap-x-3 gap-y-2">
        {row("Owner", flow.owner)}
        {row("Created", formatDate(flow.created_at))}
        {row("Modified", formatDate(flow.updated_at))}
        {row("Steps", steps)}
        {row("dbt model", flow.dbt_export ? <><span className="mono text-[12px]">{flow.dbt_export.model}</span><div className="mt-0.5"><Link href="/dbt" className="text-[var(--link)] hover:underline">Open in dbt Project</Link></div></> : <span className="text-[var(--muted)]">Not exported</span>)}
      </dl>
      <button type="button" onClick={onShortcuts} className="mt-5 text-[var(--link)] hover:underline">Keyboard shortcuts</button>
    </div>
  );
}

export function RunResults({ run, running }: { run: FlowRun | null; running: boolean }) {
  if (running) return <div className="flex items-center gap-2 px-4 py-4 text-[var(--muted)]"><Spinner />Running every output</div>;
  if (!run) return <EmptyState compact art="list" title="Not run yet" description="Choose Run all to save every Output step as a table or a view." />;
  return (
    <div className="min-h-0 flex-1 overflow-auto px-4 py-2">
      <div className="mb-3 flex items-center gap-2">
        {run.status === "success" ? <CircleCheck size={16} className="text-[var(--ok)]" /> : <CircleAlert size={16} className="text-[var(--err)]" />}
        <span className="font-semibold">{run.status === "success" ? "Succeeded" : "Failed"}</span>
        <span className="text-[var(--muted)]">{timeAgo(run.started_at)} on {run.engine}</span>
      </div>
      <ul className="space-y-2">
        {run.outputs.map((o) => (
          <li key={o.node_id} className="rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-3">
            <div className="flex items-center gap-2">
              {o.status === "success" ? <CircleCheck size={14} className="shrink-0 text-[var(--ok)]" /> : <CircleAlert size={14} className="shrink-0 text-[var(--err)]" />}
              <span className="min-w-0 flex-1 truncate font-semibold">{o.label}</span>
              <span className="text-[12px] text-[var(--muted)]">{(o.duration_ms / 1000).toFixed(2)}s</span>
            </div>
            {o.status === "success" ? (
              <div className="mt-1 text-[12px] text-[var(--muted)]">
                <span className="mono">{o.schema}.{o.table}</span> as {o.kind}, {(o.row_count ?? 0).toLocaleString()} rows
                {o.catalog && <> · <Link href={`/catalog?obj=${o.catalog}/${o.schema}/${o.table}`} className="text-[var(--link)] hover:underline">Open in Catalog</Link></>}
              </div>
            ) : <div className="mt-1 text-[12px] text-[var(--err)]">{o.error}</div>}
          </li>
        ))}
      </ul>
    </div>
  );
}
