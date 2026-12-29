// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Check, ChevronRight, Database, Folder, RefreshCw, Search, Table2 } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Chip, Dialog, IconButton, IconTile, Input, Spinner, cx, toast } from "@/components/shell";
import { ErrorBanner } from "@/components/admin/ui";
import { tableKey } from "./types";

type TableRow = { schema: string; name: string; type: "TABLE" | "VIEW" };
type Kind = "all" | "TABLE" | "VIEW";

const ROW = "flex h-9 w-full cursor-pointer items-center gap-2.5 rounded-md px-2 text-left hover:bg-[var(--hover)]";

/**
 * Table picker: browse engine, then schema, then table, and tick the tables a space may query.
 * Tables of one engine only, because a space runs all of its SQL on a single engine.
 * With `lockedEngine` it opens inside that engine and `initial` tables start ticked (adding tables to an existing space).
 */
export default function ConnectDataDialog({ title = "Connect your data", intro, confirmLabel = "Create", lockedEngine, initial = [], onClose, onConfirm }:
  { title?: string; intro?: string; confirmLabel?: string; lockedEngine?: string; initial?: string[]; onClose: () => void; onConfirm: (engine: string, tables: [string, string][]) => Promise<void> }) {
  const [engines, setEngines] = useState<string[] | null>(null);
  const [engine, setEngine] = useState<string | null>(lockedEngine ?? null);
  const [schema, setSchema] = useState<string | null>(null);
  const [tables, setTables] = useState<TableRow[] | null>(null);
  const [selected, setSelected] = useState<string[]>(initial);
  const [search, setSearch] = useState("");
  const [kind, setKind] = useState<Kind>("all");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback((eng: string) => {
    setTables(null);
    setError(null);
    api<{ items: TableRow[] }>(`/api/vyx/tables?engine=${encodeURIComponent(eng)}`)
      .then((r) => setTables(r.items))
      .catch((e: Error) => { setTables([]); setError(e.message); });
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (lockedEngine) { load(lockedEngine); return; }
    api<{ engines: string[] }>("/api/catalog/engines").then((r) => setEngines(r.engines)).catch((e: Error) => setError(e.message));
  }, [lockedEngine, load]);

  function openEngine(name: string) {
    if (name !== engine) setSelected([]);
    setEngine(name);
    setSchema(null);
    setSearch("");
    load(name);
  }

  const schemas = useMemo(() => [...new Set((tables ?? []).filter((t) => kind === "all" || t.type === kind).map((t) => t.schema))].sort(), [tables, kind]);
  const q = search.trim().toLowerCase();
  const visible = useMemo(() => (tables ?? []).filter((t) => (kind === "all" || t.type === kind) && (q ? tableKey(t.schema, t.name).toLowerCase().includes(q) : schema !== null && t.schema === schema)), [tables, kind, q, schema]);

  function toggle(t: TableRow) {
    const k = tableKey(t.schema, t.name);
    setSelected((s) => (s.includes(k) ? s.filter((x) => x !== k) : [...s, k]));
  }

  const changed = selected.length !== initial.length || selected.some((k) => !initial.includes(k));

  async function confirm() {
    if (!engine) return;
    setBusy(true);
    const byKey = new Map((tables ?? []).map((t) => [tableKey(t.schema, t.name), t]));
    try {
      await onConfirm(engine, selected.map((k) => byKey.get(k)).filter((t): t is TableRow => !!t).map((t) => [t.schema, t.name] as [string, string]));
    } catch (e) { toast.error(e); setBusy(false); }
  }

  return (
    <Dialog title={title} width={640} onClose={onClose} className="h-[min(680px,76vh)]"
      description={intro ?? "Vyx spaces let you ask questions about your data in plain language. Pick the tables a space may query, then give it instructions and example queries to improve its answers."}
      footer={<>
        {selected.length > 0 && <span className="mr-auto self-center text-[var(--muted)]">{selected.length} table{selected.length === 1 ? "" : "s"} selected on {engine}</span>}
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={busy || selected.length === 0 || !changed} loading={busy} onClick={confirm}>{confirmLabel}</Button>
      </>}>
      {error && <ErrorBanner>{error}</ErrorBanner>}
      <div className="flex items-center gap-2">
        <Input leading={<Search />} value={search} onChange={(e) => setSearch(e.target.value)} placeholder={engine ? "Search tables" : "Open an engine to search its tables"} disabled={!engine}
          wrapperClassName="min-w-0 flex-1" aria-label="Search tables" data-autofocus />
        <IconButton label="Refresh tables" icon={<RefreshCw />} disabled={!engine} onClick={() => engine && load(engine)} />
      </div>
      <div className="mt-3 flex gap-2">
        {([["all", "All"], ["TABLE", "Tables"], ["VIEW", "Views"]] as const).map(([k, label]) => <Chip key={k} selected={kind === k} onClick={() => setKind(k)}>{label}</Chip>)}
      </div>
      <nav aria-label="Location" className="mt-4 flex h-6 items-center gap-1 text-[13px]">
        {!lockedEngine && <button type="button" className={cx("cursor-pointer", engine ? "text-[var(--link)] hover:underline" : "font-semibold")} onClick={() => { setEngine(null); setSchema(null); setSearch(""); }}>All engines</button>}
        {engine && <>{!lockedEngine && <ChevronRight size={14} className="text-[var(--muted)]" />}<button type="button" className={cx("cursor-pointer", schema ? "text-[var(--link)] hover:underline" : "font-semibold")} onClick={() => setSchema(null)}>{engine}</button></>}
        {schema && <><ChevronRight size={14} className="text-[var(--muted)]" /><span className="font-semibold">{schema}</span></>}
      </nav>
      <div className="mt-2">
        {((!lockedEngine && engines === null && !error) || (engine && tables === null)) && <div className="flex items-center gap-2 px-2 py-2 text-[var(--muted)]"><Spinner size={14} />{engine ? "Loading tables..." : "Loading..."}</div>}
        {!engine && engines?.map((e) => (
          <button key={e} type="button" className={ROW} onClick={() => openEngine(e)}>
            <IconTile icon={<Database />} hue="cyan" size="sm" /><span className="flex-1">{e}</span><ChevronRight size={14} className="text-[var(--muted)]" />
          </button>
        ))}
        {engine && tables && !schema && !q && schemas.map((s) => (
          <button key={s} type="button" className={ROW} onClick={() => setSchema(s)}>
            <IconTile icon={<Folder />} hue="amber" size="sm" /><span className="flex-1">{s}</span><ChevronRight size={14} className="text-[var(--muted)]" />
          </button>
        ))}
        {engine && tables && (schema || q) && visible.map((t) => {
          const on = selected.includes(tableKey(t.schema, t.name));
          return (
            <button key={tableKey(t.schema, t.name)} type="button" aria-pressed={on} onClick={() => toggle(t)} className={cx(ROW, on && "bg-[var(--selected)]")}>
              <span className={cx("flex size-4 shrink-0 items-center justify-center rounded-[4px] border", on ? "border-transparent bg-[image:var(--grad-primary)] text-[var(--on-grad)]" : "border-[var(--control-border)] bg-[var(--surface-2)]")}>{on && <Check size={12} strokeWidth={3} />}</span>
              <IconTile icon={<Table2 />} hue="blue" size="sm" />
              <span className="min-w-0 truncate">{t.name}</span>
              <span className="min-w-0 truncate text-[var(--muted)]">{q ? t.schema : t.type === "VIEW" ? "view" : ""}</span>
            </button>
          );
        })}
        {engine && tables && !schema && !q && schemas.length === 0 && !error && <div className="px-2 py-2 text-[var(--muted)]">No {kind === "VIEW" ? "views" : kind === "TABLE" ? "tables" : "tables or views"} on {engine}.</div>}
        {engine && tables && (schema || q) && visible.length === 0 && <div className="px-2 py-2 text-[var(--muted)]">{q ? "No tables match that search." : "Nothing in this schema."}</div>}
      </div>
    </Dialog>
  );
}
