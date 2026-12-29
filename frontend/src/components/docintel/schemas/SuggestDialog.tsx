// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { Sparkles } from "lucide-react";
import { ApiError } from "@/app/lib";
import { Badge, Button, Dialog, Field, TextArea } from "@/components/shell";
import { send } from "../api";
import { ModelNotice } from "../projects/ModelNotice";
import type { DocumentRecord, ExtractionSchema } from "../types";
import { Notice } from "../ui";
import { DocumentPicker } from "./DocumentPicker";
import { normalizeSchema } from "./fieldModel";
import { TYPE_META, fieldSummary } from "./typeMeta";

type Suggestion = { body: ExtractionSchema; model: string; warnings: string[] };

/**
 * Asks the model for the fields a sample document suggests. Step one picks the document and optional guidance, step two lists the suggested fields
 * with a checkbox each, so the person keeps only what they want before the schema is created. Nothing is stored until they continue.
 */
export function SuggestDialog({ projectId, onClose, onAccept }: {
  projectId: string;
  onClose: () => void;
  onAccept: (schema: ExtractionSchema) => void;
}) {
  const [doc, setDoc] = useState<DocumentRecord | null>(null);
  const [instructions, setInstructions] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<{ message: string; noModel: boolean } | null>(null);
  const [result, setResult] = useState<Suggestion | null>(null);
  const [kept, setKept] = useState<Set<string>>(new Set());

  async function suggest() {
    if (!doc) return;
    setBusy(true);
    setError(null);
    try {
      const out = await send<Suggestion>("POST", "/api/docintel/schemas/suggest", { project_id: projectId, document_id: doc.id, instructions: instructions.trim() || undefined }, true);
      const body = normalizeSchema(out.body);
      setResult({ ...out, body });
      setKept(new Set(body.fields.map((f) => f.name)));
    } catch (e) {
      const status = e instanceof ApiError ? e.status : 0;
      setError({ message: e instanceof Error ? e.message : "The suggestion failed.", noModel: status === 503 });
    } finally {
      setBusy(false);
    }
  }

  const toggle = (name: string) => setKept((k) => { const n = new Set(k); if (n.has(name)) n.delete(name); else n.add(name); return n; });

  if (result) {
    const fields = result.body.fields;
    return (
      <Dialog title="Review the suggested fields" width={640} onClose={onClose}
        description={<>From {doc?.filename}. <Badge tone="info" icon={<Sparkles />}>{result.model}</Badge></>}
        footer={<><Button onClick={() => setResult(null)}>Back</Button>
          <Button variant="primary" disabled={kept.size === 0} onClick={() => onAccept({ ...result.body, fields: fields.filter((f) => kept.has(f.name)) })}>Continue with {kept.size} {kept.size === 1 ? "field" : "fields"}</Button></>}>
        <div className="flex flex-col gap-3">
          {result.warnings.length > 0 && <Notice tone="warn"><ul className="list-disc pl-5">{result.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul></Notice>}
          <p className="text-[var(--muted)]">A model proposed these from one document. Untick what you do not need; you can edit every detail in the editor afterwards.</p>
          <div className="flex gap-2">
            <Button size="sm" onClick={() => setKept(new Set(fields.map((f) => f.name)))} disabled={kept.size === fields.length}>Select all</Button>
            <Button size="sm" onClick={() => setKept(new Set())} disabled={kept.size === 0}>Select none</Button>
          </div>
          <ul aria-label="Suggested fields" className="flex max-h-[44vh] flex-col gap-1 overflow-auto">
            {fields.map((f) => (
              <li key={f.name}>
                <label className="flex cursor-pointer items-start gap-2.5 rounded-md border border-[var(--line)] px-2.5 py-2 hover:bg-[var(--hover)]">
                  <input type="checkbox" checked={kept.has(f.name)} onChange={() => toggle(f.name)} className="mt-1 size-4 accent-[var(--accent)]" />
                  <span className="mt-0.5 text-[var(--muted)] [&_svg]:size-4">{TYPE_META[f.type].icon}</span>
                  <span className="min-w-0 flex-1">
                    <span className="flex items-center gap-1.5"><span className="font-mono text-[12px] font-medium">{f.name}</span>{f.required && <Badge tone="warn">required</Badge>}<span className="text-[12px] text-[var(--muted)]">{fieldSummary(f)}</span></span>
                    {f.description && <span className="block text-[12px] text-[var(--muted)]">{f.description}</span>}
                    {f.fields.length > 0 && <span className="block text-[12px] text-[var(--muted)]">{f.type === "array" ? "Columns" : "Properties"}: {f.fields.map((c) => c.name).join(", ")}</span>}
                  </span>
                </label>
              </li>
            ))}
          </ul>
        </div>
      </Dialog>
    );
  }

  return (
    <Dialog title="Suggest a schema from a sample document" width={620} onClose={() => { if (!busy) onClose(); }}
      description="A model reads one typical document and proposes the fields worth extracting. You review them before anything is created."
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" icon={<Sparkles />} loading={busy} disabled={!doc} onClick={suggest}>Suggest fields</Button></>}>
      <div className="flex flex-col gap-4">
        <ModelNotice />
        {error && (error.noModel
          ? (
            <Notice tone="warn">
              <div className="font-medium">No model is available to suggest fields</div>
              <div>{error.message}</div>
              <div className="mt-1">
                Add a chat model to the Document Intelligence route in the <Link href="/ai-gateway" className="text-[var(--accent-text)] underline">AI Gateway</Link>, then try again.
                Until then, start from a template or import a JSON Schema instead.
              </div>
            </Notice>
          )
          : <Notice tone="err">{error.message}</Notice>)}
        <DocumentPicker projectId={projectId} value={doc} onChange={setDoc} disabled={busy} />
        <Field label="Guidance" hint="Optional. For example: only the fields a finance team needs, or that amounts are in euros.">
          <TextArea value={instructions} onChange={(e) => setInstructions(e.target.value)} rows={2} maxLength={2000} disabled={busy} />
        </Field>
      </div>
    </Dialog>
  );
}
