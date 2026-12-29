// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { ArrowLeft, ArrowRight, Check, Copy } from "lucide-react";
import { api, ApiError } from "@/app/lib";
import { fmtBytes } from "@/components/admin/ui";
import { Button, Dialog, Field, IconButton, Input, Select, Skeleton, copyText, toast } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { Rows } from "@/components/compute/ui";
import { useInstance } from "../context";
import type { VectorColumn, VectorIndexResult, VectorOptions } from "./types";

const STEPS = ["Column", "Method", "Settings", "Review"] as const;
const METHOD_TEXT: Record<string, string> = {
  hnsw: "HNSW: fast and accurate searches, a slower and larger build. A good default.",
  ivfflat: "IVFFlat: quicker to build and smaller, a little less accurate. Build it after the data is loaded.",
};
const DISTANCE_TEXT: Record<string, string> = { cosine: "Cosine distance (most text embeddings)", l2: "Euclidean distance", ip: "Inner product (negative, for normalised vectors)" };
const columnKey = (c: VectorColumn) => `${c.schema}.${c.table}.${c.column}`;

function whole(text: string): number | undefined {
  return text.trim() === "" ? undefined : Number(text);
}

/** Four steps: pick the column, the method and distance, the settings, then a preview of the exact SQL with a recommendation before anything is built. */
export default function VectorIndexWizard({ columns, options, start, database, onDone, onClose }:
  { columns: VectorColumn[]; options: VectorOptions; start: VectorColumn | null; database: string; onDone: () => void; onClose: () => void }) {
  const lb = useInstance();
  const [step, setStep] = useState(0);
  const [colKey, setColKey] = useState(start ? columnKey(start) : "");
  const [method, setMethod] = useState("hnsw");
  const [distance, setDistance] = useState("cosine");
  const [m, setM] = useState("");
  const [ef, setEf] = useState("");
  const [lists, setLists] = useState("");
  const [name, setName] = useState("");
  const [concurrently, setConcurrently] = useState(true);
  const [preview, setPreview] = useState<VectorIndexResult | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);

  const col = columns.find((c) => columnKey(c) === colKey) ?? null;
  const typeSpec = col ? options.types[col.type] : undefined;
  const methods = typeSpec?.methods ?? options.methods;
  const maxDims = typeSpec && method in typeSpec.max_dimensions ? typeSpec.max_dimensions[method] : null;
  const tooWide = col?.dimensions != null && maxDims != null && col.dimensions > maxDims;

  const mNum = whole(m);
  const efNum = whole(ef);
  const listsNum = whole(lists);
  const inRange = (v: number | undefined, lo: number, hi: number) => v === undefined || (Number.isInteger(v) && v >= lo && v <= hi);
  const efMin = Math.max(options.ef_construction.min, 2 * (mNum ?? options.m.default));
  const settingsError = method === "hnsw"
    ? (!inRange(mNum, options.m.min, options.m.max) ? `m must be a whole number from ${options.m.min} to ${options.m.max}.`
      : !inRange(efNum, efMin, options.ef_construction.max) ? `ef_construction must be a whole number from ${efMin} to ${options.ef_construction.max} (at least twice m).` : null)
    : (!inRange(listsNum, options.lists.min, options.lists.max) ? `lists must be a whole number from ${options.lists.min} to ${options.lists.max}.` : null);
  const nameBad = name !== "" && !/^[a-z_][a-z0-9_]{0,62}$/.test(name);

  const body = (dry: boolean) => JSON.stringify({
    database, schema: col?.schema, table: col?.table, column: col?.column, method, distance, name: name || null, concurrently, dry_run: dry,
    ...(method === "hnsw" ? { m: mNum ?? null, ef_construction: efNum ?? null } : { lists: listsNum ?? null }),
  });

  const loadPreview = async () => {
    setPreview(null);
    setPreviewError(null);
    try {
      setPreview(await api<VectorIndexResult>(`/api/lakebase/${lb.ref}/extensions/vector/indexes`, { method: "POST", body: body(true), quiet: true }));
    } catch (e) {
      setPreviewError(e instanceof ApiError ? e.message : "The preview could not be built.");
    }
  };

  const next = () => {
    if (step === STEPS.length - 2) void loadPreview();
    setStep(step + 1);
  };

  const create = async () => {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    try {
      const out = await api<VectorIndexResult>(`/api/lakebase/${lb.ref}/extensions/vector/indexes`, { method: "POST", body: body(false) });
      toast.success(out.created ? (out.rebuilt ? `Rebuilt ${out.name}` : `Created ${out.name}`) : `${out.name} already exists`);
      onDone();
      onClose();
    } catch (e) {
      toast.error(e);
      inflight.current = false;
      setBusy(false);
    }
  };

  const canNext = step === 0 ? col !== null && col.dimensions !== null : step === 1 ? !tooWide : step === 2 ? settingsError === null && !nameBad : false;

  return (
    <Dialog title="New vector index" description={`Step ${step + 1} of ${STEPS.length}: ${STEPS[step]}`} onClose={busy ? () => undefined : onClose} dismissOnBackdrop={false} width={620}
      footer={<>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        {step > 0 && <Button icon={<ArrowLeft />} onClick={() => setStep(step - 1)} disabled={busy}>Back</Button>}
        {step < STEPS.length - 1
          ? <Button variant="primary" iconRight={<ArrowRight />} disabled={!canNext} onClick={next}>Next</Button>
          : <Button variant="primary" icon={<Check />} loading={busy} disabled={!preview} onClick={create}>Create index</Button>}
      </>}>
      <div className="flex flex-col gap-4">
        {step === 0 && (
          <Field label="Column" hint="Only columns of a vector type are listed. A column needs a fixed number of dimensions, such as vector(1536), to be indexed.">
            <Select aria-label="Column" value={colKey || null} onChange={setColKey} placeholder="Choose a column"
              options={columns.map((c) => ({ value: columnKey(c), label: columnKey(c), disabled: c.dimensions === null,
                description: c.dimensions === null ? `${c.type} without a size: cannot be indexed` : `${c.type}(${c.dimensions})${c.estimated_rows === null ? "" : `, about ${c.estimated_rows.toLocaleString()} rows`}` }))} />
          </Field>
        )}
        {step === 1 && (
          <>
            <Field label="Method" hint={METHOD_TEXT[method]}>
              <Select aria-label="Method" value={method} onChange={setMethod} options={methods.map((v) => ({ value: v, label: v === "hnsw" ? "HNSW" : "IVFFlat" }))} />
            </Field>
            <Field label="Distance" hint="Use the distance your embedding model was trained for. Queries must use the matching operator.">
              <Select aria-label="Distance" value={distance} onChange={setDistance}
                options={Object.entries(typeSpec?.operator_classes ?? {}).map(([k, op]) => ({ value: k, label: DISTANCE_TEXT[k] ?? k, description: op }))} />
            </Field>
            {tooWide && <Notice>{method} indexes {col?.type} columns up to {maxDims} dimensions, and this column has {col?.dimensions}.</Notice>}
          </>
        )}
        {step === 2 && (
          <>
            {method === "hnsw" ? (
              <div className="grid grid-cols-2 gap-3">
                <Field label="m" hint={`Links per node. Empty uses ${options.m.default}.`}><Input inputMode="numeric" value={m} onChange={(e) => setM(e.target.value)} placeholder={String(options.m.default)} /></Field>
                <Field label="ef_construction" hint={`Build effort. Empty uses ${Math.max(options.ef_construction.default, 2 * (mNum ?? options.m.default))}.`}>
                  <Input inputMode="numeric" value={ef} onChange={(e) => setEf(e.target.value)} placeholder={String(options.ef_construction.default)} /></Field>
              </div>
            ) : (
              <Field label="lists" hint="Number of clusters. Empty lets the preview suggest one from the row count."><Input inputMode="numeric" value={lists} onChange={(e) => setLists(e.target.value)} placeholder="Suggested" /></Field>
            )}
            {settingsError && <Notice>{settingsError}</Notice>}
            <Field label="Index name" hint="Optional. Empty generates one from the table, column and method." error={nameBad ? "Use lower-case letters, digits and underscores." : undefined}>
              <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="generated" autoComplete="off" spellCheck={false} invalid={nameBad} />
            </Field>
            <label className="flex items-start gap-2">
              <input type="checkbox" checked={concurrently} onChange={(e) => setConcurrently(e.target.checked)} className="mt-1 accent-[var(--accent)]" />
              <span>Build without blocking writes (CONCURRENTLY)<span className="block text-[12px] text-[var(--muted)]">Slower, but the table stays writable while the index is built.</span></span>
            </label>
          </>
        )}
        {step === 3 && (
          <>
            {previewError && <Notice>{previewError}</Notice>}
            {!preview && !previewError && <div role="status" aria-label="Loading" className="flex flex-col gap-2"><Skeleton className="h-16 w-full" /><Skeleton className="h-24 w-full" /></div>}
            {preview && (
              <>
                {preview.existing && <Notice tone="info">An index named {preview.name} already exists{preview.same_definition ? " with these settings, so nothing will change." : " with different settings. It is left as it is; pick another name to build a different one."}</Notice>}
                <div>
                  <div className="mb-1.5 flex items-center justify-between"><span className="text-[13px] font-medium">SQL that will run</span><IconButton label="Copy SQL" icon={<Copy />} size="sm" onClick={() => void copyText(preview.sql, "SQL")} /></div>
                  <pre className="mono whitespace-pre-wrap break-all rounded-lg border border-[var(--control-border)] bg-[var(--surface-1)] px-3 py-2 text-[12px] leading-[18px]">{preview.sql}</pre>
                </div>
                <Rows rows={[
                  ["Rows", `${preview.recommendation.rows_exact ? "" : "about "}${preview.recommendation.rows.toLocaleString()}`],
                  ["Settings", Object.entries(preview.parameters).map(([k, v]) => `${k} = ${v}`).join(", ")],
                  ["Build memory", preview.recommendation.estimated_build_bytes == null ? "Depends on the data" : `about ${fmtBytes(preview.recommendation.estimated_build_bytes)} of ${fmtBytes(preview.recommendation.maintenance_work_mem_bytes)} available`],
                ]} />
                <ul className="flex flex-col gap-2">{preview.recommendation.notes.map((n) => <li key={n}><Notice tone="info">{n}</Notice></li>)}</ul>
              </>
            )}
          </>
        )}
      </div>
    </Dialog>
  );
}
