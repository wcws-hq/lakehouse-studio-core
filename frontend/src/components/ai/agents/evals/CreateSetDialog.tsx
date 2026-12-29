// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { FileUp } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, Input, toast } from "@/components/shell";
import { Segmented } from "@/components/ml/ui";
import RowsEditor, { blankRow, rowsError, toPayload, type EditRow } from "./RowsEditor";
import type { EvalSet } from "./types";

type Mode = "rows" | "file";

export default function CreateSetDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (set: EvalSet) => void }) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [mode, setMode] = useState<Mode>("rows");
  const [rows, setRows] = useState<EditRow[]>(() => [blankRow(), blankRow(), blankRow()]);
  const [file, setFile] = useState<File | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);

  const format = file ? (file.name.toLowerCase().endsWith(".json") ? "json" : file.name.toLowerCase().endsWith(".csv") ? "csv" : null) : null;
  const invalid = rowsError(rows);
  const canCreate = !!name.trim() && (mode === "rows" ? !invalid : format !== null);

  async function create() {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    try {
      const body = mode === "rows"
        ? { name: name.trim(), description: description.trim(), rows: toPayload(rows) }
        : { name: name.trim(), description: description.trim(), format, content: await file!.text() };
      const created = await api<EvalSet>(mode === "rows" ? "/api/evals/sets" : "/api/evals/sets/import", { method: "POST", body: JSON.stringify(body) });
      toast.success(mode === "rows" ? "Eval set created" : "Eval set imported");
      onCreated(created);
    } catch (e) { toast.error(e); setBusy(false); inflight.current = false; }
  }

  return (
    <Dialog title="Create eval set" width={880} onClose={() => { if (!busy) onClose(); }}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!canCreate} onClick={create}>{mode === "file" ? "Import set" : "Create set"}</Button></>}>
      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-4">
          <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="support-questions" wrapperClassName="w-full" /></Field>
          <Field label="Description"><Input value={description} onChange={(e) => setDescription(e.target.value)} placeholder="What this set checks" wrapperClassName="w-full" /></Field>
        </div>
        <Segmented value={mode} onChange={setMode} options={[{ value: "rows", label: "Enter rows" }, { value: "file", label: "Import CSV or JSON" }]} />
        {mode === "rows" && (
          <>
            <RowsEditor rows={rows} onChange={setRows} />
            {invalid && rows.some((r) => r.input || r.expected || r.rubric) && <div className="text-[12px] text-[var(--err)]">{invalid}</div>}
          </>
        )}
        {mode === "file" && (
          <div className="rounded-lg border border-dashed border-[var(--border)] p-5">
            <div className="flex items-center gap-3">
              <Button icon={<FileUp />} onClick={() => picker.current?.click()}>Choose file</Button>
              <span className="truncate">{file ? file.name : <span className="text-[var(--muted)]">No file chosen</span>}</span>
            </div>
            <input ref={picker} type="file" accept=".csv,.json,text/csv,application/json" className="hidden" onChange={(e) => { setFile(e.target.files?.[0] ?? null); e.target.value = ""; }} />
            {file && format === null && <div className="mt-2 text-[12px] text-[var(--err)]">Only .csv and .json files can be imported.</div>}
            <div className="mt-3 text-[12px] text-[var(--muted)]">
              CSV needs a header row with the columns <span className="mono">input,expected,rubric</span> (only input is required). JSON is a list of objects with the same keys.
            </div>
          </div>
        )}
      </div>
    </Dialog>
  );
}
