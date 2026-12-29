// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { Check, ChevronDown, Search } from "lucide-react";
import { Input, Popover, Select, cx } from "@/components/shell";
import { filterOptions, valueOf } from "./filters";
import type { DataStates, FilterValue, FilterValues, Widget } from "./types";

const FIELD = "h-8 min-w-0 rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-2 text-[13px] outline-none transition-[border-color,box-shadow] hover:border-[var(--muted)] focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--ring)]";

function MultiSelect({ options, value, onChange }: { options: string[]; value: string[]; onChange: (v: string[]) => void }) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const btn = useRef<HTMLButtonElement>(null);
  const shown = options.filter((o) => o.toLowerCase().includes(q.toLowerCase()));
  const summary = value.length === 0 ? "All" : value.length <= 2 ? value.join(", ") : `${value.length} selected`;
  const toggle = (o: string) => onChange(value.includes(o) ? value.filter((v) => v !== o) : [...value, o]);
  return (
    <>
      <button ref={btn} type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)}
        className={cx("flex h-8 w-full cursor-pointer items-center gap-2 rounded border bg-[var(--surface-2)] px-3 text-left text-[13px]", open ? "border-[var(--accent)] shadow-[0_0_0_3px_var(--ring)]" : "border-[var(--control-border)] hover:border-[var(--muted)]")}>
        <span className={cx("min-w-0 flex-1 truncate", value.length === 0 && "text-[var(--muted)]")}>{summary}</span>
        <ChevronDown size={16} className="shrink-0 text-[var(--muted)]" />
      </button>
      <Popover anchorRef={btn} open={open} onClose={() => setOpen(false)} matchWidth className="max-h-[320px] overflow-auto" style={{ minWidth: 200 }}>
        <div className="sticky top-0 border-b border-[var(--divider)] bg-[var(--raised)] p-2">
          <Input autoFocus value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search" aria-label="Search values" wrapperClassName="w-full" leading={<Search />} />
        </div>
        <button type="button" onClick={() => onChange([])} className="flex h-8 w-full items-center gap-2 px-3 text-left hover:bg-[var(--hover)]">
          <span className="flex size-4 items-center justify-center">{value.length === 0 && <Check size={14} />}</span>All
        </button>
        {shown.map((o) => (
          <label key={o} className="flex h-8 cursor-pointer items-center gap-2 px-3 hover:bg-[var(--hover)]">
            <input type="checkbox" checked={value.includes(o)} onChange={() => toggle(o)} className="size-4 accent-[var(--accent)]" />
            <span className="truncate">{o}</span>
          </label>
        ))}
        {shown.length === 0 && <div className="px-3 py-2 text-[var(--muted)]">No values</div>}
      </Popover>
    </>
  );
}

/** The control inside a filter widget; changes flow to `onChange` and drive parameters and row filters. */
export default function FilterControl({ widget, states, filters, values, onChange, label }: {
  widget: Widget;
  states: DataStates;
  filters: Widget[];
  values: FilterValues;
  onChange: (v: FilterValue) => void;
  label?: string;
}) {
  const f = widget.filter!;
  const value = valueOf(widget, values);
  const options = useMemo(() => filterOptions(widget, states, filters, values), [widget, states, filters, values]);
  const loading = f.bindings.some((b) => b.kind === "field" && states[b.dataset_id]?.status === "loading");
  const failed = f.bindings.map((b) => states[b.dataset_id]).find((s) => s?.status === "error");
  // A single-value filter without the All option always has a selection: the first option until the user picks another.
  const mustPick = f.kind === "single" && !f.allow_all && f.bindings.some((b) => b.kind === "field") && options.length > 0 && !(typeof value === "string" && options.includes(value));
  useEffect(() => { if (mustPick) onChange(options[0]); });

  if (f.bindings.length === 0) return <div className="flex h-full items-center justify-center px-3 text-center text-[var(--muted)]">Select fields or parameters to filter.</div>;
  const body = (() => {
    const hasOptions = f.bindings.some((b) => b.kind === "field");
    switch (f.kind) {
      case "single": {
        if (!hasOptions) return <input value={String(value ?? "")} onChange={(e) => onChange(e.target.value)} aria-label={label} className={cx(FIELD, "w-full")} />;
        const opts = [...(f.allow_all ? [{ value: "", label: "All" }] : []), ...options.map((o) => ({ value: o, label: o }))];
        const cur = typeof value === "string" && (f.allow_all || options.includes(value)) ? value : f.allow_all ? "" : options[0] ?? "";
        return <Select value={cur} onChange={onChange} options={opts} placeholder={loading ? "Loading" : "Select"} aria-label={label} className="w-full" />;
      }
      case "multiple": return hasOptions
        ? <MultiSelect options={options} value={Array.isArray(value) ? value : []} onChange={onChange} />
        : <input value={Array.isArray(value) ? value.join(", ") : ""} placeholder="Comma separated values" onChange={(e) => onChange(e.target.value.split(",").map((s) => s.trim()).filter(Boolean))} className={cx(FIELD, "w-full")} />;
      case "date": return <input type="date" value={String(value ?? "")} onChange={(e) => onChange(e.target.value)} aria-label={label} className={cx(FIELD, "w-full")} />;
      case "date_range": {
        const [lo = "", hi = ""] = Array.isArray(value) ? value : [];
        return (
          <div className="flex items-center gap-1">
            <input type="date" value={lo} onChange={(e) => onChange([e.target.value, hi])} aria-label="From" className={cx(FIELD, "flex-1")} />
            <span className="text-[var(--muted)]">to</span>
            <input type="date" value={hi} onChange={(e) => onChange([lo, e.target.value])} aria-label="To" className={cx(FIELD, "flex-1")} />
          </div>
        );
      }
      case "text": return <input value={String(value ?? "")} placeholder="Type to filter" onChange={(e) => onChange(e.target.value)} aria-label={label} className={cx(FIELD, "w-full")} />;
      case "range": {
        const nums = options.map(Number).filter(Number.isFinite);
        const min = nums.length ? Math.min(...nums) : 0;
        const max = nums.length ? Math.max(...nums) : 100;
        const [lo, hi] = Array.isArray(value) && value.length === 2 ? value : ["", ""];
        const loN = lo === "" ? min : Number(lo);
        const hiN = hi === "" ? max : Number(hi);
        return (
          <div className="flex flex-col gap-1">
            <div className="flex items-center gap-2">
              <input type="range" min={min} max={max} step="any" value={loN} aria-label="Minimum" onChange={(e) => onChange([e.target.value, String(hiN)])} className="min-w-0 flex-1 accent-[var(--accent)]" />
              <input type="range" min={min} max={max} step="any" value={hiN} aria-label="Maximum" onChange={(e) => onChange([String(loN), e.target.value])} className="min-w-0 flex-1 accent-[var(--accent)]" />
            </div>
            <div className="flex justify-between text-[12px] text-[var(--muted)]"><span>{loN}</span><span>{hiN}</span></div>
          </div>
        );
      }
    }
  })();
  return (
    <div className="flex h-full flex-col justify-center gap-1 px-3 pb-2">
      {body}
      {failed?.status === "error" && <span className="truncate text-[12px] text-[var(--err)]" title={failed.message}>{failed.message}</span>}
    </div>
  );
}
