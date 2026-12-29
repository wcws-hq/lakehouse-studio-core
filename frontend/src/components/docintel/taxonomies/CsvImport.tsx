// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState } from "react";
import { FileUp, Upload } from "lucide-react";
import { Badge, Button, Dialog, EmptyState, Table, TextArea, toast, type Column } from "@/components/shell";
import type { ConfigCtx } from "../ConfigEditorFrame";
import { Notice } from "../ui";
import type { Taxonomy } from "../types";
import { CSV_COLUMNS, readLabelCsv, type CsvRow } from "./csv";
import { OptionCards } from "./controls";
import { MAX_LEAVES, leafTotal, mergeLabels } from "./tree";

const PREVIEW_ROWS = 200;
const SAMPLE = "path,description,example\nfinance/invoice,A request for payment,Invoice No. 10492 due in 30 days\nfinance/invoice,,Please remit payment to the account below\nfinance/receipt,Proof of a completed purchase,Total paid 23.80\nlegal/contract,A binding agreement,This Agreement is entered into between";

const COLUMNS: Column<CsvRow>[] = [
  { key: "line", header: "Line", width: "56px", cell: (r) => <span className="tabular-nums text-[var(--muted)]">{r.line}</span> },
  { key: "path", header: "Path", width: "28%", cell: (r) => <span className="font-mono text-[12px]" title={r.path}>{r.path || "-"}</span> },
  { key: "description", header: "Description", width: "26%", cell: (r) => <span title={r.description}>{r.description || "-"}</span> },
  { key: "example", header: "Example", cell: (r) => <span title={r.example}>{r.example || "-"}</span> },
  { key: "status", header: "Status", width: "120px", cell: (r) => (r.error ? <span title={r.error}><Badge tone="err">Skipped</Badge></span> : <Badge tone="ok">Ready</Badge>) },
];

/** Import of labels from a CSV (`path,description,example`) read in the browser, with a preview and the choice to add to or replace the current labels. */
function CsvImportDialog({ ctx, onClose }: { ctx: ConfigCtx<Taxonomy>; onClose: () => void }) {
  const [text, setText] = useState("");
  const [mode, setMode] = useState<"add" | "replace">("add");
  const [reading, setReading] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const parsed = useMemo(() => (text.trim() ? readLabelCsv(text) : null), [text]);
  const next = useMemo(() => (parsed ? (mode === "replace" ? parsed.labels : mergeLabels(ctx.body.labels, parsed.labels)) : null), [parsed, mode, ctx.body.labels]);
  const valid = parsed ? parsed.rows.filter((r) => !r.error).length : 0;
  const skipped = parsed ? parsed.rows.length - valid : 0;
  const tooMany = next ? leafTotal(next) > MAX_LEAVES : false;

  async function load(f: File | undefined) {
    if (!f) return;
    setReading(true);
    try { setText(await f.text()); } catch (e) { toast.error(e); } finally { setReading(false); if (file.current) file.current.value = ""; }
  }

  function apply() {
    if (!next) return;
    ctx.setBody((b) => ({ ...b, labels: next }));
    toast.success(`Imported ${valid} ${valid === 1 ? "row" : "rows"} of labels`, { description: "Review the tree, then save a new version." });
    onClose();
  }

  return (
    <Dialog title="Import labels from CSV" width={760} onClose={onClose}
      description={<>Columns: <code>{CSV_COLUMNS.join(", ")}</code>. The path names the label with its parents (<code>finance/invoice</code>); repeat a path to give it more examples.</>}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" icon={<Upload />} disabled={!parsed || valid === 0 || tooMany} onClick={apply}>Import {valid > 0 ? valid : ""} {valid === 1 ? "row" : "rows"}</Button></>}>
      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <input ref={file} type="file" accept=".csv,.tsv,.txt,text/csv,text/plain" className="sr-only" aria-label="CSV file" tabIndex={-1} onChange={(e) => void load(e.target.files?.[0])} />
          <Button icon={<FileUp />} loading={reading} onClick={() => file.current?.click()}>Choose a file</Button>
          <Button variant="ghost" onClick={() => setText(SAMPLE)}>Use a sample</Button>
          <span className="text-[12px] text-[var(--muted)]">or paste the rows below</span>
        </div>
        <TextArea value={text} onChange={(e) => setText(e.target.value)} rows={5} aria-label="CSV text" spellCheck={false} className="font-mono"
          placeholder={"path,description,example\nfinance/invoice,A request for payment,Invoice No. 10492"} />
        {parsed && parsed.rows.length === 0 && <Notice tone="warn">No data rows were found. The first row may be a header only.</Notice>}
        {parsed && parsed.rows.length > 0 && (
          <>
            <OptionCards label="What to do with the current labels" value={mode} onChange={setMode} columns="md:grid-cols-2"
              options={[
                { value: "add", title: "Add to the current labels", description: "Labels that already exist (same name, ignoring case) keep their text and gain the new examples." },
                { value: "replace", title: "Replace all labels", description: "The tree is rebuilt from the file. Nothing of the current tree is kept." },
              ]} />
            <div className="flex flex-wrap items-center gap-2 text-[12px] text-[var(--muted)]">
              <Badge tone="ok">{valid} ready</Badge>
              {skipped > 0 && <Badge tone="err">{skipped} skipped</Badge>}
              {parsed.header ? "Header row recognized." : "No header row: columns are read as path, description, example."}
            </div>
            {tooMany && <Notice tone="err">The result would have more than {MAX_LEAVES} labels that can be assigned. Split the taxonomy into several.</Notice>}
            {skipped > 0 && <Notice tone="warn">Rows marked Skipped are not imported. Hover the badge to see why.</Notice>}
            <div className="max-h-[260px] overflow-auto rounded-lg border border-[var(--line)]">
              <Table columns={COLUMNS} rows={parsed.rows.slice(0, PREVIEW_ROWS)} rowKey={(r) => String(r.line)} minWidth={620} density="dense" />
            </div>
            {parsed.rows.length > PREVIEW_ROWS && <p className="text-[12px] text-[var(--muted)]">Showing the first {PREVIEW_ROWS} of {parsed.rows.length} rows; all of them are imported.</p>}
          </>
        )}
        {!parsed && <EmptyState compact art="list" title="Nothing to preview yet" description="Choose a CSV file or paste its rows to see what would be imported." />}
      </div>
    </Dialog>
  );
}

/** Header button that opens the CSV import. */
export function CsvImportButton({ ctx }: { ctx: ConfigCtx<Taxonomy> }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button icon={<FileUp />} disabled={ctx.readOnly} title={ctx.readOnly ? "Open the latest version with edit access to import labels" : undefined} onClick={() => setOpen(true)}>Import CSV</Button>
      {open && <CsvImportDialog ctx={ctx} onClose={() => setOpen(false)} />}
    </>
  );
}
