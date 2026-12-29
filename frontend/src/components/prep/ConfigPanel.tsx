// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState, type ReactNode } from "react";
import { api } from "@/app/lib";
import { ArrowDown, ArrowUp, Plus, Trash2, X } from "lucide-react";
import { Button } from "@/components/shell/Button";
import { IconButton } from "@/components/shell/IconButton";
import { IconTile } from "@/components/shell/IconTile";
import { Input, TextArea } from "@/components/shell/Input";
import { Select } from "@/components/shell/Select";
import { Spinner } from "@/components/shell/Spinner";
import { cx } from "@/components/shell/cx";
import { toast } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import { ErrorBox } from "@/components/catalog/ui";
import { DEF, type Cfg, type Col, type Graph, type NodeAnalysis, type PNode } from "./types";

const IDENT = /^[A-Za-z_][A-Za-z0-9_]{0,62}$/;

function Label({ children, hint }: { children: ReactNode; hint?: string }) {
  return (
    <div className="mb-1">
      <span className="text-[13px] font-medium">{children}</span>
      {hint && <span className="ml-2 text-xs text-[var(--muted)]">{hint}</span>}
    </div>
  );
}

function ColumnSelect({ value, columns, onChange, empty = "Choose a column" }: { value: string; columns: Col[]; onChange: (v: string) => void; empty?: string }) {
  const known = columns.some((c) => c.name === value);
  return (
    <Select className="w-full" value={value} onChange={onChange}
      options={[{ value: "", label: empty }, ...(value && !known ? [{ value, label: `${value} (missing)` }] : []), ...columns.map((c) => ({ value: c.name, label: c.type ? `${c.name}  ${c.type.toLowerCase()}` : c.name }))]} />
  );
}

function Chips({ value, columns, onChange }: { value: string[]; columns: Col[]; onChange: (v: string[]) => void }) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {columns.map((c) => {
        const on = value.includes(c.name);
        return (
          <button key={c.name} type="button" aria-pressed={on} onClick={() => onChange(on ? value.filter((v) => v !== c.name) : [...value, c.name])}
            className={cx("cursor-pointer rounded-md border px-2 py-0.5 text-xs", on ? "border-[var(--accent-line)] bg-[var(--accent-bg)] text-[var(--accent-text)]" : "border-[var(--control-border)] text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]")}>{c.name}</button>
        );
      })}
      {columns.length === 0 && <span className="text-xs text-[var(--muted)]">Connect an input to see its columns.</span>}
    </div>
  );
}

function RowButton({ label, onClick, disabled }: { label: "Remove" | "Move up" | "Move down"; onClick: () => void; disabled?: boolean }) {
  const icon = label === "Remove" ? <X /> : label === "Move up" ? <ArrowUp /> : <ArrowDown />;
  return <IconButton size="sm" label={label} icon={icon} disabled={disabled} onClick={onClick} className="shrink-0 self-center" />;
}

function AddLink({ onClick, children }: { onClick: () => void; children: ReactNode }) {
  return <Button size="sm" variant="ghost" icon={<Plus />} onClick={onClick} className="-ml-2 text-[var(--accent-text)]">{children}</Button>;
}

type EditorProps = { cfg: Cfg; set: (p: Cfg) => void; inputs: NodeAnalysis["inputs"]; out: Col[] };
const list = <T,>(v: unknown): T[] => (Array.isArray(v) ? (v as T[]) : []);
const str = (v: unknown): string => (typeof v === "string" ? v : "");
const update = <T,>(arr: T[], i: number, p: Partial<T>) => arr.map((x, j) => (j === i ? { ...x, ...p } : x));

// ---------- per type editors ----------

function SourceEditor({ cfg, set, engine }: EditorProps & { engine: string }) {
  const [tables, setTables] = useState<{ schema: string; name: string; type: string }[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    api<{ tables: { schema: string; name: string; type: string }[] }>(`/api/prep/tables?engine=${engine}`)
      .then((d) => alive && setTables(d.tables)).catch((e: Error) => alive && setError(e.message));
    return () => { alive = false; };
  }, [engine]);
  const value = cfg.table ? `${cfg.schema}.${cfg.table}` : "";
  return (
    <div>
      <Label>Table</Label>
      {error ? <p className="text-xs text-[var(--err)]">{error}</p> : tables === null ? <div className="flex items-center gap-2 text-[var(--muted)]"><Spinner />Loading tables</div> : (
        <Select className="w-full" value={value} onChange={(v) => { const [s, ...t] = v.split("."); set({ schema: s ?? "", table: t.join(".") }); }}
          options={[{ value: "", label: "Choose a table" }, ...(value && !tables.some((t) => `${t.schema}.${t.name}` === value) ? [{ value, label: `${value} (missing)` }] : []),
            ...tables.map((t) => ({ value: `${t.schema}.${t.name}`, label: `${t.schema}.${t.name}${t.type === "VIEW" ? " (view)" : ""}` }))]} />
      )}
    </div>
  );
}

const FILTER_OPS = [["=", "equals"], ["!=", "not equal"], [">", "greater than"], [">=", "at least"], ["<", "less than"], ["<=", "at most"], ["contains", "contains"], ["starts_with", "starts with"],
  ["ends_with", "ends with"], ["in", "is one of"], ["is_null", "is null"], ["is_not_null", "is not null"], ["custom", "SQL expression"]];

function FilterEditor({ cfg, set, inputs }: EditorProps) {
  const cols = inputs[0]?.columns ?? [];
  const conds = list<{ column: string; op: string; value: string }>(cfg.conditions);
  return (
    <div className="space-y-3">
      <div>
        <Label>Keep rows that match</Label>
        <Select className="w-full" value={str(cfg.combinator) || "and"} onChange={(v) => set({ combinator: v })} options={[{ value: "and", label: "All conditions" }, { value: "or", label: "Any condition" }]} />
      </div>
      {conds.map((c, i) => (
        <div key={i} className="space-y-1.5 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-2">
          <div className="flex items-center gap-1">
            {c.op !== "custom" ? <ColumnSelect value={c.column} columns={cols} onChange={(v) => set({ conditions: update(conds, i, { column: v }) })} /> : <span className="flex-1 text-xs text-[var(--muted)]">Condition {i + 1}</span>}
            <RowButton label="Remove" onClick={() => set({ conditions: conds.filter((_, j) => j !== i) })} />
          </div>
          <Select className="w-full" value={c.op} onChange={(v) => set({ conditions: update(conds, i, { op: v }) })} options={FILTER_OPS.map(([value, label]) => ({ value, label }))} />
          {c.op !== "is_null" && c.op !== "is_not_null" && (
            <Input aria-label="Value" wrapperClassName="w-full" value={c.value} onChange={(e) => set({ conditions: update(conds, i, { value: e.target.value }) })}
              placeholder={c.op === "custom" ? "amount > 10 AND status <> 'void'" : c.op === "in" ? "a, b, c" : "Value"} />
          )}
        </div>
      ))}
      <AddLink onClick={() => set({ conditions: [...conds, { column: "", op: "=", value: "" }] })}>Add condition</AddLink>
    </div>
  );
}

type SelEntry = { name: string; alias: string; keep: boolean };

function SelectEditor({ cfg, set, inputs }: EditorProps) {
  const cols = inputs[0]?.columns ?? [];
  const saved = list<SelEntry>(cfg.columns);
  const have = new Set(cols.map((c) => c.name));
  const entries: SelEntry[] = [...saved.filter((s) => have.has(s.name)), ...cols.filter((c) => !saved.some((s) => s.name === c.name)).map((c) => ({ name: c.name, alias: "", keep: true }))];
  const stale = saved.filter((s) => !have.has(s.name));
  const write = (next: SelEntry[]) => set({ columns: next });
  const move = (i: number, d: number) => { const n = [...entries]; [n[i], n[i + d]] = [n[i + d], n[i]]; write(n); };
  return (
    <div className="space-y-2">
      <Label hint="Untick to drop a column">Columns</Label>
      {cols.length === 0 && <p className="text-xs text-[var(--muted)]">Connect an input to see its columns.</p>}
      {entries.map((e, i) => (
        <div key={e.name} className="flex items-center gap-1.5">
          <Check checked={e.keep} onChange={(keep) => write(update(entries, i, { keep }))}><span className="sr-only">Keep {e.name}</span></Check>
          <span className="mono w-24 shrink-0 truncate text-xs" title={e.name}>{e.name}</span>
          <Input aria-label={`Rename ${e.name}`} wrapperClassName="min-w-0 flex-1" placeholder="Rename" value={e.alias} onChange={(ev) => write(update(entries, i, { alias: ev.target.value }))} />
          <RowButton label="Move up" disabled={i === 0} onClick={() => move(i, -1)} />
          <RowButton label="Move down" disabled={i === entries.length - 1} onClick={() => move(i, 1)} />
        </div>
      ))}
      {stale.length > 0 && (
        <div className="rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] p-2 text-xs">
          Gone from the input: {stale.map((s) => s.name).join(", ")}.
          <Button size="sm" variant="ghost" className="ml-2" onClick={() => write(entries)}>Remove them</Button>
        </div>
      )}
      {saved.length === 0 && entries.length > 0 && <Button onClick={() => write(entries)}>Customize columns</Button>}
    </div>
  );
}

function DeriveEditor({ cfg, set, inputs }: EditorProps) {
  const cols = inputs[0]?.columns ?? [];
  const defs = list<{ name: string; expression: string }>(cfg.columns);
  return (
    <div className="space-y-3">
      {defs.map((d, i) => (
        <div key={i} className="space-y-1.5 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-2">
          <div className="flex gap-1">
            <Input aria-label="New column name" wrapperClassName="w-full" placeholder="New column name" value={d.name} onChange={(e) => set({ columns: update(defs, i, { name: e.target.value }) })} />
            <RowButton label="Remove" onClick={() => set({ columns: defs.filter((_, j) => j !== i) })} />
          </div>
          <TextArea aria-label="Expression" rows={3} className="mono" placeholder="amount * 1.2" value={d.expression} onChange={(e) => set({ columns: update(defs, i, { expression: e.target.value }) })} />
          <div className="flex flex-wrap gap-1">
            {cols.slice(0, 24).map((c) => (
              <button key={c.name} type="button" title="Insert column" onClick={() => set({ columns: update(defs, i, { expression: `${d.expression}${d.expression && !d.expression.endsWith(" ") ? " " : ""}"${c.name}"` }) })}
                className="cursor-pointer rounded border border-[var(--control-border)] px-1.5 py-0.5 text-[11px] text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]">{c.name}</button>
            ))}
          </div>
        </div>
      ))}
      <AddLink onClick={() => set({ columns: [...defs, { name: "", expression: "" }] })}>Add column</AddLink>
      <p className="text-xs text-[var(--muted)]">Any SQL expression of the input columns, written for the flow&apos;s engine. A name that already exists replaces that column.</p>
    </div>
  );
}

const JOIN_TYPES = [["inner", "Inner: only matching rows"], ["left", "Left: all rows of the left input"], ["right", "Right: all rows of the right input"], ["full", "Full: all rows of both"], ["cross", "Cross: every pair"]];
const COMPARE_OPS = ["=", "!=", "<", "<=", ">", ">="];

function JoinEditor({ cfg, set, inputs }: EditorProps) {
  const [l, r] = [inputs[0]?.columns ?? [], inputs[1]?.columns ?? []];
  const conds = list<{ left: string; op: string; right: string }>(cfg.conditions);
  return (
    <div className="space-y-3">
      <div>
        <Label>Join type</Label>
        <Select className="w-full" value={str(cfg.type) || "inner"} onChange={(v) => set({ type: v })} options={JOIN_TYPES.map(([value, label]) => ({ value, label }))} />
      </div>
      {cfg.type !== "cross" && (
        <div className="space-y-2">
          <Label hint={`${inputs[0]?.label ?? "left"} on the left, ${inputs[1]?.label ?? "right"} on the right`}>Match when</Label>
          {conds.map((c, i) => (
            <div key={i} className="space-y-1 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-2">
              <div className="flex gap-1"><ColumnSelect value={c.left} columns={l} onChange={(v) => set({ conditions: update(conds, i, { left: v }) })} empty="Left column" /><RowButton label="Remove" onClick={() => set({ conditions: conds.filter((_, j) => j !== i) })} /></div>
              <Select className="w-full" value={c.op} onChange={(v) => set({ conditions: update(conds, i, { op: v }) })} options={COMPARE_OPS.map((o) => ({ value: o, label: o }))} />
              <ColumnSelect value={c.right} columns={r} onChange={(v) => set({ conditions: update(conds, i, { right: v }) })} empty="Right column" />
            </div>
          ))}
          <AddLink onClick={() => set({ conditions: [...conds, { left: "", op: "=", right: "" }] })}>Add condition</AddLink>
        </div>
      )}
      <div>
        <Label hint="added to right columns whose name is taken">Suffix</Label>
        <Input aria-label="Suffix" wrapperClassName="w-full" value={str(cfg.right_suffix)} onChange={(e) => set({ right_suffix: e.target.value })} />
      </div>
    </div>
  );
}

const AGGS = [["count", "Count"], ["count_distinct", "Count distinct"], ["sum", "Sum"], ["avg", "Average"], ["min", "Minimum"], ["max", "Maximum"]];

function AggregateEditor({ cfg, set, inputs }: EditorProps) {
  const cols = inputs[0]?.columns ?? [];
  const aggs = list<{ func: string; column: string; alias: string }>(cfg.aggregations);
  return (
    <div className="space-y-3">
      <div><Label>Group by</Label><Chips value={list<string>(cfg.group_by)} columns={cols} onChange={(v) => set({ group_by: v })} /></div>
      <div className="space-y-2">
        <Label>Aggregations</Label>
        {aggs.map((a, i) => (
          <div key={i} className="space-y-1 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-2">
            <div className="flex gap-1">
              <Select className="w-full" value={a.func} onChange={(v) => set({ aggregations: update(aggs, i, { func: v }) })} options={AGGS.map(([value, label]) => ({ value, label }))} />
              <RowButton label="Remove" onClick={() => set({ aggregations: aggs.filter((_, j) => j !== i) })} />
            </div>
            <ColumnSelect value={a.column} columns={cols} empty={a.func === "count" ? "All rows" : "Choose a column"} onChange={(v) => set({ aggregations: update(aggs, i, { column: v }) })} />
            <Input aria-label="Output name" wrapperClassName="w-full" placeholder="Output name (optional)" value={a.alias} onChange={(e) => set({ aggregations: update(aggs, i, { alias: e.target.value }) })} />
          </div>
        ))}
        <AddLink onClick={() => set({ aggregations: [...aggs, { func: "sum", column: "", alias: "" }] })}>Add aggregation</AddLink>
      </div>
    </div>
  );
}

function SortEditor({ cfg, set, inputs }: EditorProps) {
  const cols = inputs[0]?.columns ?? [];
  const orders = list<{ column: string; direction: string }>(cfg.orders);
  return (
    <div className="space-y-2">
      {orders.map((o, i) => (
        <div key={i} className="flex items-center gap-1">
          <ColumnSelect value={o.column} columns={cols} onChange={(v) => set({ orders: update(orders, i, { column: v }) })} />
          <Select className="w-28 shrink-0" value={o.direction} onChange={(v) => set({ orders: update(orders, i, { direction: v }) })} options={[{ value: "asc", label: "Ascending" }, { value: "desc", label: "Descending" }]} />
          <RowButton label="Remove" onClick={() => set({ orders: orders.filter((_, j) => j !== i) })} />
        </div>
      ))}
      <AddLink onClick={() => set({ orders: [...orders, { column: "", direction: "asc" }] })}>Add sort column</AddLink>
    </div>
  );
}

function LimitEditor({ cfg, set }: EditorProps) {
  return (
    <div>
      <Label>Rows to keep</Label>
      <Input aria-label="Rows to keep" wrapperClassName="w-full" type="number" min={0} value={typeof cfg.count === "number" || typeof cfg.count === "string" ? String(cfg.count) : ""} onChange={(e) => set({ count: e.target.value === "" ? "" : Number(e.target.value) })} />
    </div>
  );
}

function UnionEditor({ cfg, set, inputs }: EditorProps) {
  return (
    <div className="space-y-3">
      <div>
        <Label>Inputs</Label>
        {inputs.length < 2 ? <p className="text-xs text-[var(--muted)]">Connect at least two nodes to this one.</p> : <ul className="text-[13px]">{inputs.map((i) => <li key={i.node_id}>{i.label}, {i.columns.length} columns</li>)}</ul>}
      </div>
      <div><Label>Match columns by</Label><Select className="w-full" value={str(cfg.by) || "position"} onChange={(v) => set({ by: v })} options={[{ value: "position", label: "Position" }, { value: "name", label: "Name (missing columns become null)" }]} /></div>
      <div><Label>Duplicates</Label><Select className="w-full" value={str(cfg.mode) || "all"} onChange={(v) => set({ mode: v })} options={[{ value: "all", label: "Keep all rows" }, { value: "distinct", label: "Remove duplicate rows" }]} /></div>
    </div>
  );
}

function DedupeEditor({ cfg, set, inputs }: EditorProps) {
  const cols = inputs[0]?.columns ?? [];
  const keys = list<string>(cfg.columns);
  return (
    <div className="space-y-3">
      <div><Label hint="none selected: compare whole rows">Duplicates are rows with the same</Label><Chips value={keys} columns={cols} onChange={(v) => set({ columns: v })} /></div>
      {keys.length > 0 && (
        <div>
          <Label>Keep the row with the</Label>
          <div className="flex gap-1">
            <Select className="w-28 shrink-0" value={str(cfg.order_dir) || "asc"} onChange={(v) => set({ order_dir: v })} options={[{ value: "asc", label: "lowest" }, { value: "desc", label: "highest" }]} />
            <ColumnSelect value={str(cfg.order_by)} columns={cols} empty={`${keys[0]} (default)`} onChange={(v) => set({ order_by: v })} />
          </div>
        </div>
      )}
    </div>
  );
}

function PivotEditor({ cfg, set, inputs, graph, engine, nodeId }: EditorProps & { graph: Graph; engine: string; nodeId: string }) {
  const cols = inputs[0]?.columns ?? [];
  const values = list<string>(cfg.values);
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState<string[]>([]);
  async function load() {
    if (!inputs[0] || !cfg.pivot_column) return;
    setBusy(true);
    try {
      const r = await api<{ values: string[]; truncated: boolean }>("/api/prep/distinct", { method: "POST", body: JSON.stringify({ engine, graph, node_id: inputs[0].node_id, column: cfg.pivot_column }) });
      setLoaded(r.values);
      if (r.truncated) toast.info("More than 50 distinct values. Showing the first 50.");
    } catch (e) { toast.error(e); }
    finally { setBusy(false); }
  }
  const group = Array.isArray(cfg.group_by) ? (cfg.group_by as string[]) : null;
  const choices = [...new Set([...loaded, ...values])];
  return (
    <div className="space-y-3" data-node={nodeId}>
      <div><Label>Column whose values become columns</Label><ColumnSelect value={str(cfg.pivot_column)} columns={cols} onChange={(v) => { set({ pivot_column: v, values: [] }); setLoaded([]); }} /></div>
      <div className="grid grid-cols-2 gap-2">
        <div><Label>Aggregate</Label><Select className="w-full" value={str(cfg.func) || "sum"} onChange={(v) => set({ func: v })} options={["sum", "avg", "min", "max", "count"].map((f) => ({ value: f, label: f }))} /></div>
        <div><Label>Of column</Label><ColumnSelect value={str(cfg.value_column)} columns={cols} empty={cfg.func === "count" ? "All rows" : "Choose"} onChange={(v) => set({ value_column: v })} /></div>
      </div>
      <div>
        <Label hint="default: every other column">Group by</Label>
        <Chips value={group ?? cols.map((c) => c.name).filter((n) => n !== cfg.pivot_column && n !== cfg.value_column)} columns={cols} onChange={(v) => set({ group_by: v })} />
        {group && <Button size="sm" variant="ghost" className="mt-1" onClick={() => set({ group_by: null })}>Use the default</Button>}
      </div>
      <div>
        <Label>Values</Label>
        <div className="mb-1.5"><Button disabled={!cfg.pivot_column || !inputs[0]} loading={busy} onClick={load}>Load values</Button></div>
        <div className="flex flex-wrap gap-1.5">
          {choices.map((v) => {
            const on = values.includes(v);
            return <button key={v} type="button" aria-pressed={on} onClick={() => set({ values: on ? values.filter((x) => x !== v) : [...values, v] })}
              className={cx("cursor-pointer rounded-md border px-2 py-0.5 text-xs", on ? "border-[var(--accent-line)] bg-[var(--accent-bg)] text-[var(--accent-text)]" : "border-[var(--control-border)] text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]")}>{v}</button>;
          })}
        </div>
      </div>
    </div>
  );
}

function OutputEditor({ cfg, set }: EditorProps) {
  const bad = (v: unknown) => typeof v === "string" && v !== "" && !IDENT.test(v);
  return (
    <div className="space-y-3">
      <div>
        <Label hint="letters, digits and underscores">Schema</Label>
        <Input aria-label="Schema" invalid={bad(cfg.schema)} wrapperClassName="w-full" maxLength={63} value={str(cfg.schema)} onChange={(e) => set({ schema: e.target.value.trim() })} />
      </div>
      <div>
        <Label hint="also the dbt model name">Name</Label>
        <Input aria-label="Name" invalid={bad(cfg.table)} wrapperClassName="w-full" maxLength={63} value={str(cfg.table)} onChange={(e) => set({ table: e.target.value.trim() })} placeholder="customer_totals" />
        {bad(cfg.table) && <p className="mt-1 text-[12px] text-[var(--err)]">Start with a letter or underscore; use only letters, digits and underscores.</p>}
      </div>
      <div><Label>Create as</Label><Select className="w-full" value={str(cfg.materialization) || "table"} onChange={(v) => set({ materialization: v })} options={[{ value: "table", label: "Table" }, { value: "view", label: "View" }]} /></div>
    </div>
  );
}

// ---------- panel ----------

export default function ConfigPanel({ node, analysis, graph, engine, onConfig, onLabel, onDelete, children }: {
  node: PNode; analysis: NodeAnalysis | undefined; graph: Graph; engine: string; onConfig: (id: string, patch: Cfg) => void; onLabel: (id: string, label: string) => void; onDelete: (id: string) => void; children?: ReactNode;
}) {
  const def = DEF[node.type];
  const Icon = def.icon;
  const props: EditorProps = { cfg: node.config, set: (p) => onConfig(node.id, p), inputs: analysis?.inputs ?? [], out: analysis?.columns ?? [] };
  return (
    <>
      <div className="flex items-center gap-2.5 border-b border-[var(--divider)] px-4 py-3">
        <IconTile icon={<Icon />} hue={def.hue} size="md" glow />
        <div className="min-w-0 flex-1">
          <div className="text-[12px] leading-4 text-[var(--muted)]">{def.label}</div>
          <input aria-label="Step name" maxLength={80} className="w-full rounded border border-transparent bg-transparent px-1 text-[14px] font-semibold leading-5 outline-none hover:border-[var(--control-border)] focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--ring)]" value={node.label} onChange={(e) => onLabel(node.id, e.target.value)} />
        </div>
        <IconButton label="Delete step" icon={<Trash2 />} onClick={() => onDelete(node.id)} />
      </div>
      <div className="min-h-0 flex-1 space-y-4 overflow-auto px-4 py-4">
        {analysis?.error && <ErrorBox key={analysis.error} message={analysis.error} />}
        {node.type === "source" && <SourceEditor {...props} engine={engine} />}
        {node.type === "filter" && <FilterEditor {...props} />}
        {node.type === "select" && <SelectEditor {...props} />}
        {node.type === "derive" && <DeriveEditor {...props} />}
        {node.type === "join" && <JoinEditor {...props} />}
        {node.type === "union" && <UnionEditor {...props} />}
        {node.type === "aggregate" && <AggregateEditor {...props} />}
        {node.type === "pivot" && <PivotEditor {...props} graph={graph} engine={engine} nodeId={node.id} />}
        {node.type === "sort" && <SortEditor {...props} />}
        {node.type === "limit" && <LimitEditor {...props} />}
        {node.type === "dedupe" && <DedupeEditor {...props} />}
        {node.type === "output" && <OutputEditor {...props} />}
        {children}
      </div>
    </>
  );
}
