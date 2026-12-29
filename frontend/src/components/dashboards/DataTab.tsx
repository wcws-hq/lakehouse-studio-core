// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { Check, CircleAlert, Copy, Database, LayoutList, MoreVertical, Pencil, Play, Plus, Square, Table2, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Dialog, EmptyState, Field, IconButton, IconTile, Input, Menu, Select, Spinner, Table, Tabs, cx } from "@/components/shell";
import ResultTable from "@/components/workspace/ResultTable";
import { errorMessage } from "@/components/workspace/ui";
import { VyxIcon } from "@/components/ai/vyx/VyxIcon";
import { useCatalog } from "@/components/sql/useCatalog";
import { AI_NAME } from "@/lib/brand";
import DatasetSql from "./DatasetSql";
import { sqlParamNames } from "./normalize";
import { KindIcon, columnKinds } from "./panel/ui";
import type { DataState, Dataset, DatasetParam, ParamType } from "./types";

const ENGINE = "duckdb";
const PARAM_TYPES: { value: ParamType; label: string }[] = [
  { value: "string", label: "Text" }, { value: "number", label: "Number" }, { value: "date", label: "Date" }, { value: "datetime", label: "Date and time" }, { value: "boolean", label: "Boolean" },
];

function ParamDialog({ initial, taken, onSave, onClose, onDelete }: { initial: DatasetParam | null; taken: string[]; onSave: (p: DatasetParam) => void; onClose: () => void; onDelete?: () => void }) {
  const [p, setP] = useState<DatasetParam>(initial ?? { name: "", type: "string", default: "", multiple: false });
  const invalid = !/^[A-Za-z_][A-Za-z0-9_]*$/.test(p.name) ? "Use letters, digits and underscores, starting with a letter" : taken.includes(p.name) && p.name !== initial?.name ? "A parameter with this name already exists" : null;
  return (
    <Dialog title={initial ? "Edit parameter" : "Add parameter"} onClose={onClose} width={420}
      footer={<>
        {onDelete && <Button variant="danger" className="mr-auto" onClick={onDelete}>Delete</Button>}
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!!invalid} onClick={() => onSave(p)}>{initial ? "Save" : "Add"}</Button>
      </>}>
      <div className="flex flex-col gap-3">
        <Field label="Keyword" error={p.name ? invalid : undefined} hint="Reference it in SQL as :keyword"><Input value={p.name} onChange={(e) => setP({ ...p, name: e.target.value })} invalid={!!p.name && !!invalid} className="mono" /></Field>
        <div className="flex flex-col gap-1"><span className="font-semibold">Type</span><Select value={p.type} onChange={(type) => setP({ ...p, type })} options={PARAM_TYPES} className="w-full" /></div>
        <Field label="Default value" hint={p.multiple ? "Comma separated values" : "Used when no filter sets the parameter"}>
          <Input value={p.multiple ? (() => { try { return (JSON.parse(p.default || "[]") as string[]).join(", "); } catch { return p.default; } })() : p.default}
            type={p.type === "date" && !p.multiple ? "date" : "text"}
            onChange={(e) => setP({ ...p, default: p.multiple ? JSON.stringify(e.target.value.split(",").map((s) => s.trim()).filter(Boolean)) : e.target.value })} />
        </Field>
        <label className="flex items-center gap-2"><input type="checkbox" checked={p.multiple} onChange={(e) => setP({ ...p, multiple: e.target.checked, default: "" })} className="size-4 accent-[var(--accent)]" />Allow multiple values (use IN (:keyword))</label>
      </div>
    </Dialog>
  );
}

function AddDataDialog({ onPick, onClose }: { onPick: (schema: string, table: string) => void; onClose: () => void }) {
  const cat = useCatalog(ENGINE, "");
  const [q, setQ] = useState("");
  const rows = Object.entries(cat.tables).flatMap(([schema, ts]) => ts.map((t) => ({ schema, name: t.name, type: t.type }))).filter((r) => `${r.schema}.${r.name}`.toLowerCase().includes(q.toLowerCase()));
  return (
    <Dialog title="Add data" onClose={onClose} width={520} description="Pick a table or view. A dataset selecting all of its rows is created.">
      <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search tables" wrapperClassName="mb-2 w-full" />
      <div className="max-h-[320px] overflow-auto rounded border border-[var(--divider)]">
        {cat.loading && <div className="flex justify-center p-6"><Spinner size={20} /></div>}
        {cat.error && <div className="p-3 text-[var(--err)]">{cat.error}</div>}
        {rows.map((r) => (
          <button key={`${r.schema}.${r.name}`} type="button" onClick={() => onPick(r.schema, r.name)} className="flex h-8 w-full items-center gap-2 px-3 text-left hover:bg-[var(--hover)]">
            <Table2 size={14} className="shrink-0 text-[var(--muted)]" /><span className="truncate">{r.schema}.{r.name}</span><span className="ml-auto text-[12px] text-[var(--muted)]">{r.type}</span>
          </button>
        ))}
        {!cat.loading && !cat.error && rows.length === 0 && <div className="p-3 text-[var(--muted)]">No tables match.</div>}
      </div>
    </Dialog>
  );
}

function GenerateBar({ ds, onSql, onClose }: { ds: Dataset; onSql: (sql: string) => void; onClose: () => void }) {
  const [prompt, setPrompt] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const go = async () => {
    if (!prompt.trim() || busy) return;
    setBusy(true); setError(null); setNote(null);
    try {
      const r = await api<{ sql: string | null; explanation: string; valid: boolean; error: string | null }>("/api/ai/generate-sql", { method: "POST", body: JSON.stringify({ prompt, engine: ENGINE, schema_name: ds.schema || null, current_sql: ds.sql }), quiet: true });
      if (r.sql) { onSql(r.sql); setNote(r.valid ? r.explanation : `${r.explanation} (the query did not validate: ${r.error ?? "unknown error"})`); }
      else setError(r.error ?? "No SQL was generated");
    } catch (e) { setError(errorMessage(e)); } finally { setBusy(false); }
  };
  return (
    <div className="flex flex-col gap-1 border-b border-[var(--divider)] px-4 py-2">
      <div className="flex items-center gap-2">
        <Input autoFocus value={prompt} onChange={(e) => setPrompt(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") go(); if (e.key === "Escape") onClose(); }} placeholder="Describe the data this dataset should return"
          aria-label={`Describe the dataset for ${AI_NAME}`} leading={<VyxIcon className="text-[var(--accent-text)]" />} wrapperClassName="min-w-0 flex-1" />
        <Button variant="primary" loading={busy} onClick={go}>Generate</Button>
        <Button variant="ghost" onClick={onClose}>Close</Button>
      </div>
      {error && <div className="text-[12px] text-[var(--err)]">{error}</div>}
      {note && <div className="text-[12px] text-[var(--muted)]">{note}</div>}
    </div>
  );
}

function DatasetPane({ ds, state, ranAt, onPatch, onRun, onCancel }: {
  ds: Dataset; state: DataState | undefined; ranAt: number | undefined; onPatch: (p: Partial<Dataset>) => void; onRun: () => void; onCancel: () => void;
}) {
  const cat = useCatalog(ENGINE, ds.schema);
  const [tab, setTab] = useState<"result" | "schema">("result");
  const [param, setParam] = useState<{ index: number | null } | null>(null);
  const [gen, setGen] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const t = window.setInterval(() => setNow(Date.now()), 15000); return () => window.clearInterval(t); }, []);
  const catalogs = [...new Set(cat.schemaRows.map((r) => r.catalog))];
  const schemas = cat.schemaRows.filter((r) => !ds.catalog || r.catalog === ds.catalog).map((r) => r.schema);
  const data = state?.status === "ok" ? state.data : null;
  const kinds = useMemo(() => columnKinds(data), [data]);
  const running = state?.status === "loading";
  const ago = ranAt ? (now - ranAt < 45000 ? "just now" : `${Math.round((now - ranAt) / 60000)} min ago`) : null;

  return (
    <div className="flex h-full min-w-0 flex-1 flex-col rounded-lg border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]">
      <div className="flex shrink-0 items-center gap-3 px-4 py-3">
        {running ? <Button variant="default" icon={<Square />} onClick={onCancel}>Cancel</Button> : <Button variant="primary" icon={<Play />} disabled={!ds.sql.trim()} onClick={onRun}>Run</Button>}
        {ago && <span className="text-[var(--muted)]">{ago}</span>}
        <Select value={ds.catalog} onChange={(catalog) => onPatch({ catalog, schema: "" })} placeholder="Default catalog" className="w-[190px]" prefix={<Database size={14} className="text-[var(--accent-text)]" />}
          options={[{ value: "", label: "Default catalog" }, ...catalogs.map((c) => ({ value: c, label: c }))]} aria-label="Default catalog" />
        <Select value={ds.schema} onChange={(schema) => onPatch({ schema })} placeholder="Default schema" className="w-[190px]" prefix={<Database size={14} className="text-[var(--accent-text)]" />}
          options={[{ value: "", label: "Default schema" }, ...[...new Set(schemas)].map((s) => ({ value: s, label: s }))]} aria-label="Default schema" />
        <Button variant="ghost" className="ml-auto text-[var(--accent-text)]" icon={<VyxIcon />} onClick={() => setGen((g) => !g)}>Ask {AI_NAME}</Button>
      </div>
      {gen && <GenerateBar ds={ds} onSql={(sql) => onPatch({ sql })} onClose={() => setGen(false)} />}
      <div className="min-h-[120px] flex-[0_0_260px] border-y border-[var(--divider)] bg-[var(--surface-1)]">
        <DatasetSql id={ds.id} value={ds.sql} onChange={(sql) => onPatch({ sql })} onRun={onRun} onGenerate={() => setGen(true)} catalog={cat.context} />
      </div>
      <div className="flex shrink-0 flex-wrap items-center gap-2 px-4 py-3">
        <Button icon={<Plus />} onClick={() => setParam({ index: null })}>Add parameter</Button>
        {ds.params.map((p, i) => (
          <button key={p.name} type="button" onClick={() => setParam({ index: i })} className="inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-md border border-[var(--accent-3-line)] bg-[var(--accent-3-bg)] px-2 hover:brightness-125">
            <span className="mono text-[12px] text-[var(--accent-3)]">:{p.name}</span><span className="text-[var(--muted)]">{p.type}{p.multiple ? " (multiple)" : ""}</span><Pencil size={12} className="text-[var(--muted)]" />
          </button>
        ))}
      </div>
      <div className="flex min-h-0 flex-1 flex-col border-t border-[var(--divider)]">
        <Tabs tabs={[{ value: "result", label: "Result table" }, { value: "schema", label: "Schema" }]} value={tab} onChange={setTab} className="px-3 pt-2" />
        <div className="min-h-0 flex-1 overflow-auto p-3">
          {!state && <EmptyState compact title="Run a query to show the results" />}
          {state?.status === "loading" && <div className="flex items-center justify-center gap-2 py-10 text-[var(--muted)]"><Spinner size={18} />Executing</div>}
          {state?.status === "error" && <div className="flex gap-2 rounded border border-[var(--err)] bg-[var(--err-bg)] p-3 text-[var(--err)]"><CircleAlert size={16} className="mt-0.5 shrink-0" /><pre className="mono whitespace-pre-wrap text-[12px]">{state.message}</pre></div>}
          {data && tab === "result" && <ResultTable columns={data.columns} rows={data.rows} truncated={data.truncated} maxHeight="100%" />}
          {data && tab === "schema" && (
            <Table density="dense" rowKey={(c) => c} rows={data.columns} columns={[
              { key: "field", header: "Field", cell: (c) => <span className="inline-flex items-center gap-2"><KindIcon kind={kinds[c]} />{c}</span> },
              { key: "type", header: "Type", cell: (c) => <span className="text-[var(--muted)]">{kinds[c]}</span>, width: "30%" },
            ]} />
          )}
        </div>
      </div>
      {param && (
        <ParamDialog initial={param.index === null ? null : ds.params[param.index]} taken={ds.params.map((p) => p.name)} onClose={() => setParam(null)}
          onSave={(p) => { onPatch({ params: param.index === null ? [...ds.params, p] : ds.params.map((q, i) => (i === param.index ? p : q)) }); setParam(null); }}
          onDelete={param.index === null ? undefined : () => { onPatch({ params: ds.params.filter((_, i) => i !== param.index) }); setParam(null); }} />
      )}
    </div>
  );
}

/** The Data tab: list of datasets on the left, SQL editor, parameters and results on the right. */
export default function DataTab({ datasets, states, ranAt, selectedId, onSelect, onChange, onRun, onCancel, onAddTable }: {
  datasets: Dataset[];
  states: Record<string, DataState>;
  ranAt: Record<string, number>;
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  onChange: (next: Dataset[], coalesce?: string) => void;
  onRun: (id: string) => void;
  onCancel: (id: string) => void;
  onAddTable: (schema: string, table: string) => void;
}) {
  const [adding, setAdding] = useState(false);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [pane, setPane] = useState<"datasets" | "catalog">("datasets");
  const [confirmDelete, setConfirmDelete] = useState<Dataset | null>(null);
  const selected = datasets.find((d) => d.id === selectedId) ?? datasets[0] ?? null;
  const renameRef = useRef<HTMLInputElement>(null);
  useEffect(() => { if (renaming) renameRef.current?.select(); }, [renaming]);

  const patch = (id: string, p: Partial<Dataset>, coalesce?: string) => onChange(datasets.map((d) => (d.id === id ? { ...d, ...p } : d)), coalesce);
  const add = () => {
    const d: Dataset = { id: crypto.randomUUID().slice(0, 8), name: "Untitled dataset", sql: "", catalog: "", schema: "", params: [] };
    onChange([...datasets, d]);
    onSelect(d.id);
  };
  const run = (d: Dataset) => {
    const missing = sqlParamNames(d.sql).filter((n) => !d.params.some((p) => p.name === n));
    if (missing.length) patch(d.id, { params: [...d.params, ...missing.map((name) => ({ name, type: "string" as const, default: "", multiple: false }))] });
    onRun(d.id);
  };
  const statusIcon = (d: Dataset) => {
    const s = states[d.id];
    if (s?.status === "loading") return <Spinner size={13} />;
    if (s?.status === "error") return <CircleAlert size={14} className="text-[var(--err)]" />;
    if (s?.status === "ok") return <Check size={14} className="text-[var(--ok)]" />;
    return null;
  };
  const cat = useCatalog(ENGINE, "");

  return (
    <div className="flex h-full min-h-0 gap-2 px-4 pb-1 pt-2">
      <div className="flex w-8 shrink-0 flex-col gap-1 pt-1">
        <IconButton label="Datasets" icon={<LayoutList />} active={pane === "datasets"} onClick={() => setPane("datasets")} />
        <IconButton label="Catalog" icon={<Database />} active={pane === "catalog"} onClick={() => setPane("catalog")} />
      </div>
      <div className="flex w-[240px] shrink-0 flex-col overflow-auto">
        {pane === "datasets" ? (
          <>
            <h3 className="px-2 pb-2 pt-1 text-[13px] font-semibold">Datasets</h3>
            {datasets.map((d) => (
              <div key={d.id} onClick={() => onSelect(d.id)}
                className={cx("group flex h-9 cursor-pointer items-center gap-2 rounded-md px-2", selected?.id === d.id ? "bg-[var(--selected)] shadow-[inset_2px_0_0_var(--accent)]" : "hover:bg-[var(--hover)]")}>
                <IconTile icon={<Table2 />} hue="cyan" size="xs" />
                {renaming === d.id ? (
                  <input ref={renameRef} value={d.name} aria-label="Dataset name" onChange={(e) => patch(d.id, { name: e.target.value }, `name-${d.id}`)} onBlur={() => { if (!d.name.trim()) patch(d.id, { name: "Untitled dataset" }); setRenaming(null); }}
                    onKeyDown={(e) => { if (e.key === "Enter" || e.key === "Escape") e.currentTarget.blur(); }} className="h-6 min-w-0 flex-1 rounded border border-[var(--accent)] bg-transparent px-1 outline-none" />
                ) : <span className="min-w-0 flex-1 truncate font-semibold" onDoubleClick={() => setRenaming(d.id)}>{d.name}</span>}
                {statusIcon(d)}
                <span onClick={(e) => e.stopPropagation()} className="opacity-0 focus-within:opacity-100 group-hover:opacity-100">
                  <Menu align="end" trigger={<IconButton label="Dataset actions" icon={<MoreVertical />} size="sm" tooltip={false} />} items={[
                    { label: "Rename", icon: <Pencil />, onSelect: () => setRenaming(d.id) },
                    { label: "Duplicate", icon: <Copy />, onSelect: () => { const c = { ...d, id: crypto.randomUUID().slice(0, 8), name: `${d.name} copy` }; onChange([...datasets, c]); onSelect(c.id); } },
                    { type: "separator" },
                    { label: "Delete", icon: <Trash2 />, danger: true, onSelect: () => setConfirmDelete(d) },
                  ]} />
                </span>
              </div>
            ))}
            <div className="mt-3 flex flex-col gap-2 border-t border-[var(--divider)] px-0 pt-3">
              <Button icon={<Plus />} className="justify-start" onClick={() => setAdding(true)}>Add data</Button>
              <Button icon={<Plus />} className="justify-start" onClick={add}>Add SQL dataset</Button>
            </div>
          </>
        ) : (
          <>
            <h3 className="px-2 pb-2 pt-1 text-[13px] font-semibold">Catalog</h3>
            {cat.loading && <div className="flex justify-center p-4"><Spinner /></div>}
            {Object.entries(cat.tables).map(([schema, ts]) => (
              <details key={schema} className="px-1">
                <summary className="flex h-8 cursor-pointer items-center gap-2 rounded px-1 hover:bg-[var(--hover)]"><Database size={14} className="text-[var(--muted)]" /><span className="truncate">{schema}</span></summary>
                {ts.map((t) => (
                  <button key={t.name} type="button" title="Add as dataset" onClick={() => onAddTable(schema, t.name)} className="flex h-8 w-full items-center gap-2 rounded pl-7 pr-1 text-left hover:bg-[var(--hover)]">
                    <Table2 size={14} className="shrink-0 text-[var(--muted)]" /><span className="truncate">{t.name}</span><Plus size={14} className="ml-auto shrink-0 text-[var(--muted)]" />
                  </button>
                ))}
              </details>
            ))}
          </>
        )}
      </div>
      {selected ? (
        <DatasetPane key={selected.id} ds={selected} state={states[selected.id]} ranAt={ranAt[selected.id]} onPatch={(p) => patch(selected.id, p, p.sql !== undefined ? `sql-${selected.id}` : undefined)}
          onRun={() => run(selected)} onCancel={() => onCancel(selected.id)} />
      ) : (
        <div className="flex h-full min-w-0 flex-1 items-center justify-center rounded-lg border border-[var(--line)] bg-[var(--panel)]">
          <EmptyState art="data" title="Add data to get going" description="Create a dataset for your dashboard by writing your own SQL query or selecting an existing table." />
        </div>
      )}
      {adding && <AddDataDialog onClose={() => setAdding(false)} onPick={(s, t) => { setAdding(false); onAddTable(s, t); }} />}
      {confirmDelete && (
        <Dialog title="Delete dataset" onClose={() => setConfirmDelete(null)} footer={<><Button onClick={() => setConfirmDelete(null)}>Cancel</Button><Button variant="danger" onClick={() => { onChange(datasets.filter((d) => d.id !== confirmDelete.id)); if (selectedId === confirmDelete.id) onSelect(null); setConfirmDelete(null); }}>Delete</Button></>}>
          <p>{confirmDelete.name} will be deleted. Widgets that use it lose their data source.</p>
        </Dialog>
      )}
    </div>
  );
}
