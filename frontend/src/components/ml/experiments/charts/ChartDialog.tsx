// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, Dialog, Field, Input, Select } from "@/components/shell";
import { SearchBox } from "@/components/ml/ui";
import { KIND_LABEL, X_AXIS_LABEL, axisLabel, type AxisRef, type ChartCfg } from "./config";

type Option = { id: string; label: string; group?: string };

/** Searchable checkbox list; selection order is kept (parallel coordinates draw axes in that order). */
function CheckList({ options, value, onChange, empty }: { options: Option[]; value: string[]; onChange: (v: string[]) => void; empty: string }) {
  const [q, setQ] = useState("");
  const shown = options.filter((o) => o.label.toLowerCase().includes(q.toLowerCase()));
  return (
    <div className="overflow-hidden rounded-lg border border-[var(--control-border)] bg-[var(--surface-1)]">
      <div className="border-b border-[var(--divider)] p-2"><SearchBox value={q} onChange={setQ} placeholder="Search" className="h-7" /></div>
      <div className="max-h-[200px] overflow-auto py-1">
        {shown.map((o) => (
          <label key={o.id} className="flex cursor-pointer items-center gap-2 px-3 py-1 hover:bg-[var(--hover)]">
            <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={value.includes(o.id)} onChange={(e) => onChange(e.target.checked ? [...value, o.id] : value.filter((v) => v !== o.id))} />
            <span className="min-w-0 flex-1 truncate">{o.label}</span>
            {o.group && <span className="text-[12px] text-[var(--muted)]">{o.group}</span>}
          </label>
        ))}
        {shown.length === 0 && <div className="px-3 py-2 text-[var(--muted)]">{options.length === 0 ? empty : "No matches"}</div>}
      </div>
    </div>
  );
}

/** Add or configure one chart. The chart kind is fixed once created. */
export function ChartDialog({ initial, isNew, metricKeys, paramKeys, onSave, onClose }: {
  initial: ChartCfg; isNew: boolean; metricKeys: string[]; paramKeys: string[]; onSave: (c: ChartCfg) => void; onClose: () => void;
}) {
  const [cfg, setCfg] = useState(initial);
  const patch = (p: Partial<ChartCfg>) => setCfg((c) => ({ ...c, ...p }));
  const metricOptions: Option[] = metricKeys.map((k) => ({ id: k, label: k }));
  const axisOptions: Option[] = [...metricKeys.map((k) => ({ id: `metric:${k}`, label: k, group: "Metric" })), ...paramKeys.map((k) => ({ id: `param:${k}`, label: k, group: "Parameter" }))];
  const axisSelect = [{ value: "", label: "Choose..." }, ...axisOptions.map((o) => ({ value: o.id as AxisRef, label: `${o.label} (${o.group?.toLowerCase()})` }))];
  const valid = cfg.kind === "line" || cfg.kind === "bar" ? cfg.metrics.length > 0 : cfg.kind === "scatter" ? !!cfg.x && !!cfg.y : cfg.axes.length >= 2;

  return (
    <Dialog title={`${isNew ? "Add" : "Configure"} ${KIND_LABEL[cfg.kind].toLowerCase()}`} onClose={onClose} width={560}
      footer={<>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!valid} onClick={() => onSave(cfg)}>{isNew ? "Add chart" : "Save"}</Button>
      </>}>
      <div className="space-y-4">
        <Field label="Title"><Input value={cfg.title} onChange={(e) => patch({ title: e.target.value })} placeholder="Automatic" wrapperClassName="w-full" /></Field>
        {(cfg.kind === "line" || cfg.kind === "bar") && (
          <div className="flex flex-col gap-1">
            <span className="font-semibold">Metrics</span>
            <CheckList options={metricOptions} value={cfg.metrics} onChange={(metrics) => patch({ metrics })} empty="The loaded runs have no metrics" />
          </div>
        )}
        {cfg.kind === "line" && (
          <>
            <Field label="X axis">
              <Select<ChartCfg["xAxis"]> aria-label="X axis" value={cfg.xAxis} onChange={(xAxis) => patch({ xAxis })} className="w-full"
                options={(Object.keys(X_AXIS_LABEL) as ChartCfg["xAxis"][]).map((v) => ({ value: v, label: X_AXIS_LABEL[v] }))} />
            </Field>
            <Field label={`Smoothing: ${cfg.smoothing === 0 ? "off" : cfg.smoothing.toFixed(2)}`}>
              <input type="range" min={0} max={0.95} step={0.05} value={cfg.smoothing} onChange={(e) => patch({ smoothing: Number(e.target.value) })} className="w-full accent-[var(--accent)]" />
            </Field>
            <label className="flex cursor-pointer items-center gap-2"><input type="checkbox" className="size-4 accent-[var(--accent)]" checked={cfg.logY} onChange={(e) => patch({ logY: e.target.checked })} />Logarithmic Y axis (positive values only)</label>
          </>
        )}
        {cfg.kind === "scatter" && (
          <div className="grid grid-cols-2 gap-3">
            <Field label="X axis"><Select aria-label="X axis" value={cfg.x} onChange={(x) => patch({ x })} options={axisSelect} className="w-full" /></Field>
            <Field label="Y axis"><Select aria-label="Y axis" value={cfg.y} onChange={(y) => patch({ y })} options={axisSelect} className="w-full" /></Field>
          </div>
        )}
        {cfg.kind === "parallel" && (
          <div className="flex flex-col gap-1">
            <span className="font-semibold">Axes ({cfg.axes.length} selected, at least 2)</span>
            <CheckList options={axisOptions} value={cfg.axes} onChange={(axes) => patch({ axes })} empty="The loaded runs have no metrics or parameters" />
            {cfg.axes.length > 0 && <span className="text-[12px] text-[var(--muted)]">Order: {cfg.axes.map(axisLabel).join(", ")}</span>}
          </div>
        )}
      </div>
    </Dialog>
  );
}
