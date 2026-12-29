// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { FileUp } from "lucide-react";
import { Button, Dialog, Field, TextArea } from "@/components/shell";
import { Segmented } from "@/components/ml/ui";
import type { FieldSpec } from "../types";
import { Notice } from "../ui";
import { importJsonSchema, type ImportResult } from "./jsonSchema";
import { TYPE_META, fieldSummary } from "./typeMeta";

export type ImportMode = "replace" | "append";

function FieldPreview({ fields, level = 0 }: { fields: FieldSpec[]; level?: number }) {
  return (
    <ul className={level === 0 ? "flex flex-col gap-0.5" : "mt-0.5 flex flex-col gap-0.5 border-l border-[var(--divider)] pl-3"}>
      {fields.map((f) => (
        <li key={f.name}>
          <div className="flex items-center gap-2">
            <span className="text-[var(--muted)] [&_svg]:size-4">{TYPE_META[f.type].icon}</span>
            <span className="font-mono text-[12px]">{f.name}</span>
            {f.required && <span className="text-[var(--err)]" aria-label="required">*</span>}
            <span className="truncate text-[12px] text-[var(--muted)]">{fieldSummary(f)}</span>
          </div>
          {f.fields.length > 0 && <FieldPreview fields={f.fields} level={level + 1} />}
        </li>
      ))}
    </ul>
  );
}

/**
 * Two steps: paste a JSON Schema or pick a .json file, then look at the fields it becomes and at everything that could not be mapped before accepting.
 * `existing` offers to add the fields to a schema that already has some instead of replacing them.
 */
export function ImportJsonSchemaDialog({ title = "Import a JSON Schema", confirmLabel, existing, onClose, onImport }: {
  title?: string;
  confirmLabel: string;
  existing?: boolean;
  onClose: () => void;
  onImport: (result: ImportResult, mode: ImportMode) => void;
}) {
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ImportResult | null>(null);
  const [mode, setMode] = useState<ImportMode>("replace");
  const file = useRef<HTMLInputElement>(null);

  const read = (source: string) => {
    try {
      setResult(importJsonSchema(source));
      setError(null);
    } catch (e) {
      setResult(null);
      setError((e as Error).message);
    }
  };
  const total = (fields: FieldSpec[]): number => fields.reduce((n, f) => n + 1 + total(f.fields), 0);

  return (
    <Dialog title={title} width={result ? 620 : 560} onClose={onClose}
      description={result ? "Check what was read. Nothing is saved until you continue." : "Paste a schema or choose a .json file. Draft 7 through 2020-12 are understood."}
      footer={result
        ? <><Button onClick={() => setResult(null)}>Back</Button><Button variant="primary" onClick={() => onImport(result, existing ? mode : "replace")}>{confirmLabel}</Button></>
        : <><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!text.trim()} onClick={() => read(text)}>Read schema</Button></>}>
      {result ? (
        <div className="flex flex-col gap-4">
          <div>
            <div className="mb-1.5 font-medium">{total(result.schema.fields)} fields read from {result.schema.name}</div>
            <div className="max-h-56 overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3"><FieldPreview fields={result.schema.fields} /></div>
          </div>
          {result.unmapped.length > 0
            ? (
              <Notice tone="warn">
                <div className="font-medium">{result.unmapped.length} {result.unmapped.length === 1 ? "thing" : "things"} could not be mapped</div>
                <ul className="mt-1 max-h-40 list-disc overflow-auto pl-5">{result.unmapped.map((u, i) => <li key={i}>{u}</li>)}</ul>
              </Notice>
            )
            : <Notice tone="info">Everything in this schema was mapped.</Notice>}
          {existing && (
            <Field label="What to do with the fields">
              <Segmented value={mode} onChange={setMode} options={[{ value: "replace", label: "Replace the current fields" }, { value: "append", label: "Add to the current fields" }]} />
            </Field>
          )}
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          <Field label="JSON Schema" error={error}>
            <TextArea value={text} onChange={(e) => { setText(e.target.value); setError(null); }} rows={12} invalid={!!error} spellCheck={false} className="font-mono text-[12px]"
              placeholder={'{\n  "type": "object",\n  "properties": {\n    "invoice_number": { "type": "string" }\n  },\n  "required": ["invoice_number"]\n}'} />
          </Field>
          <div>
            <input ref={file} type="file" accept=".json,application/json,application/schema+json" hidden aria-label="Choose a JSON Schema file"
              onChange={async (e) => {
                const f = e.target.files?.[0];
                e.target.value = "";
                if (!f) return;
                const content = await f.text();
                setText(content);
                read(content);
              }} />
            <Button icon={<FileUp />} onClick={() => file.current?.click()}>Choose a file</Button>
          </div>
        </div>
      )}
    </Dialog>
  );
}
