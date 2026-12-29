// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { FileUp, TriangleAlert } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, IconTile, Input, Spinner, cx, toast } from "@/components/shell";
import { errorMessage } from "@/components/workspace/ui";
import type { DashboardSummary, Definition, ImportReport } from "./types";

type Preview = { name: string; source: "databricks" | "lakehouse"; definition: Definition; report: ImportReport };
type Picked = { fileName: string; text: string };

const stem = (file: string) => file.replace(/\.lvdash\.json$|\.json$/i, "");

function ReportList({ title, hint, rows, tone }: { title: string; hint: string; rows: ImportReport["not_imported"]; tone: "warn" | "muted" }) {
  if (rows.length === 0) return null;
  return (
    <section aria-label={title}>
      <h3 className={cx("mb-1 flex items-center gap-1.5 text-[13px] font-semibold", tone === "warn" && "text-[var(--warn)]")}>
        {tone === "warn" && <TriangleAlert size={14} aria-hidden />}{title} ({rows.length})
      </h3>
      <p className="mb-1 text-[12px] text-[var(--muted)]">{hint}</p>
      <ul className="max-h-[22vh] space-y-1 overflow-auto rounded-md border border-[var(--divider)] bg-[var(--surface-1)] p-2 text-[12px]">
        {rows.map((r, i) => <li key={`${r.item}-${i}`} className="break-words"><span className="font-medium">{r.item}</span><span className="text-[var(--muted)]">: {r.reason}</span></li>)}
      </ul>
    </section>
  );
}

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** Choose a dashboard file (a Databricks .lvdash.json or a Lakehouse export), read what it holds, and see what could not be imported before anything is created.
 *  `create` makes a new dashboard; `replace` hands the converted definition to the editor, which overwrites its draft. */
export function ImportDialog({ mode, onClose, onCreated, onReplace }: {
  mode: "create" | "replace"; onClose: () => void; onCreated?: (d: DashboardSummary) => void; onReplace?: (definition: Definition) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [picked, setPicked] = useState<Picked | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [reading, setReading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [over, setOver] = useState(false);
  const [name, setName] = useState("");
  const [catalog, setCatalog] = useState("");
  const [schema, setSchema] = useState("");
  const seq = useRef(0);

  const read = async (file: Picked) => {
    const mine = ++seq.current;
    setReading(true);
    setError(null);
    setPreview(null);
    try {
      const r = await api<Preview>("/api/dashboards/import", { method: "POST", body: JSON.stringify({ content: file.text, name: stem(file.fileName), preview: true }), quiet: true });
      if (mine !== seq.current) return;
      setPreview(r);
      setName(r.name);
    } catch (e) {
      if (mine === seq.current) setError(errorMessage(e));
    } finally {
      if (mine === seq.current) setReading(false);
    }
  };

  const pick = async (f: File | undefined) => {
    if (!f) return;
    try {
      const file = { fileName: f.name, text: await f.text() };
      setPicked(file);
      await read(file);
    } catch (e) { setError(errorMessage(e)); }
  };

  const submit = async () => {
    if (!picked || !preview || busy) return;
    if (mode === "replace") { onReplace?.(preview.definition); return; }
    setBusy(true);
    setError(null);
    try {
      const d = await api<DashboardSummary>("/api/dashboards/import", {
        method: "POST", body: JSON.stringify({ content: picked.text, name: name.trim() || stem(picked.fileName), catalog: catalog.trim(), schema: schema.trim() }), quiet: true,
      });
      toast.success(`Imported "${d.name}"`);
      onCreated?.(d);
    } catch (e) { setError(errorMessage(e)); setBusy(false); }
  };

  const d = preview?.definition;
  const skipped = preview?.report.not_imported ?? [];
  const changed = preview?.report.adjusted ?? [];
  const replace = mode === "replace";
  return (
    <Dialog title={replace ? "Replace draft from file" : "Import dashboard from file"} onClose={busy ? () => {} : onClose} width={560}
      description={replace ? "The draft is overwritten by the dashboard in the file. Sharing, schedules and the published version stay as they are." : "Choose a .lvdash.json file exported from Databricks or from this workspace. It is saved as a new draft in your folder."}
      footer={<>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant={replace ? "danger" : "primary"} disabled={!preview} loading={busy} onClick={submit}>{replace ? "Overwrite" : "Import dashboard"}</Button>
      </>}>
      <div className="flex flex-col gap-4">
        <div>
          <button type="button" data-autofocus onClick={() => input.current?.click()}
            className={cx("flex h-24 w-full cursor-pointer flex-col items-center justify-center gap-1 rounded-lg border border-dashed text-[var(--muted)] hover:border-[var(--accent)] hover:text-[var(--text)]",
              over ? "border-[var(--accent)] bg-[var(--accent-bg)] text-[var(--text)]" : "border-[var(--control-border)] bg-[var(--surface-1)]")}
            onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)} onDrop={(e) => { e.preventDefault(); setOver(false); void pick(e.dataTransfer.files[0]); }}>
            <IconTile icon={<FileUp />} hue="cyan" size="sm" />
            {picked ? <span className="max-w-full truncate px-4 text-[var(--text)]">{picked.fileName}</span> : <span>Choose file or drop it here</span>}
            <span className="text-[12px]">{picked ? "Choose another file" : ".lvdash.json"}</span>
          </button>
          <input ref={input} type="file" accept=".json,application/json" aria-label="Dashboard file" className="hidden" onChange={(e) => { void pick(e.target.files?.[0]); e.currentTarget.value = ""; }} />
        </div>

        {reading && <div className="flex items-center gap-2 text-[var(--muted)]" role="status"><Spinner size={14} />Reading the file</div>}
        {error && (
          <div role="alert" className="flex flex-wrap items-start gap-2 rounded-lg border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)]">
            <span className="min-w-0 flex-1 break-words">{error}</span>
            {picked && !preview && !busy && <Button size="sm" onClick={() => void read(picked)}>Retry</Button>}
          </div>
        )}

        {d && preview && (
          <>
            <p>
              {preview.source === "databricks" ? "Databricks dashboard" : "Lakehouse dashboard"} with {plural(d.datasets.length, "dataset")}, {plural(d.pages.length, "page")} and {plural(d.pages.reduce((n, p) => n + p.widgets.length, 0) + d.global_filters.length, "widget")}.
              {skipped.length === 0 && changed.length === 0 ? " Everything in the file can be imported." : ""}
            </p>
            {!replace && (
              <>
                <Field label="Name"><Input value={name} onChange={(e) => setName(e.target.value)} maxLength={200} aria-label="Dashboard name" wrapperClassName="w-full" /></Field>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <Field label="Default catalog (optional)"><Input value={catalog} onChange={(e) => setCatalog(e.target.value)} aria-label="Default catalog" placeholder="main" wrapperClassName="w-full" /></Field>
                  <Field label="Default schema (optional)"><Input value={schema} onChange={(e) => setSchema(e.target.value)} aria-label="Default schema" placeholder="sales" wrapperClassName="w-full" /></Field>
                </div>
              </>
            )}
            <ReportList title="Not imported" hint="These are left out of the dashboard." rows={skipped} tone="warn" />
            <ReportList title="Imported with changes" hint="These are in the dashboard, but differ from the file." rows={changed} tone="muted" />
          </>
        )}
      </div>
    </Dialog>
  );
}
