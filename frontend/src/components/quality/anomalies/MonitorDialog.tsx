// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { Button, Dialog, Field, Input, Select, Spinner, toast } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import { CellCheck, Notice, TablePicker, send, useFetch } from "../shared";
import type { CatalogMetric, MetricCatalog, Monitor } from "./types";

const KINDS: { kind: string; label: string }[] = [
  { kind: "null_rate", label: "Null rate" }, { kind: "distinct", label: "Distinct" }, { kind: "min", label: "Min" }, { kind: "max", label: "Max" }, { kind: "mean", label: "Mean" },
];
const DETECTORS = [
  { value: "ecod", label: "ECOD (default, no tuning)" }, { value: "iforest", label: "Isolation Forest" },
];
const SENSITIVITIES = [
  { value: "low", label: "Low: only large moves" }, { value: "medium", label: "Medium" }, { value: "high", label: "High: also small moves" },
];
const AUTO = "";

/** Create a monitor (pick a table) or edit one (the table is fixed). */
export function MonitorDialog({ monitor, initialTable, onClose, onSaved }: { monitor?: Monitor; initialTable?: string; onClose: () => void; onSaved: () => void }) {
  const [table, setTable] = useState(monitor?.table ?? initialTable ?? "");
  const [picked, setPicked] = useState<Set<string> | null>(monitor ? new Set(monitor.metrics) : null);
  const [freshness, setFreshness] = useState<string | null>(monitor ? monitor.freshness_column ?? AUTO : null);
  const [interval, setIntervalMinutes] = useState(String(monitor?.interval_minutes ?? 60));
  const [detector, setDetector] = useState<string>(monitor?.detector ?? "ecod");
  const [sensitivity, setSensitivity] = useState<string>(monitor?.sensitivity ?? "medium");
  const [minHistory, setMinHistory] = useState(String(monitor?.min_history ?? 24));
  const [cooldown, setCooldown] = useState(String(monitor?.cooldown_hours ?? 6));
  const [saving, setSaving] = useState(false);

  const cat = useFetch<MetricCatalog>(table ? `/api/anomalies/metrics?table=${encodeURIComponent(table)}` : null);
  const catalog = cat.data?.table === table ? cat.data : null;
  const chosen = useMemo(() => picked ?? new Set((catalog?.metrics ?? []).filter((m) => m.default).map((m) => m.key)), [picked, catalog]);
  const byGroup = useMemo(() => {
    const columns = new Map<string, Map<string, CatalogMetric>>();
    const tableLevel: CatalogMetric[] = [];
    for (const m of catalog?.metrics ?? []) {
      if (m.column === null) { tableLevel.push(m); continue; }
      if (!columns.has(m.column)) columns.set(m.column, new Map());
      columns.get(m.column)!.set(m.kind, m);
    }
    return { tableLevel, columns };
  }, [catalog]);

  const usedColumns = new Set([...chosen].map((k) => k.split(":").slice(1).join(":")).filter(Boolean)).size;
  const max = catalog?.max_columns ?? 20;
  const freshnessOn = chosen.has("freshness_seconds");
  const freshnessValue = freshness ?? (catalog && !catalog.delta ? catalog.suggested_freshness_column ?? AUTO : AUTO);

  const toggle = (key: string, on: boolean) => {
    const next = new Set(chosen);
    if (on) next.add(key); else next.delete(key);
    setPicked(next);
  };
  const floor = catalog?.min_history_floor ?? 8;
  const problems: string[] = [];
  if (!table) problems.push("Choose a table.");
  if (table && catalog && chosen.size === 0) problems.push("Choose at least one metric.");
  if (usedColumns > max) problems.push(`A monitor can measure at most ${max} columns (${usedColumns} chosen).`);
  const intervalN = Number(interval), historyN = Number(minHistory), cooldownN = Number(cooldown);
  if (!Number.isInteger(intervalN) || intervalN < 1 || intervalN > 10080) problems.push("Interval is 1 to 10080 minutes.");
  if (!Number.isInteger(historyN) || historyN < floor || historyN > 500) problems.push(`Minimum history is ${floor} to 500 points.`);
  if (!(cooldownN >= 0) || cooldownN > 720) problems.push("Cooldown is 0 to 720 hours.");

  const save = async () => {
    setSaving(true);
    try {
      const body = {
        metrics: [...chosen], freshness_column: freshnessOn && freshnessValue ? freshnessValue : null, interval_minutes: intervalN,
        detector, sensitivity, min_history: historyN, cooldown_hours: cooldownN,
      };
      if (monitor) await send<Monitor>("PUT", `/api/anomalies/monitors/${monitor.id}`, body);
      else await send<Monitor>("POST", "/api/anomalies/monitors", { ...body, table });
      toast.success(monitor ? "Monitor updated" : "Monitor created, the first collection runs within seconds");
      onSaved();
    } catch { /* api() already showed the server's message */ } finally { setSaving(false); }
  };

  return (
    <Dialog title={monitor ? `Edit monitor: ${monitor.table}` : "New anomaly monitor"} onClose={onClose} width={720}
      description="Metrics are collected on a schedule; each new value is compared with the history of that metric."
      footer={<>
        {problems.length > 0 && table && <span role="status" className="mr-auto min-w-0 self-center truncate text-[12px] text-[var(--warn)]" title={problems.join(" ")}>{problems[0]}</span>}
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={saving} disabled={problems.length > 0} onClick={save}>{monitor ? "Save changes" : "Create monitor"}</Button>
      </>}>
      <div className="space-y-4">
        <Field label="Table">
          {monitor ? <div className="mono text-[13px]">{monitor.table}</div> : <TablePicker value={table} onChange={(t) => { setTable(t); setPicked(null); setFreshness(null); }} className="w-full" />}
        </Field>
        {table && !catalog && (cat.error ? <Notice tone="err">{cat.error}</Notice> : <div className="flex items-center gap-2 text-[var(--muted)]"><Spinner size={14} />Reading table...</div>)}
        {catalog && (
          <>
            <div className="flex flex-col gap-1" role="group" aria-label="Metrics">
              <span className="font-medium">Metrics</span>
              <div className="max-h-[260px] overflow-auto rounded-lg border border-[var(--line)]">
                <table className="w-full text-[13px]">
                  <thead className="sticky top-0 bg-[var(--surface-3)] text-left text-[12px] text-[var(--muted)]">
                    <tr><th className="px-3 py-1.5 font-semibold">Column</th>{KINDS.map((k) => <th key={k.kind} className="px-2 py-1.5 text-center font-semibold">{k.label}</th>)}</tr>
                  </thead>
                  <tbody>
                    {byGroup.tableLevel.map((m) => (
                      <tr key={m.key} className="border-t border-[var(--divider)]">
                        <td className="px-3 py-1.5" colSpan={KINDS.length + 1}>
                          <span title={m.reason ?? undefined} className={m.available ? "" : "text-[var(--muted)]"}>
                            <Check checked={chosen.has(m.key)} disabled={!m.available} onChange={(v) => toggle(m.key, v)}>
                              {m.label}{m.reason && <span className="ml-2 text-[12px] text-[var(--muted)]">({m.reason})</span>}
                            </Check>
                          </span>
                        </td>
                      </tr>
                    ))}
                    {[...byGroup.columns.entries()].map(([column, kinds]) => (
                      <tr key={column} className="border-t border-[var(--divider)]">
                        <td className="mono truncate px-3 py-1.5">{column}</td>
                        {KINDS.map((k) => {
                          const m = kinds.get(k.kind);
                          return (
                            <td key={k.kind} className="px-2 py-1.5 text-center">
                              {m && <CellCheck checked={chosen.has(m.key)} disabled={!m.available} title={m.reason ?? undefined} label={`${k.label} of ${column}`} onChange={(v) => toggle(m.key, v)} />}
                            </td>
                          );
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <span className="text-[12px] text-[var(--muted)]">{`${usedColumns} of ${max} columns chosen. Distinct counts read every value, so they cost more on large tables.`}</span>
            </div>
            {freshnessOn && (
              <Field label="Freshness source" hint="Delta tables use their latest commit. For other tables choose the date column that shows when data last arrived; with no column the latest change recorded by the catalog is used.">
                <Select value={freshnessValue} onChange={setFreshness} className="w-full" aria-label="Freshness column"
                  options={[{ value: AUTO, label: catalog.delta ? "Latest Delta commit" : "Latest recorded change (no column)" },
                    ...catalog.freshness_columns.map((c) => ({ value: c, label: `max(${c})` }))]} />
              </Field>
            )}
          </>
        )}
        <div className="grid grid-cols-2 gap-4">
          <Field label="Collect every (minutes)"><Input type="number" min={1} max={10080} value={interval} onChange={(e) => setIntervalMinutes(e.target.value)} /></Field>
          <Field label="Cooldown between alerts (hours)" hint="A metric that alerted stays quiet this long."><Input type="number" min={0} max={720} value={cooldown} onChange={(e) => setCooldown(e.target.value)} /></Field>
          <Field label="Detector"><Select value={detector} onChange={setDetector} options={DETECTORS} className="w-full" aria-label="Detector" /></Field>
          <Field label="Sensitivity"><Select value={sensitivity} onChange={setSensitivity} options={SENSITIVITIES} className="w-full" aria-label="Sensitivity" /></Field>
          <Field label="Minimum history (points)" hint="Nothing is scored before this many points exist."><Input type="number" min={floor} max={500} value={minHistory} onChange={(e) => setMinHistory(e.target.value)} /></Field>
        </div>
      </div>
    </Dialog>
  );
}
