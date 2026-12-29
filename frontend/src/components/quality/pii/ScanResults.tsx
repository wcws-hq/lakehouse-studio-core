// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { Tag } from "lucide-react";
import { Badge, Button, Table, Tooltip, type Column } from "@/components/shell";
import { CellCheck, send } from "../shared";
import { bandTone, entityLabel, type Finding, type Options, type ScanDetail } from "./types";

function Bar({ value, label }: { value: number | null; label: string }) {
  if (value === null) return <span className="text-[var(--muted)]" title="Hidden: a data policy applies to you on this table">hidden</span>;
  const w = Math.max(0, Math.min(100, value * 100));
  return (
    <div className="flex items-center gap-2" title={label}>
      <div className="h-1.5 w-[84px] shrink-0 overflow-hidden rounded-full bg-[var(--surface-4)]"><div className="h-full rounded-full bg-[image:var(--grad-primary)]" style={{ width: `${w}%` }} /></div>
      <span className="tabular-nums text-[12px] text-[var(--muted)]">{w.toFixed(0)}%</span>
    </div>
  );
}

type Row = { name: string; type: string; findings: Finding[]; applied: boolean; classified: boolean };

/** One row per scanned column: what was detected, how confidently, how many values hit, and a checkbox to apply the suggested tags. */
export default function ScanResults({ scan, opts, tags, canApply, onApplied }:
  { scan: ScanDetail; opts: Options | null; tags: Record<string, Record<string, string>>; canApply: boolean; onApplied: () => void }) {
  const rows = useMemo<Row[]>(() => scan.columns.map((c) => {
    const findings = scan.findings.filter((f) => f.column === c.name).sort((a, b) => Number(b.classified) - Number(a.classified) || (b.hit_count ?? 0) - (a.hit_count ?? 0));
    const suggested = scan.suggestions.tags.filter((t) => t.column === c.name);
    return { name: c.name, type: c.type, findings, classified: suggested.length > 0, applied: suggested.length > 0 && suggested.every((t) => t.applied) };
  }).sort((a, b) => Number(b.classified) - Number(a.classified)), [scan]);
  const pending = rows.filter((r) => r.classified && !r.applied).map((r) => r.name);
  const [picked, setPicked] = useState<Set<string>>(() => new Set(pending));
  const [saving, setSaving] = useState(false);
  const chosen = pending.filter((n) => picked.has(n));
  const flip = (name: string) => setPicked((cur) => { const next = new Set(cur); if (next.has(name)) next.delete(name); else next.add(name); return next; });

  async function apply() {
    setSaving(true);
    try { await send("POST", "/api/pii/apply", { scan_id: scan.id, columns: chosen }); onApplied(); } catch { /* api() already showed the error */ } finally { setSaving(false); }
  }

  const columns: Column<Row>[] = [
    { key: "pick", header: "", width: "40px", cell: (r) => (r.classified && !r.applied && canApply
      ? <CellCheck label={`Apply tags to ${r.name}`} checked={picked.has(r.name)} onChange={() => flip(r.name)} /> : null) },
    { key: "col", header: "Column", width: "20%", cell: (r) => <><span className="mono">{r.name}</span><div className="text-[12px] text-[var(--muted)]">{r.type.toLowerCase()}</div></> },
    { key: "found", header: "Detected", width: "34%", className: "whitespace-normal", cell: (r) => (r.findings.length === 0
      ? <span className="text-[var(--muted)]">Nothing found</span>
      : <span className="flex flex-wrap gap-1">{r.findings.map((f) => (
        <Tooltip key={f.entity} label={f.classified ? `Classified, ${f.band} confidence` : "Too few values to classify this column"}>
          <span><Badge tone={f.classified ? bandTone(f.band) : "neutral"}>{entityLabel(opts, f.entity)}{f.classified ? ` · ${f.band}` : ""}</Badge></span>
        </Tooltip>))}</span>) },
    { key: "conf", header: "Confidence", width: "16%", cell: (r) => { const top = r.findings.find((f) => f.classified) ?? r.findings[0]; return top ? <Bar value={top.avg_score} label="Average confidence of the detections" /> : null; } },
    { key: "hits", header: "Values with a hit", width: "16%", cell: (r) => { const top = r.findings.find((f) => f.classified) ?? r.findings[0];
      return top ? <Bar value={top.hit_count === null || !top.sample_size ? null : top.hit_count / top.sample_size} label={top.hit_count === null ? "" : `${top.hit_count} of ${top.sample_size} sampled values`} /> : null; } },
    { key: "tags", header: "Tags", cell: (r) => {
      const t = tags[r.name];
      return t ? <span className="flex flex-wrap gap-1">{Object.entries(t).map(([k, v]) => <Badge key={k} tone="ok">{k}: {v}</Badge>)}</span> : <span className="text-[var(--muted)]">-</span>;
    } },
  ];

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2 text-[13px]">
        <Badge tone={scan.classified ? "warn" : "ok"}>{scan.classified} classified</Badge>
        <span className="text-[var(--muted)]">{scan.stats_hidden ? "Counts are hidden because a data policy applies to you on this table. " : `${scan.rows_sampled ?? 0} ${scan.rows_sampled === 1 ? "row" : "rows"} sampled, `}
          {scan.columns_scanned} text {scan.columns_scanned === 1 ? "column" : "columns"} scanned{scan.columns_skipped.length > 0 ? `, ${scan.columns_skipped.length} skipped (${[...new Set(scan.columns_skipped.map((s) => s.reason))].join(", ")})` : ""}.</span>
        {scan.governed && <Badge tone="info">Scanned with masks or filters applied</Badge>}
        {canApply && (
          <Button className="ml-auto" variant="primary" icon={<Tag />} disabled={chosen.length === 0} loading={saving} onClick={() => void apply()}>
            Apply suggested tags{chosen.length > 0 ? ` (${chosen.length})` : ""}
          </Button>
        )}
      </div>
      <Table columns={columns} rows={rows} rowKey={(r) => r.name} empty="This table has no text columns to scan." />
    </div>
  );
}
