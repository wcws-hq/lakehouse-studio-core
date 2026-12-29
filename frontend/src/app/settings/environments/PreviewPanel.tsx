// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { FileDiff, GitCompareArrows, Lock, ShieldAlert, Snowflake, TriangleAlert } from "lucide-react";
import { Badge, Button, Dialog, EmptyState, Table, type Column } from "@/components/shell";
import type { KindInfo, PreviewItem, PreviewResponse } from "@/components/env/types";
import { DiffView } from "./DiffView";
import { Panel } from "./Panel";
import { ItemBadge } from "./promotionUi";

export const itemKey = (i: { kind: string; name: string }) => `${i.kind}\u0000${i.name}`;

function RuleWarnings({ rules, target }: { rules: PreviewResponse["target_rules"]; target: string }) {
  const flags = [rules.protected && "protected", rules.read_only && "read-only", rules.deploy_freeze && "under deploy freeze"].filter(Boolean);
  if (flags.length === 0 && !rules.blocked_reason) return null;
  return (
    <div className="mb-4 space-y-2">
      {flags.length > 0 && (
        <div role="note" className="flex flex-wrap items-center gap-2 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2">
          <TriangleAlert size={16} className="shrink-0 text-[var(--warn)]" aria-hidden />
          <span><strong>{target}</strong> is {flags.join(", ")}.</span>
          {rules.protected && <Badge tone="err" icon={<ShieldAlert />}>Protected</Badge>}
          {rules.read_only && <Badge tone="warn" icon={<Lock />}>Read-only</Badge>}
          {rules.deploy_freeze && <Badge tone="info" icon={<Snowflake />}>Deploy freeze</Badge>}
        </div>
      )}
      {rules.blocked_reason && <div role="alert" className="rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)]">Cannot apply: {rules.blocked_reason}</div>}
    </div>
  );
}

/** Items a promotion would touch, with counts, rule warnings, per-item selection and a diff of each changed item. */
export function PreviewPanel({ preview, kinds, selected, onSelected, targetName }: {
  preview: PreviewResponse; kinds: KindInfo[]; selected: string[]; onSelected: (keys: string[]) => void; targetName: string;
}) {
  const [viewing, setViewing] = useState<PreviewItem | null>(null);
  const selectable = preview.items.filter((i) => i.status !== "unchanged").map(itemKey);
  const kindLabel = (id: string) => kinds.find((k) => k.id === id)?.label ?? id;
  const columns: Column<PreviewItem>[] = [
    {
      key: "check", width: "40px",
      header: (
        <input type="checkbox" aria-label="Select all changes" disabled={selectable.length === 0}
          checked={selectable.length > 0 && selected.length === selectable.length} onChange={(e) => onSelected(e.target.checked ? selectable : [])} />
      ),
      cell: (i) => (
        <input type="checkbox" aria-label={`Promote ${i.name}`} checked={selected.includes(itemKey(i))} disabled={i.status === "unchanged"}
          onChange={(e) => onSelected(e.target.checked ? [...selected, itemKey(i)] : selected.filter((x) => x !== itemKey(i)))} />
      ),
    },
    { key: "kind", header: "Kind", width: "20%", cell: (i) => kindLabel(i.kind) },
    { key: "name", header: "Name", cell: (i) => <span title={i.name}>{i.name}</span> },
    { key: "status", header: "Status", width: "110px", cell: (i) => <ItemBadge status={i.status} /> },
    {
      key: "diff", header: <span className="sr-only">Changes</span>, width: "110px", align: "right",
      cell: (i) => <Button size="sm" variant="ghost" icon={<FileDiff />} aria-label={`Show changes for ${i.name}`} onClick={() => setViewing(i)}>Diff</Button>,
    },
  ];
  return (
    <Panel title="Preview" icon={<GitCompareArrows />} hue="emerald" bodyClassName="px-0! pb-0!"
      description={`What promoting into ${targetName} would change. Unchanged items are skipped.`}>
      <div className="px-5">
        <RuleWarnings rules={preview.target_rules} target={targetName} />
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <Badge tone="ok">{preview.counts.new} new</Badge>
          <Badge tone="warn">{preview.counts.changed} changed</Badge>
          <Badge>{preview.counts.unchanged} unchanged</Badge>
          <span className="ml-1 text-[var(--muted)]">{selected.length} of {selectable.length} selected</span>
        </div>
        {preview.excluded.length > 0 && (
          <div role="note" className="mb-3 max-h-48 overflow-auto rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2">
            <p className="font-medium">Not promoted ({preview.excluded.length})</p>
            <ul className="mt-1 space-y-1">
              {preview.excluded.map((e) => (
                <li key={itemKey(e)}><strong>{kindLabel(e.kind)}: {e.name}.</strong> <span className="text-[var(--muted)]">{e.reason}</span></li>
              ))}
            </ul>
          </div>
        )}
      </div>
      <Table columns={columns} rows={preview.items} rowKey={itemKey}
        empty={<EmptyState compact art="search" title="Nothing to compare" description="The chosen kinds have nothing in the source environment." />} />
      {viewing && (
        <Dialog title={viewing.name} description={`${kindLabel(viewing.kind)} · what promotion changes in ${targetName}`} width={760} onClose={() => setViewing(null)} footer={<Button onClick={() => setViewing(null)}>Close</Button>}>
          <div className="mb-3"><ItemBadge status={viewing.status} /></div>
          <DiffView before={viewing.before} after={viewing.after} />
        </Dialog>
      )}
    </Panel>
  );
}
