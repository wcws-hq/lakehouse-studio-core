// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState, type ReactNode } from "react";
import { ChevronDown, Download, Table2 } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, IconTile, Input, Select, cx, toast } from "@/components/shell";
import { API_BASE, Checkbox, ErrorNote, useLoad } from "./shared";
import { catalogHref, type InstallBody, type Installed } from "./types";

const NEW_SCHEMA = "__new__";
const IDENT = /^[A-Za-z_][A-Za-z0-9_]{0,127}$/;

function Section({ title, open, onToggle, children }: { title: string; open: boolean; onToggle: () => void; children: ReactNode }) {
  return (
    <section className="border-b border-[var(--divider)] last:border-0">
      <button type="button" onClick={onToggle} aria-expanded={open} className="flex h-11 w-full cursor-pointer items-center justify-between px-4 text-left font-semibold hover:bg-[var(--hover)]">
        {title}
        <ChevronDown size={16} className={cx("text-[var(--muted)] transition-transform", open && "rotate-180")} />
      </button>
      {open && <div className="px-4 pb-4">{children}</div>}
    </section>
  );
}

/**
 * "Get data" dialog: copies a shared table or an open dataset into a warehouse table.
 * `installPath` is the POST endpoint, `subject` names what is copied and `terms` states what the user agrees to.
 */
export default function GetDataDialog({ title, subject, terms, installPath, defaultTable, defaultLimit, extra, onClose, onDone }: {
  title: string;
  subject: string;
  terms: ReactNode;
  installPath: string;
  defaultTable: string;
  defaultLimit: number | null;
  extra?: Record<string, string>;
  onClose: () => void;
  onDone: () => void;
}) {
  const schemas = useLoad<{ catalog: string; schemas: string[] }>(`${API_BASE}/warehouse/schemas`);
  const limits = useLoad<{ max_mb: number; max_rows: number }>(`${API_BASE}/limits`);
  const [showData, setShowData] = useState(false);
  const [showMore, setShowMore] = useState(false);
  const [agreed, setAgreed] = useState(false);
  const [schema, setSchema] = useState("main");
  const [newSchema, setNewSchema] = useState("");
  const [table, setTable] = useState(defaultTable);
  const [mode, setMode] = useState<InstallBody["mode"]>("create");
  const [limit, setLimit] = useState(defaultLimit ? String(defaultLimit) : "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submitting = useRef(false);

  const targetSchema = schema === NEW_SCHEMA ? newSchema.trim() : schema;
  const limitValue = limit.trim() === "" ? null : Number(limit);
  const limitOk = limitValue === null || (Number.isInteger(limitValue) && limitValue > 0);
  const schemaOk = IDENT.test(targetSchema);
  const tableOk = IDENT.test(table);
  const valid = schemaOk && tableOk && limitOk;
  const options = [
    ...(schemas.data?.schemas ?? ["main"]).map((s) => ({ value: s, label: s })),
    { value: NEW_SCHEMA, label: "Create a new schema..." },
  ];
  const catalog = schemas.data?.catalog ?? "warehouse";

  async function submit() {
    if (submitting.current) return; // state is stale within one event tick, so a double click needs its own guard
    submitting.current = true;
    setBusy(true);
    setError(null);
    try {
      const body = { ...extra, target_schema: targetSchema, target_table: table, mode, row_limit: limitValue };
      const done = await api<Installed>(installPath, { method: "POST", body: JSON.stringify(body), quiet: true });
      onDone();
      toast.success(`Copied ${done.rows.toLocaleString()} ${done.rows === 1 ? "row" : "rows"} into ${done.catalog}.${done.local_schema}.${done.local_table}`,
        { action: { label: "Open in catalog", href: catalogHref(done.catalog, done.local_schema, done.local_table) } });
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e)); // shown in the dialog until the next try: a refusal names the size, the limit and what to change
      submitting.current = false;
      setBusy(false);
    }
  }

  return (
    <Dialog title={<span className="flex items-center gap-2.5"><IconTile icon={<Download />} hue="emerald" size="sm" glow />{title}</span>}
      width={620} onClose={busy ? () => undefined : onClose} dismissOnBackdrop={!busy}
      footer={(
        <>
          <Button onClick={onClose} disabled={busy}>Cancel</Button>
          <Button variant="primary" onClick={submit} disabled={!valid || !agreed} loading={busy}>{busy ? "Copying" : title}</Button>
        </>
      )}>
      <p className="text-[var(--muted)]">
        You will receive a copy of the selected product. The data is written to a table in your warehouse, where you can query it
        from the SQL editor, notebooks and dashboards.
      </p>
      <div className="mt-4 overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
        <Section title="Data set (1)" open={showData} onToggle={() => setShowData((v) => !v)}>
          <div className="flex items-center gap-2"><Table2 size={16} className="shrink-0 text-[var(--accent-text)]" /><span className="mono break-all text-[12px]">{subject}</span></div>
        </Section>
        <Section title="More options" open={showMore} onToggle={() => setShowMore((v) => !v)}>
          <div className="space-y-4">
            <Field label="Schema" error={!schemaOk && schema === NEW_SCHEMA ? "Use letters, digits and underscores, starting with a letter." : undefined}>
              <Select value={schema} onChange={setSchema} options={options} className="w-full" aria-label="Schema" />
              {schema === NEW_SCHEMA && <Input autoFocus value={newSchema} onChange={(e) => setNewSchema(e.target.value)} placeholder="new_schema_name" aria-label="New schema name" wrapperClassName="mt-2 w-full" />}
            </Field>
            <Field label="Table name" error={!tableOk ? "Use letters, digits and underscores, starting with a letter." : undefined}>
              <Input value={table} onChange={(e) => setTable(e.target.value)} aria-label="Table name" invalid={!tableOk} wrapperClassName="w-full" />
            </Field>
            <Field label="If the table already exists">
              <Select value={mode} onChange={(v) => setMode(v as InstallBody["mode"])} className="w-full" aria-label="If the table already exists"
                options={[{ value: "create", label: "Stop with an error (create only)" }, { value: "replace", label: "Replace it" }]} />
            </Field>
            <Field label={<>Row limit <span className="font-normal text-[var(--muted)]">(optional)</span></>} error={!limitOk ? "Enter a whole number greater than zero." : undefined}
              hint={limits.data
                ? `Leave empty to copy everything. A table over ${limits.data.max_mb.toLocaleString()} MB or ${limits.data.max_rows.toLocaleString()} rows is refused: set a row limit to copy only its first rows.`
                : "Leave empty to copy everything. A table over the size limit of this workspace is refused: set a row limit to copy only its first rows."}>
              <Input value={limit} onChange={(e) => setLimit(e.target.value)} inputMode="numeric" placeholder="All rows" aria-label="Row limit" invalid={!limitOk} wrapperClassName="w-full" />
            </Field>
          </div>
        </Section>
      </div>
      <div className="mt-4">
        <div className="mb-1 font-semibold">Destination</div>
        <p className="mb-2 text-[var(--muted)]">The data is copied into the warehouse of this workspace.</p>
        <dl className="grid grid-cols-[100px_minmax(0,1fr)] gap-y-2 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
          <dt className="text-[var(--muted)]">Catalog</dt><dd>{catalog}</dd>
          <dt className="text-[var(--muted)]">Engine</dt><dd>DuckDB</dd>
          <dt className="text-[var(--muted)]">Table</dt><dd className="mono break-all text-[12px] leading-5">{schemaOk && tableOk ? `${targetSchema}.${table}` : "Not set"}</dd>
        </dl>
      </div>
      <div className="mt-4 rounded-lg border border-[var(--accent-line)] bg-[var(--accent-bg)] px-4 py-3">
        <Checkbox checked={agreed} onChange={setAgreed} className="items-start [&>span:first-of-type]:mt-0.5"><span className="block leading-5 text-[var(--text)]">{terms}</span></Checkbox>
      </div>
      {error && <ErrorNote className="mt-3 break-words">{error}</ErrorNote>}
      {busy && <p role="status" className="mt-3 text-[var(--muted)]">Downloading and writing the data. Large tables can take a few minutes.</p>}
    </Dialog>
  );
}
