// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Check } from "lucide-react";
import { api } from "@/app/lib";
import { timeAgo } from "@/components/workspace/ui";
import { HUES, Table, cx, hueBg, hueColor, hueLine, type Column, type Hue } from "@/components/shell";
import type { ColumnInfo, Preview } from "./types";

export const API_BASE = "/api/marketplace";
export const HOME = "/marketplace";

/** Fetch a JSON endpoint. `path` null disables fetching. Loading is `data === null && error === null`. */
export function useLoad<T>(path: string | null) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!path) return;
    let alive = true;
    api<T>(path)
      .then((d) => { if (alive) { setData(d); setError(null); } })
      .catch((e: Error) => { if (alive) setError(e.message); });
    return () => { alive = false; };
  }, [path, tick]);
  /** Fetch again. Keeps the current data on screen unless `clear` is set. */
  const reload = useCallback((clear = false) => {
    if (clear) setData(null);
    setError(null);
    setTick((t) => t + 1);
  }, []);
  return { data, error, reload };
}

/** Whether the signed-in person may connect a provider (catalog.write, Databricks' CREATE PROVIDER). Until the answer arrives the buttons stay, and the server decides. */
export function useCanConnectProvider(): boolean {
  const me = useLoad<{ permissions?: string[] }>("/api/settings/whoami");
  return me.data === null || (me.data.permissions ?? []).includes("catalog.write");
}

export function ago(iso: string | null | undefined): string {
  return iso ? timeAgo(Date.parse(iso)) : "";
}

/** A stable accent hue for a name, so the same provider always gets the same color. */
export function hueOf(name: string): Hue {
  let h = 0;
  for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) >>> 0;
  return HUES[h % HUES.length];
}

export function ErrorNote({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div role="alert" className={cx("rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2 text-[var(--text)]", className)}>
      {children}
    </div>
  );
}

/** Rounded square with the first letter of an organization name, tinted in the hue of the name. Stands in for a logo. */
export function Mark({ name, size = 16, className }: { name: string; size?: number; className?: string }) {
  const hue = hueOf(name);
  return (
    <span aria-hidden className={cx("inline-flex shrink-0 items-center justify-center rounded-md font-semibold uppercase leading-none", className)}
      style={{ width: size, height: size, fontSize: Math.max(9, Math.round(size * 0.5)), color: hueColor(hue), background: hueBg(hue), boxShadow: `inset 0 0 0 1px ${hueLine(hue)}` }}>
      {name.trim().charAt(0) || "?"}
    </span>
  );
}

export function Checkbox({ checked, onChange, children, className }: { checked: boolean; onChange: (v: boolean) => void; children: ReactNode; className?: string }) {
  return (
    <label className={cx("flex min-h-8 cursor-pointer items-center gap-2 text-[13px]", className)}>
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="peer sr-only" />
      <span aria-hidden className={cx("flex size-4 shrink-0 items-center justify-center rounded-[4px] border transition-shadow peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-[var(--focus)]",
        checked ? "border-transparent bg-[image:var(--grad-primary)] text-[var(--on-grad)] shadow-[0_0_12px_-3px_var(--accent)]" : "border-[var(--control-border)] bg-[var(--surface-1)]")}>
        {checked && <Check size={12} strokeWidth={3} />}
      </span>
      <span className="flex min-w-0 flex-1 items-center gap-1.5">{children}</span>
    </label>
  );
}

function cellText(v: unknown): string {
  if (v === null || v === undefined) return "null";
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

const GRID_COLUMN_WIDTH = "176px";

/** The first rows of a table: every column 176px wide, scrolling sideways when there are many. */
export function SampleGrid({ data }: { data: Preview }) {
  if (!data.columns.length) return <div className="py-6 text-[var(--muted)]">No rows to show.</div>;
  const columns: Column<unknown[]>[] = data.columns.map((name, j) => ({
    key: `${j}:${name}`, header: name, width: GRID_COLUMN_WIDTH,
    cell: (r) => {
      const v = r[j];
      const text = cellText(v);
      return <span title={text} className={cx(v === null || v === undefined ? "text-[var(--faint)]" : typeof v === "number" && "tnum")}>{text}</span>;
    },
  }));
  return (
    <div className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--panel)]">
      <Table columns={columns} rows={data.rows} rowKey={(_, i) => String(i)} maxHeight={420} density="dense" zebra />
    </div>
  );
}

export function SchemaGrid({ columns }: { columns: ColumnInfo[] }) {
  const showNullable = columns.some((c) => c.nullable !== undefined);
  const cols: Column<ColumnInfo>[] = [
    {
      key: "name", header: "Column", width: "40%",
      cell: (c) => (
        <span className="inline-flex items-center gap-2">
          {c.name}
          {c.partition && <span className="rounded bg-[var(--accent-2-bg)] px-1.5 text-[11px] leading-4 text-[var(--accent-2)]">partition</span>}
        </span>
      ),
    },
    { key: "type", header: "Type", cell: (c) => <span className="mono text-[12px] text-[var(--accent-3)]" title={c.type}>{c.type}</span> },
    ...(showNullable ? [{ key: "nullable", header: "Nullable", width: "120px", cell: (c: ColumnInfo) => <span className="text-[var(--muted)]">{c.nullable === false ? "No" : "Yes"}</span> }] : []),
  ];
  return (
    <div className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--panel)]">
      <Table columns={cols} rows={columns} rowKey={(c) => c.name} maxHeight={420} density="dense" zebra />
    </div>
  );
}
