// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { ChevronLeft, ChevronRight, FlaskConical } from "lucide-react";
import { Button, EmptyState, IconButton, SearchInput, Table, type Column } from "@/components/shell";
import { useDebounced, usePaged } from "../api";
import { useProjectCtx } from "../ProjectShell";
import type { DocumentRow } from "../types";
import { ConfidenceBar, LoadError, StatusChip, fmtNum, leafLabel } from "../ui";

/** Selected documents: id to file name (the name is kept for the results). */
export type Picked = Record<string, string>;

const PAGE = 10;

/**
 * The project's documents with their latest results. Tick documents to simulate on, or press Dry run on one for the full account of its decision.
 * A document that was never processed has no results to decide on, so it cannot be picked.
 */
export function DocumentPicker({ picked, onChange, onDryRun, dryRunning, canRun }: {
  picked: Picked;
  onChange: (next: Picked) => void;
  onDryRun: (doc: DocumentRow) => void;
  dryRunning: string | null;
  canRun: boolean;
}) {
  const { project } = useProjectCtx();
  const [q, setQ] = useState("");
  const dq = useDebounced(q);
  const list = usePaged<DocumentRow>(`/api/docintel/projects/${encodeURIComponent(project.id)}/documents`, { q: dq }, PAGE);
  const rows = list.data?.items ?? [];
  const total = list.data?.total ?? 0;
  const pickable = rows.filter((d) => d.latest);
  const allPicked = pickable.length > 0 && pickable.every((d) => picked[d.id] !== undefined);

  const toggle = (d: DocumentRow) => {
    const next = { ...picked };
    if (next[d.id] !== undefined) delete next[d.id];
    else next[d.id] = d.filename;
    onChange(next);
  };
  const togglePage = () => {
    const next = { ...picked };
    for (const d of pickable) { if (allPicked) delete next[d.id]; else next[d.id] = d.filename; }
    onChange(next);
  };

  const columns: Column<DocumentRow>[] = [
    {
      key: "pick", width: "44px",
      header: <input type="checkbox" aria-label="Select every processed document on this page" checked={allPicked} disabled={pickable.length === 0} onChange={togglePage} className="size-4 cursor-pointer accent-[var(--accent)]" />,
      cell: (d) => (
        <input type="checkbox" aria-label={`Simulate on ${d.filename}`} checked={picked[d.id] !== undefined} disabled={!d.latest} onChange={() => toggle(d)}
          title={d.latest ? undefined : "This document has no results yet. Process it first."} className="size-4 cursor-pointer accent-[var(--accent)] disabled:cursor-not-allowed" />
      ),
    },
    { key: "name", header: "Document", cell: (d) => <><div className="truncate font-medium" title={d.filename}>{d.filename}</div><div className="text-[12px] text-[var(--muted)]">{d.pages != null ? `${fmtNum(d.pages)} ${d.pages === 1 ? "page" : "pages"}` : "Pages unknown"}</div></> },
    { key: "label", header: "Label", width: "22%", cell: (d) => (d.latest?.label ? <span className="block truncate" title={d.latest.label}>{leafLabel(d.latest.label)}</span> : <span className="text-[var(--faint)]">{d.latest ? "None" : "Not processed"}</span>) },
    { key: "confidence", header: "Confidence", width: "130px", cell: (d) => <ConfidenceBar compact value={d.latest?.confidence} /> },
    { key: "outcome", header: "Latest outcome", width: "140px", cell: (d) => <StatusChip status={d.latest?.outcome} /> },
    {
      key: "dry", header: <span className="sr-only">Dry run</span>, width: "104px", align: "right",
      cell: (d) => <Button size="sm" icon={<FlaskConical />} disabled={!d.latest || !canRun} loading={dryRunning === d.id} title={d.latest ? "Decide this document with the policy, without side effects" : "No results to decide on yet"} onClick={() => onDryRun(d)}>Dry run</Button>,
    },
  ];

  const count = Object.keys(picked).length;
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <SearchInput value={q} onValueChange={setQ} placeholder="Search documents" aria-label="Search documents" />
        <span className="text-[12px] text-[var(--muted)]" aria-live="polite">{count === 0 ? "No document selected" : `${count} selected`}</span>
        {count > 0 && <Button size="sm" variant="ghost" onClick={() => onChange({})}>Clear selection</Button>}
        <div className="flex-1" />
        <span className="text-[12px] text-[var(--muted)]">{total === 0 ? "" : `${list.offset + 1}-${Math.min(list.offset + PAGE, total)} of ${fmtNum(total)}`}</span>
        <IconButton size="sm" label="Previous page" icon={<ChevronLeft />} disabled={list.offset === 0} onClick={() => list.setOffset(Math.max(0, list.offset - PAGE))} />
        <IconButton size="sm" label="Next page" icon={<ChevronRight />} disabled={list.offset + PAGE >= total} onClick={() => list.setOffset(list.offset + PAGE)} />
      </div>
      {list.error ? <LoadError compact title="The documents could not be loaded" message={list.error} onRetry={list.reload} /> : (
        <div className="rounded-lg border border-[var(--line)]">
          <Table columns={columns} rows={rows} rowKey={(d) => d.id} loading={!list.data} minWidth={720}
            empty={<EmptyState compact art="search" title={dq ? `No document matches "${dq}"` : "No documents in this project yet"} description={dq ? undefined : "Upload documents on the Documents tab, or simulate with facts you write below."} />} />
        </div>
      )}
    </div>
  );
}
