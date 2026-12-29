// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { ExternalLink } from "lucide-react";
import { Badge, EmptyState, Table, type Column } from "@/components/shell";
import { ConfidenceBar, StatusChip, isMoney, leafLabel, moneyText } from "@/components/docintel/ui";
import type { DocIntelFile, DocIntelFileField, DocIntelTaskResult } from "./types";

const valueText = (v: unknown): string => (v === null || v === undefined || v === "" ? "-" : isMoney(v) ? moneyText(v) : typeof v === "string" ? v : JSON.stringify(v));

const FIELD_COLUMNS: Column<DocIntelFileField>[] = [
  { key: "name", header: "Field", width: "26%", cell: (f) => <span className="mono text-[12px]">{f.name}</span> },
  { key: "value", header: "Value", cell: (f) => <span title={valueText(f.value)}>{valueText(f.value)}</span> },
  { key: "confidence", header: "Confidence", width: "130px", cell: (f) => <ConfidenceBar value={f.status === "missing" ? null : f.confidence} compact /> },
  { key: "status", header: "Status", width: "120px", cell: (f) => <StatusChip status={f.status} /> },
];

/** The per-file results of a docintel task: one row per file with its labels, confidence and decision, and the fields of the chosen file under it. */
export function DocIntelOutput({ result }: { result: DocIntelTaskResult }) {
  const project = encodeURIComponent(result.project_id);
  const [picked, setPicked] = useState<string | null>(null);
  const chosen = result.files.find((f) => f.ref === picked) ?? result.files.find((f) => f.fields.length > 0) ?? null;

  const columns: Column<DocIntelFile>[] = [
    {
      key: "file", header: "File", width: "26%",
      cell: (f) => f.document_id
        ? <Link href={`/docintel/${project}/documents/${encodeURIComponent(f.document_id)}`} className="text-[var(--link)] hover:underline" title={f.ref}>{f.name}</Link>
        : <span title={f.ref}>{f.name}</span>,
    },
    { key: "status", header: "Status", width: "120px", cell: (f) => <span title={f.error ?? undefined}><StatusChip status={f.status} /></span> },
    {
      key: "labels", header: "Labels", width: "20%",
      cell: (f) => f.labels.length > 0
        ? <span className="flex min-w-0 items-center gap-1.5" title={f.labels.map((l) => `${l.label} ${Math.round(l.confidence * 100)}%`).join(", ")}>
          <span className="truncate">{f.labels.map((l) => leafLabel(l.label)).join(", ")}</span>
          <ConfidenceBar value={f.labels[0].confidence} compact />
        </span>
        : <span className="text-[var(--muted)]">{f.unknown ? "Unknown" : "-"}</span>,
    },
    {
      key: "fields", header: "Fields", width: "120px",
      cell: (f) => f.fields.length === 0 ? <span className="text-[var(--faint)]">-</span> : (
        <button type="button" aria-pressed={chosen?.ref === f.ref} onClick={() => setPicked(f.ref)}
          className="rounded text-[var(--link)] hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]">
          {f.fields.filter((x) => x.status === "found").length} of {f.fields.length} found
        </button>
      ),
    },
    { key: "confidence", header: "Confidence", width: "110px", cell: (f) => <ConfidenceBar value={f.confidence} compact label="Overall confidence" /> },
    {
      key: "decision", header: "Decision", width: "180px",
      cell: (f) => <span className="flex items-center gap-1.5"><StatusChip status={f.outcome} />{f.needs_review && f.outcome !== "review" && <Badge tone="warn">In review</Badge>}</span>,
    },
  ];

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h4 className="font-semibold">Document results</h4>
        <span className="text-[12px] text-[var(--muted)]">{result.truncated ? `Showing ${result.files.length} of ${result.total} files` : `${result.total} file${result.total === 1 ? "" : "s"}`}</span>
        <span className="ml-auto flex items-center gap-3">
          <Link href={`/docintel/${project}/batches/${encodeURIComponent(result.batch_id)}`} className="inline-flex items-center gap-1 text-[var(--link)] hover:underline">Open batch <ExternalLink size={12} /></Link>
          <Link href={`/docintel/${project}`} className="inline-flex items-center gap-1 text-[var(--link)] hover:underline">Open project <ExternalLink size={12} /></Link>
        </span>
      </div>
      {result.files.length === 0
        ? <EmptyState compact art="list" title="No files processed" description="No supported file in the folder matched, or every file was skipped as already processed." />
        : (
          <div className="overflow-hidden rounded-xl border border-[var(--divider)] bg-[var(--panel)]">
            <Table<DocIntelFile> columns={columns} rows={result.files} rowKey={(f) => f.ref} selectedKey={chosen?.ref} maxHeight={320} minWidth={860} />
          </div>
        )}
      {chosen && (
        <div>
          <h5 className="mb-2 font-semibold">Fields of {chosen.name}</h5>
          <div className="overflow-hidden rounded-xl border border-[var(--divider)] bg-[var(--panel)]">
            <Table<DocIntelFileField> columns={FIELD_COLUMNS} rows={chosen.fields} rowKey={(f) => f.name} maxHeight={320} />
          </div>
        </div>
      )}
      {result.files.some((f) => f.error) && (
        <ul className="space-y-1 text-[12px] text-[var(--err)]">
          {result.files.filter((f) => f.error).map((f) => <li key={f.ref}><span className="font-medium">{f.name}</span>: {f.error}</li>)}
        </ul>
      )}
    </div>
  );
}
