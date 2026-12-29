// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState } from "react";
import { FileUp, Upload } from "lucide-react";
import { Badge, Button, Dialog, EmptyState, Table, TextArea, toast, type Column } from "@/components/shell";
import type { ConfigCtx } from "../ConfigEditorFrame";
import { send } from "../api";
import { Notice, fmtNum } from "../ui";
import type { Taxonomy } from "../types";
import { EXAMPLE_COLUMNS, readExampleCsv, type ExampleRow } from "./csv";

const PREVIEW_ROWS = 200;
const CHUNK = 1000; // the endpoint takes at most 5000 per request
const SAMPLE = "text,label\n\"Invoice No. 10492, total due in 30 days\",invoice\nThank you for your purchase. Card ending 4242,receipt\nThis Agreement is entered into between the Client and the Supplier,contract";

const COLUMNS: Column<ExampleRow>[] = [
  { key: "line", header: "Line", width: "56px", cell: (r) => <span className="tabular-nums text-[var(--muted)]">{r.line}</span> },
  { key: "text", header: "Text", cell: (r) => <span className="line-clamp-2" title={r.text}>{r.text || "-"}</span> },
  { key: "labels", header: "Labels", width: "26%", cell: (r) => <span className="font-mono text-[12px]" title={r.labels.join(", ")}>{r.labels.join(", ") || "-"}</span> },
  { key: "status", header: "Status", width: "120px", cell: (r) => (r.error ? <span title={r.error}><Badge tone="err">Skipped</Badge></span> : <Badge tone="ok">Ready</Badge>) },
];

/** Import of reviewed texts with their label from a CSV (`text,label`), read in the browser and stored through the bulk endpoint as training examples. */
export function ExampleCsvImportDialog({ ctx, leaves, multi, version, onClose, onImported }: {
  ctx: ConfigCtx<Taxonomy>; leaves: string[]; multi: boolean; version: string | null; onClose: () => void; onImported: () => void;
}) {
  const [text, setText] = useState("");
  const [reading, setReading] = useState(false);
  const [busy, setBusy] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const parsed = useMemo(() => (text.trim() ? readExampleCsv(text, leaves, multi) : null), [text, leaves, multi]);
  const ready = useMemo(() => (parsed ? parsed.rows.filter((r) => !r.error) : []), [parsed]);
  const skipped = parsed ? parsed.rows.length - ready.length : 0;

  async function load(f: File | undefined) {
    if (!f) return;
    setReading(true);
    try { setText(await f.text()); } catch (e) { toast.error(e); } finally { setReading(false); if (file.current) file.current.value = ""; }
  }

  async function run() {
    setBusy(true);
    let added = 0;
    let replaced = 0;
    let total = 0;
    try {
      for (let i = 0; i < ready.length; i += CHUNK) {
        const r = await send<{ added: number; replaced: number; total: number }>("POST", `/api/docintel/taxonomies/${encodeURIComponent(ctx.record.id)}/training-examples`,
          { items: ready.slice(i, i + CHUNK).map((x) => ({ text: x.text, labels: x.labels })) });
        added += r.added; replaced += r.replaced; total = r.total;
      }
      toast.success(`Imported ${fmtNum(ready.length)} ${ready.length === 1 ? "example" : "examples"}`,
        { description: `${fmtNum(added)} new, ${fmtNum(replaced)} already stored and relabeled. ${fmtNum(total)} reviewed examples in total.` });
      onImported();
      onClose();
    } catch {
      if (added + replaced > 0) onImported();
      setBusy(false);
    }
  }

  return (
    <Dialog title="Import training examples from CSV" width={760} onClose={() => { if (!busy) onClose(); }}
      description={<>Columns: <code>{EXAMPLE_COLUMNS.join(", ")}</code>. The label is the full path of a label of the saved version{multi ? "; separate several labels with |" : ""}. A text that is already stored takes the new label.</>}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" icon={<Upload />} loading={busy} disabled={ready.length === 0} onClick={() => void run()}>Import {ready.length > 0 ? fmtNum(ready.length) : ""} {ready.length === 1 ? "row" : "rows"}</Button></>}>
      <div className="flex flex-col gap-3">
        {ctx.dirty && <Notice tone="info">Only labels of the last saved version ({version}) can be used. Save your changes first to use new labels.</Notice>}
        <div className="flex flex-wrap items-center gap-2">
          <input ref={file} type="file" accept=".csv,.tsv,.txt,text/csv,text/plain" className="sr-only" aria-label="Examples CSV file" tabIndex={-1} onChange={(e) => void load(e.target.files?.[0])} />
          <Button icon={<FileUp />} loading={reading} onClick={() => file.current?.click()}>Choose a file</Button>
          <Button variant="ghost" onClick={() => setText(SAMPLE)}>Use a sample</Button>
          <span className="text-[12px] text-[var(--muted)]">or paste the rows below</span>
        </div>
        <TextArea value={text} onChange={(e) => setText(e.target.value)} rows={5} aria-label="Examples CSV text" spellCheck={false} className="font-mono"
          placeholder={"text,label\nInvoice No. 10492 due in 30 days,invoice"} />
        {parsed && parsed.rows.length === 0 && <Notice tone="warn">No data rows were found. The first row may be a header only.</Notice>}
        {parsed && parsed.rows.length > 0 && (
          <>
            <div className="flex flex-wrap items-center gap-2 text-[12px] text-[var(--muted)]">
              <Badge tone="ok">{ready.length} ready</Badge>
              {skipped > 0 && <Badge tone="err">{skipped} skipped</Badge>}
              {parsed.header ? "Header row recognized." : "No header row: columns are read as text, label."}
            </div>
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
