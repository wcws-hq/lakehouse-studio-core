// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { api, apiAll } from "@/app/lib";
import { Field, Input, SearchInput, Select, TextArea } from "@/components/shell";

type Rendered = { path: string; etag: string | null; exists: boolean; content: string };
type Period = "minute" | "hour" | "day";
const PERIODS = [{ value: "minute" as Period, label: "minutes" }, { value: "hour" as Period, label: "hours" }, { value: "day" as Period, label: "days" }];
const IDENT = /^[A-Za-z_][A-Za-z0-9_]{0,62}$/;

/** The guided form of a dbt source: pick a warehouse schema and its tables from the catalog, and the YAML is built (and merged into the file that already declares the source). */
export default function SourceForm({ disabled, onRendered, onError }: { disabled: boolean; onRendered: (r: Rendered) => void; onError: (message: string | null) => void }) {
  const [schemas, setSchemas] = useState<string[] | null>(null);
  const [schema, setSchema] = useState("");
  const [tables, setTables] = useState<{ name: string; type: string }[]>([]);
  const [picked, setPicked] = useState<string[]>([]);
  const [q, setQ] = useState("");
  const [name, setName] = useState("");
  const [nameTouched, setNameTouched] = useState(false);
  const [description, setDescription] = useState("");
  const [withColumns, setWithColumns] = useState(true);
  const [loadedAt, setLoadedAt] = useState("");
  const [warn, setWarn] = useState("");
  const [error, setError] = useState("");
  const [period, setPeriod] = useState<Period>("day");
  const [listError, setListError] = useState<string | null>(null);
  const callbacks = useRef({ onRendered, onError }); // the parent passes new functions on every render; the debounced build must not restart for that
  useEffect(() => { callbacks.current = { onRendered, onError }; });

  useEffect(() => {
    apiAll<{ catalog: string; schema: string }>("/api/catalog/schemas?engine=duckdb")
      .then((rows) => setSchemas([...new Set(rows.map((r) => r.schema))].filter((s) => !["information_schema", "pg_catalog"].includes(s)).sort()))
      .catch((e: Error) => { setSchemas([]); setListError(e.message); });
  }, []);
  useEffect(() => {
    if (!schema) return;
    let alive = true;
    apiAll<{ name: string; type: string }>(`/api/catalog/tables?engine=duckdb&schema=${encodeURIComponent(schema)}`)
      .then((rows) => { if (alive) { setTables(rows); setListError(null); } })
      .catch((e: Error) => { if (alive) { setTables([]); setListError(e.message); } });
    return () => { alive = false; };
  }, [schema]);

  const sourceName = name || schema;
  const nameError = sourceName && !IDENT.test(sourceName) ? "Use letters, digits and _, starting with a letter or _." : null;
  const visible = useMemo(() => tables.filter((t) => t.name.toLowerCase().includes(q.trim().toLowerCase())), [tables, q]);
  const warnN = Number(warn);
  const errN = Number(error);
  const freshnessError = (warn || error) && !loadedAt ? "Freshness needs the column that holds when each row was loaded." : [warn, error].some((v) => v !== "" && !(Number.isInteger(Number(v)) && Number(v) >= 1)) ? "Use whole numbers from 1." : null;

  useEffect(() => {
    if (!schema || !picked.length || nameError || freshnessError) return;
    let alive = true;
    const timer = setTimeout(async () => {
      try {
        const cols = withColumns
          ? await Promise.all(picked.map((t) => apiAll<{ name: string }>(`/api/catalog/columns?engine=duckdb&schema=${encodeURIComponent(schema)}&table=${encodeURIComponent(t)}`)))
          : picked.map(() => []);
        const freshness = warn || error ? { warn_after: warn ? { count: warnN, period } : null, error_after: error ? { count: errN, period } : null } : null;
        const r = await api<Rendered>("/api/dbt/sources/render", {
          method: "POST", quiet: true,
          body: JSON.stringify({ name: sourceName, schema, description: description.trim() || null, tables: picked.map((t, i) => ({
            name: t, columns: cols[i].map((c) => ({ name: c.name })), loaded_at_field: loadedAt || null, freshness,
          })) }),
        });
        if (alive) { callbacks.current.onRendered(r); callbacks.current.onError(null); }
      } catch (e) { if (alive) callbacks.current.onError(e instanceof Error ? e.message : String(e)); }
    }, 400);
    return () => { alive = false; clearTimeout(timer); };
  }, [schema, picked, sourceName, nameError, freshnessError, description, withColumns, loadedAt, warn, error, warnN, errN, period]);

  return (
    <div className="grid max-w-4xl gap-4 p-4 md:grid-cols-2">
      <div className="space-y-3">
        <Field label="Schema" hint="The warehouse schema that holds the tables, for example the schema an ingestion pipeline loaded into." required>
          <Select value={schema} onChange={(s) => { setSchema(s); setPicked([]); if (!nameTouched) setName(""); }} disabled={disabled || schemas === null}
            options={(schemas ?? []).map((s) => ({ value: s, label: s }))} placeholder={schemas === null ? "Loading schemas" : schemas.length ? "Select a schema" : "No schemas"} aria-label="Schema" />
        </Field>
        <Field label="Source name" error={nameError} hint="Used as source('name', 'table') in models. Defaults to the schema name."><Input value={name} onChange={(e) => { setName(e.target.value); setNameTouched(true); }} placeholder={schema || "depot"} invalid={!!nameError} disabled={disabled} maxLength={63} aria-label="Source name" /></Field>
        <Field label="Description"><TextArea rows={2} value={description} onChange={(e) => setDescription(e.target.value)} disabled={disabled} maxLength={2000} aria-label="Description" /></Field>
        <label className="flex items-center gap-2"><input type="checkbox" checked={withColumns} onChange={(e) => setWithColumns(e.target.checked)} disabled={disabled} /> List the columns of each table in the source</label>
        <Field label="Loaded-at column (optional)" hint="A timestamp column, to measure how fresh the data is."><Input value={loadedAt} onChange={(e) => setLoadedAt(e.target.value.trim())} placeholder="updated_at" disabled={disabled} maxLength={128} aria-label="Loaded-at column" /></Field>
        <div className="flex flex-wrap items-end gap-2">
          <Field label="Warn after"><Input value={warn} onChange={(e) => setWarn(e.target.value)} inputMode="numeric" className="w-20" disabled={disabled} aria-label="Warn after" /></Field>
          <Field label="Error after"><Input value={error} onChange={(e) => setError(e.target.value)} inputMode="numeric" className="w-20" disabled={disabled} aria-label="Error after" /></Field>
          <Select value={period} onChange={setPeriod} options={PERIODS} className="w-28" disabled={disabled} aria-label="Freshness unit" />
        </div>
        {freshnessError && <p role="alert" className="text-[12px] text-[var(--err)]">{freshnessError}</p>}
      </div>
      <div>
        <div className="mb-1 font-medium">Tables{picked.length > 0 && <span className="ml-2 text-[var(--muted)]">{picked.length} selected</span>}</div>
        <SearchInput value={q} onValueChange={setQ} placeholder="Search tables" wrapperClassName="mb-2 w-full" aria-label="Search tables" />
        <div role="group" aria-label="Tables" className="max-h-72 overflow-auto rounded-lg border border-[var(--line)]">
          {!schema && <p className="p-3 text-[var(--muted)]">Choose a schema to list its tables.</p>}
          {schema && !visible.length && <p className="p-3 text-[var(--muted)]">{listError ?? (tables.length ? "No table matches." : "This schema has no tables you can see.")}</p>}
          {visible.map((t) => (
            <label key={t.name} className="flex h-8 cursor-pointer items-center gap-2 px-3 hover:bg-[var(--hover)]">
              <input type="checkbox" checked={picked.includes(t.name)} disabled={disabled} onChange={(e) => setPicked((p) => (e.target.checked ? [...p, t.name] : p.filter((x) => x !== t.name)))} />
              <span className="mono min-w-0 flex-1 truncate">{t.name}</span><span className="text-[12px] text-[var(--muted)]">{t.type}</span>
            </label>
          ))}
        </div>
      </div>
    </div>
  );
}
