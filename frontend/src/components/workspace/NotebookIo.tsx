// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { FileUp } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, IconTile, Input, Select, cx, toast } from "@/components/shell";
import { ErrorBanner, errorMessage } from "./ui";
import type { WsNode } from "./types";

type ImportResult = { node: WsNode; warnings: string[]; format: string; cells: number };

/** Reads a notebook file in the browser and creates a notebook from it in `parentId`. */
export function ImportDialog({ parentId, onClose, onImported }: { parentId: string; onClose: () => void; onImported: (r: ImportResult) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<{ name: string; text: string } | null>(null);
  const [format, setFormat] = useState("auto");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [over, setOver] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<ImportResult | null>(null);

  const pick = async (f: File | undefined) => {
    if (!f) return;
    setError(null);
    try {
      setFile({ name: f.name, text: await f.text() });
      setName(f.name.replace(/\.(ipynb|py|sql)$/i, ""));
    } catch (e) { setError(errorMessage(e)); }
  };

  const submit = async () => {
    if (!file) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api<ImportResult>("/api/workspace/notebooks/import", {
        method: "POST", body: JSON.stringify({ parent_id: parentId, filename: file.name, content: file.text, format, name: name.trim() || null }), quiet: true,
      });
      toast.success(`Imported "${r.node.name}"`);
      if (r.warnings.length === 0) { onImported(r); return; }
      setDone(r);
    } catch (e) { setError(errorMessage(e)); } finally { setBusy(false); }
  };

  if (done) {
    return (
      <Dialog title="Notebook imported" onClose={() => onImported(done)} width={520}
        footer={<Button variant="primary" onClick={() => onImported(done)}>Open notebook</Button>}>
        <p className="mb-2">Imported {done.cells} cell{done.cells === 1 ? "" : "s"} from a {done.format} file as {done.node.name}.</p>
        <ul className="list-disc space-y-1 pl-5 text-[var(--muted)]">{done.warnings.map((w) => <li key={w}>{w}</li>)}</ul>
      </Dialog>
    );
  }

  return (
    <Dialog title="Import notebook" onClose={onClose} width={520} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" disabled={!file || !name.trim()} loading={busy} onClick={submit}>{busy ? "Importing" : "Import"}</Button>
    </>}>
      <div className="flex flex-col gap-4">
        <div>
          <button type="button" data-autofocus onClick={() => input.current?.click()}
            className={cx("flex h-24 w-full cursor-pointer flex-col items-center justify-center gap-1 rounded-lg border border-dashed text-[var(--muted)] hover:border-[var(--accent)] hover:text-[var(--text)]",
              over ? "border-[var(--accent)] bg-[var(--accent-bg)] text-[var(--text)]" : "border-[var(--control-border)] bg-[var(--surface-1)]")}
            onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)} onDrop={(e) => { e.preventDefault(); setOver(false); pick(e.dataTransfer.files[0]); }}>
            <IconTile icon={<FileUp />} hue="blue" size="sm" />
            {file ? <span className="max-w-full truncate px-4 text-[var(--text)]">{file.name}</span> : <span>Choose a file or drop it here</span>}
            <span className="text-[12px]">.ipynb, .py (percent or Databricks source) or .sql</span>
          </button>
          <input ref={input} type="file" accept=".ipynb,.py,.sql,.txt" aria-label="Notebook file" className="hidden" onChange={(e) => pick(e.target.files?.[0])} />
        </div>
        <Field label="Format">
          <Select value={format} onChange={setFormat} className="w-full" aria-label="Format" options={[
            { value: "auto", label: "Detect from the file" }, { value: "ipynb", label: "Jupyter notebook" },
            { value: "py", label: "Python percent format" }, { value: "sql", label: "SQL percent format" }, { value: "databricks", label: "Databricks source file" }]} />
        </Field>
        <Field label="Notebook name">
          <Input value={name} onChange={(e) => setName(e.target.value)} aria-label="Notebook name" wrapperClassName="w-full" />
        </Field>
        <ErrorBanner message={error} />
      </div>
    </Dialog>
  );
}
