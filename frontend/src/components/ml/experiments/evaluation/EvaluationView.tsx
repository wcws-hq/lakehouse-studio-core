// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { Table2 } from "lucide-react";
import { api } from "@/app/lib";
import { EmptyState, Select, Skeleton, Spinner } from "@/components/shell";
import { Popover, SearchBox, cx, useFetch } from "@/components/ml/ui";
import { useRunColor } from "../charts/colors";
import { ErrorState, RunDot } from "../parts";
import { enc, type EvalIndex, type EvalTable, type RunRow } from "../types";

const MAX_RUNS = 6;
const KEY_GUESSES = ["inputs", "input", "request", "prompt", "question"];

const show = (v: unknown): string => (v === null || v === undefined ? "" : typeof v === "string" ? v : typeof v === "number" ? String(Number(v.toPrecision(6))) : JSON.stringify(v));

type Loaded = { table: EvalTable | null; error: string | null };

/** Fetches one table artifact per run; entries appear as they arrive. */
function useRunTables(runIds: string[], path: string) {
  const idKey = runIds.join(",");
  const signature = `${idKey}|${path}`;
  const [state, setState] = useState<{ signature: string; map: Record<string, Loaded> }>({ signature, map: {} });
  useEffect(() => {
    let live = true;
    const put = (id: string, value: Loaded) => live && setState((s) => ({ signature, map: { ...(s.signature === signature ? s.map : {}), [id]: value } }));
    for (const id of idKey ? idKey.split(",") : []) {
      api<EvalTable>(`/api/experiments/runs/${enc(id)}/table?path=${enc(path)}`)
        .then((table) => put(id, { table, error: null }))
        .catch((e: Error) => put(id, { table: null, error: e.message }));
    }
    return () => { live = false; };
  }, [idKey, path, signature]);
  return state.signature === signature ? state.map : EMPTY_LOADED;
}

const EMPTY_LOADED: Record<string, Loaded> = {};

/** Side by side model outputs of several runs for the same evaluation table, rows matched on a key column such as the input. */
export function EvaluationView({ experimentId, runs, scoped }: { experimentId: string; runs: RunRow[]; scoped: boolean }) {
  const runColor = useRunColor();
  const ids = useMemo(() => runs.slice(0, 100).map((r) => r.run_id), [runs]);
  const index = useFetch<EvalIndex>(`/api/experiments/${enc(experimentId)}/evaluation?run_ids=${ids.map(enc).join(",")}`);
  const [chosenPath, setPath] = useState<string | null>(null);
  const [keyColumn, setKey] = useState<string | null>(null);
  const [shownColumns, setShownColumns] = useState<string[] | null>(null);
  const [q, setQ] = useState("");

  const withTables = useMemo(() => index.data?.runs ?? [], [index.data]);
  const paths = useMemo(() => [...new Set(withTables.flatMap((r) => r.tables))], [withTables]);
  const path = chosenPath && paths.includes(chosenPath) ? chosenPath : paths[0] ?? "";
  const candidates = withTables.filter((r) => r.tables.includes(path));
  const compared = candidates.slice(0, MAX_RUNS);
  const loaded = useRunTables(compared.map((r) => r.run_id), path);

  const columns = useMemo(() => [...new Set(Object.values(loaded).flatMap((l) => l.table?.columns ?? []))], [loaded]);
  const key = keyColumn && columns.includes(keyColumn) ? keyColumn : KEY_GUESSES.find((g) => columns.includes(g)) ?? columns[0] ?? "";
  const valueColumns = columns.filter((c) => c !== key);
  const visibleColumns = (shownColumns ?? valueColumns.slice(0, 3)).filter((c) => valueColumns.includes(c));

  const rows = useMemo(() => {
    const byKey = new Map<string, Record<string, Record<string, unknown>>>();
    for (const r of compared) {
      const t = loaded[r.run_id]?.table;
      const ki = t ? t.columns.indexOf(key) : -1;
      if (!t || ki < 0) continue;
      for (const row of t.rows) {
        const k = show(row[ki]);
        const cells = byKey.get(k) ?? {};
        cells[r.run_id] = Object.fromEntries(t.columns.map((c, i) => [c, row[i]]));
        byKey.set(k, cells);
      }
    }
    const needle = q.trim().toLowerCase();
    return [...byKey.entries()].filter(([k, cells]) => !needle || k.toLowerCase().includes(needle)
      || Object.values(cells).some((c) => Object.values(c).some((v) => show(v).toLowerCase().includes(needle))));
  }, [compared, loaded, key, q]);

  if (index.error) return <ErrorState title="Could not look for evaluation results" message={index.error} onRetry={index.reload} />;
  if (!index.data) return <div role="status" aria-label="Looking for evaluation results" className="space-y-3 py-2"><Skeleton className="h-8 w-full max-w-[640px]" /><Skeleton className="h-48 w-full" /></div>;
  if (withTables.length === 0) {
    return (
      <EmptyState art="data" title="No evaluation results"
        description={<>{scoped ? "None of the selected runs logged" : "None of these runs logged"} an evaluation table. Log one with <code className="mono">mlflow.log_table(data, &quot;eval_results.json&quot;)</code> or run <code className="mono">mlflow.evaluate</code>, and the outputs of each run can be compared here.</>} />
    );
  }
  const pending = compared.some((r) => !loaded[r.run_id]);

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Select aria-label="Evaluation table" value={path} onChange={(p) => { setPath(p); setKey(null); setShownColumns(null); }} prefix={<Table2 size={14} />} className="min-w-[240px]" options={paths.map((p) => ({ value: p, label: p }))} />
        <Select aria-label="Match rows on" value={key} onChange={setKey} prefix={<span className="text-[var(--muted)]">Match on</span>} className="min-w-[200px]" options={columns.map((c) => ({ value: c, label: c }))} />
        <Popover label="Columns" width={240}>
          {() => valueColumns.map((c) => {
            const on = visibleColumns.includes(c);
            return (
              <label key={c} className="flex cursor-pointer items-center gap-2 px-3 py-1.5 hover:bg-[var(--hover)]">
                <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={on} onChange={() => setShownColumns(on ? visibleColumns.filter((v) => v !== c) : [...visibleColumns, c])} />
                <span className="truncate">{c}</span>
              </label>
            );
          })}
        </Popover>
        <SearchBox value={q} onChange={setQ} placeholder="Search results" className="w-[260px]" />
        <span className="ml-auto text-[var(--muted)]">
          {compared.length} run{compared.length === 1 ? "" : "s"} compared{candidates.length > MAX_RUNS ? `, first ${MAX_RUNS} of ${candidates.length}` : ""}
          {withTables.length < runs.length ? `. ${runs.length - withTables.length} without tables` : ""}
        </span>
      </div>

      {pending && <div className="mb-2 flex items-center gap-2 text-[var(--muted)]"><Spinner size={14} /> Loading tables...</div>}
      {compared.map((r) => loaded[r.run_id]?.error && <div key={r.run_id} className="mb-2 text-[var(--err)]">{r.name}: {loaded[r.run_id].error}</div>)}

      <div className="overflow-auto rounded-lg border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]" style={{ maxHeight: "calc(100vh - 330px)" }}>
        <table className="w-full border-separate border-spacing-0 text-[13px]">
          <thead>
            <tr>
              <th rowSpan={2} className="sticky left-0 top-0 z-20 min-w-[240px] border-b border-r border-[var(--line)] bg-[var(--bg)] px-3 py-2 text-left align-bottom text-[12px] font-semibold tracking-wide text-[var(--muted)]">{key || "Row"}</th>
              {compared.map((r) => (
                <th key={r.run_id} colSpan={Math.max(1, visibleColumns.length)} className="sticky top-0 z-10 border-b border-l border-[var(--divider)] bg-[var(--bg)] px-3 py-2 text-left font-semibold">
                  <span className="flex items-center gap-2"><RunDot color={runColor(r.run_id)} /><span className="truncate">{r.name}</span></span>
                </th>
              ))}
            </tr>
            <tr>
              {compared.flatMap((r) => visibleColumns.map((c) => (
                <th key={`${r.run_id}:${c}`} className="sticky top-[37px] z-10 border-b border-l border-[var(--line)] bg-[var(--bg)] px-3 py-1 text-left text-[12px] font-semibold text-[var(--muted)]">{c}</th>
              )))}
            </tr>
          </thead>
          <tbody>
            {rows.map(([k, cells]) => (
              <tr key={k} className="align-top hover:bg-[var(--hover)]">
                <td className="sticky left-0 z-[1] border-b border-r border-[var(--divider)] bg-[var(--panel)] p-3"><div className="max-h-[120px] overflow-auto whitespace-pre-wrap break-words">{k}</div></td>
                {compared.flatMap((r) => visibleColumns.map((c) => {
                  const v = cells[r.run_id]?.[c];
                  return (
                    <td key={`${r.run_id}:${c}`} className={cx("border-b border-l border-[var(--divider)] p-3", v === undefined && "text-[var(--muted)]")}>
                      <div className="max-h-[120px] overflow-auto whitespace-pre-wrap break-words">{v === undefined ? "-" : show(v)}</div>
                    </td>
                  );
                }))}
              </tr>
            ))}
            {rows.length === 0 && !pending && <tr><td colSpan={1 + compared.length * Math.max(1, visibleColumns.length)} className="p-6 text-center text-[var(--muted)]">No rows match.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}
