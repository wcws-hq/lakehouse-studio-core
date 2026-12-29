// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Fragment, useMemo, useState, type ReactNode } from "react";
import Link from "next/link";
import { X } from "lucide-react";
import { EmptyState, IconButton, SearchInput } from "@/components/shell";
import { CheckToggle, fmtDuration, fmtNum, fmtTime, linkCls } from "@/components/ml/ui";
import { RunDot, RunStatus } from "../parts";
import { enc, type RunRow } from "../types";
import type { RunExtras } from "../run/types";

type Row = { key: string; cells: ReactNode[]; texts: (string | undefined)[] };
type Group = { title: string; rows: Row[] };

const dash = <span className="text-[var(--muted)]">-</span>;
const TD = "border-b border-[var(--divider)] px-3 py-2 align-top";

function pairGroup(title: string, runs: RunRow[], pick: (r: RunRow) => Record<string, string | number>, fmt: (v: string | number) => string): Group {
  const keys = [...new Set(runs.flatMap((r) => Object.keys(pick(r))))].sort();
  return {
    title,
    rows: keys.map((key) => {
      const texts = runs.map((r) => (pick(r)[key] === undefined ? undefined : fmt(pick(r)[key])));
      return { key, texts, cells: texts.map((t) => t ?? dash) };
    }),
  };
}

function detailGroup(runs: RunRow[], extras: Record<string, RunExtras | undefined>): Group {
  const line = (key: string, texts: (string | undefined)[], cells?: ReactNode[]): Row => ({ key, texts, cells: cells ?? texts.map((t) => t ?? dash) });
  const lineage = (key: string, pick: (e: RunExtras) => { text: string; node: ReactNode }[]): Row => {
    const per = runs.map((r) => (extras[r.run_id] ? pick(extras[r.run_id]!) : undefined));
    return line(key, per.map((p) => (p ? p.map((i) => i.text).join(", ") || undefined : "...")),
      per.map((p, n) => (p === undefined ? <span key={n} className="text-[var(--muted)]">Loading...</span> : p.length === 0 ? <span key={n}>{dash}</span> : <div key={n} className="flex flex-col gap-0.5">{p.map((i) => <span key={i.text}>{i.node}</span>)}</div>)));
  };
  return {
    title: "Run details",
    rows: [
      line("Run ID", runs.map((r) => r.run_id), runs.map((r) => <span key={r.run_id} className="mono text-xs">{r.run_id}</span>)),
      line("Status", runs.map((r) => r.status), runs.map((r) => <RunStatus key={r.run_id} status={r.status} />)),
      line("Start time", runs.map((r) => (r.start_time ? String(r.start_time) : undefined)), runs.map((r) => (r.start_time ? fmtTime(r.start_time) : dash))),
      line("Duration", runs.map((r) => fmtDuration(r.duration_ms))),
      line("Created by", runs.map((r) => r.user ?? undefined)),
      line("Source", runs.map((r) => r.source ?? undefined)),
      lineage("Datasets", (e) => e.datasets.map((d) => ({ text: `${d.name} (${d.digest})`, node: `${d.name} (${d.digest})` }))),
      lineage("Registered models", (e) => e.registered.map((v) => ({ text: `${v.name} v${v.version}`, node: <Link className={linkCls} href={`/models/${enc(v.name)}/versions/${v.version}`}>{v.name} v{v.version}</Link> }))),
    ],
  };
}

export function DetailsTable({ runs, colors, extras, onRemove }: { runs: RunRow[]; colors: Record<string, string>; extras: Record<string, RunExtras | undefined>; onRemove: (runId: string) => void }) {
  const [diffOnly, setDiffOnly] = useState(false);
  const [q, setQ] = useState("");
  const groups = useMemo(() => [
    detailGroup(runs, extras),
    pairGroup("Parameters", runs, (r) => r.params, String),
    pairGroup("Metrics", runs, (r) => r.metrics, (v) => fmtNum(Number(v))),
    pairGroup("Tags", runs, (r) => r.tags, String),
  ], [runs, extras]);

  const needle = q.trim().toLowerCase();
  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-3">
        <SearchInput value={q} onValueChange={setQ} placeholder="Search parameters, metrics and tags" aria-label="Search parameters, metrics and tags" wrapperClassName="w-[320px] max-w-full" />
        <CheckToggle checked={diffOnly} onChange={setDiffOnly}>Show diff only</CheckToggle>
      </div>
      <div className="overflow-x-auto rounded-lg border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]">
        <table className="w-full min-w-max border-separate border-spacing-0 text-[13px]">
          <thead>
            <tr>
              <th className="sticky left-0 z-10 h-[var(--row-h)] w-[220px] border-b border-[var(--line)] bg-[var(--bg)] px-3 text-left text-[12px] font-semibold tracking-wide text-[var(--muted)]">Run</th>
              {runs.map((r) => (
                <th key={r.run_id} className="h-[var(--row-h)] min-w-[180px] border-b border-[var(--line)] bg-[var(--bg)] px-3 text-left text-[13px] font-semibold">
                  <span className="flex items-center gap-2">
                    <RunDot color={colors[r.run_id]} />
                    <Link href={`/experiments/${r.experiment_id}/runs/${r.run_id}`} className={`${linkCls} max-w-[200px] truncate`}>{r.name || r.run_id.slice(0, 8)}</Link>
                    {runs.length > 2 && <IconButton size="sm" label={`Remove ${r.name || r.run_id} from comparison`} icon={<X />} onClick={() => onRemove(r.run_id)} className="ml-auto" />}
                  </span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {groups.map((g) => {
              const rows = g.rows.filter((r) => (!diffOnly || new Set(r.texts).size > 1) && (!needle || r.key.toLowerCase().includes(needle)));
              return (
                <Fragment key={g.title}>
                  <tr><td colSpan={runs.length + 1} className="border-b border-[var(--divider)] bg-[var(--raised)] px-3 py-2 text-[12px] font-semibold uppercase tracking-wider text-[var(--muted)]">{g.title} <span className="font-normal normal-case tracking-normal text-[var(--faint)]">({rows.length})</span></td></tr>
                  {rows.length === 0 && <tr><td colSpan={runs.length + 1} className={`${TD} text-[var(--muted)]`}>{needle || diffOnly ? "Nothing matches the current filters." : `No ${g.title.toLowerCase()} were logged.`}</td></tr>}
                  {rows.map((r) => {
                    const differs = new Set(r.texts).size > 1;
                    return (
                      <tr key={r.key} className="hover:bg-[var(--hover)]">
                        <td className={`${TD} sticky left-0 z-[1] bg-[var(--panel)] break-all ${differs ? "font-semibold" : ""}`}>{r.key}</td>
                        {r.cells.map((c, i) => <td key={runs[i].run_id} className={`${TD} break-all ${differs ? "bg-[var(--accent-bg)]" : ""}`}>{c}</td>)}
                      </tr>
                    );
                  })}
                </Fragment>
              );
            })}
          </tbody>
        </table>
        {runs.length === 0 && <EmptyState compact art="list" title="No runs in this view" />}
      </div>
    </div>
  );
}
