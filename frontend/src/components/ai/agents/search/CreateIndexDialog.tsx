// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, Input, Select, Skeleton, TextArea, toast } from "@/components/shell";
import { useFetch } from "@/components/admin/ui";
import { Segmented } from "@/components/ml/ui";
import Notice from "@/components/compute/Notice";
import { Check, PickList } from "@/components/ai/gateway/ui";
import { INDEX_NAME, type EmbeddingModels, type VectorIndex } from "./types";

type CatalogColumn = { name: string; type: string };
type TableRow = { name: string; type: string };
type SchemaRow = { catalog: string; schema: string };

const IS_TEXT = /char|text|string|clob/i;

/** Shown in place of the form when no embedding model can be reached. The steps match what the workspace can actually do. */
function EmbeddingSetup() {
  return (
    <div className="rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] p-5">
      <div className="text-[15px] font-semibold">No embedding model is available</div>
      <p className="mt-1 text-[var(--muted)]">AI Search turns text into vectors with an embedding model, and none is configured yet. Do one of these:</p>
      <ol className="mt-3 list-decimal space-y-2 pl-5">
        <li>Add an embedding model in <Link href="/ai-gateway" className="text-[var(--link)] hover:underline">AI Gateway</Link> (a hosted provider model with the embedding kind).</li>
        <li>Pull an Ollama embedding model on this machine, for example <span className="mono">ollama pull nomic-embed-text</span>, and make sure Ollama is running.</li>
      </ol>
    </div>
  );
}

/** One dependent dropdown fed by an endpoint. Mount it with `key={path}` so a changed parent never shows the previous list. */
function Pick<T>({ label, path, value, onChange, names, placeholder }: {
  label: string; path: string; value: string; onChange: (v: string) => void; names: (d: T) => string[]; placeholder: string;
}) {
  const { data, error } = useFetch<T>(path);
  return (
    <Field label={label} error={error}>
      <Select className="w-full" value={value} onChange={onChange} placeholder={data ? placeholder : "Loading..."} aria-label={label}
        options={(data ? names(data) : []).map((n) => ({ value: n, label: n }))} />
    </Field>
  );
}

function ColumnPickers({ path, textColumn, idColumn, metadata, onText, onId, onMetadata }: {
  path: string; textColumn: string; idColumn: string; metadata: string[];
  onText: (v: string) => void; onId: (v: string) => void; onMetadata: (v: string[]) => void;
}) {
  const { data, error } = useFetch<CatalogColumn[]>(path);
  const columns = data ?? [];
  const textOptions = columns.filter((c) => IS_TEXT.test(c.type));
  return (
    <>
      {error && <div className="col-span-2"><Notice>{error}</Notice></div>}
      <Field label="Text column" error={data && textOptions.length === 0 ? "This table has no string columns to embed." : undefined} hint="The string column that is embedded and searched.">
        <Select className="w-full" value={textColumn} onChange={onText} placeholder={data ? "Select a column" : "Loading..."} aria-label="Text column"
          options={textOptions.map((c) => ({ value: c.name, label: c.name, description: c.type }))} />
      </Field>
      <Field label="ID column" hint="Optional. Rows are matched by it when syncing.">
        <Select className="w-full" value={idColumn} onChange={onId} placeholder={data ? "None" : "Loading..."} aria-label="ID column"
          options={[{ value: "", label: "None" }, ...columns.filter((c) => c.name !== textColumn).map((c) => ({ value: c.name, label: c.name, description: c.type }))]} />
      </Field>
      <div className="col-span-2">
        <div className="mb-1 font-semibold">Metadata columns <span className="font-normal text-[var(--muted)]">({metadata.length} selected)</span></div>
        <PickList items={columns.filter((c) => c.name !== textColumn).map((c) => ({ id: c.name, label: c.name, sub: c.type }))}
          selected={metadata} onChange={onMetadata} placeholder="Filter columns" />
        <div className="mt-1 text-[12px] text-[var(--muted)]">Returned with every hit and usable in the query filter.</div>
      </div>
    </>
  );
}

export default function CreateIndexDialog({ models, modelsError, onClose, onCreated }: {
  models: EmbeddingModels | null; modelsError: string | null; onClose: () => void; onCreated: (index: VectorIndex) => void;
}) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [kind, setKind] = useState<"table" | "documents">("table");
  const [engine, setEngine] = useState("");
  const [schema, setSchema] = useState("");
  const [table, setTable] = useState("");
  const [textColumn, setTextColumn] = useState("");
  const [idColumn, setIdColumn] = useState("");
  const [metadata, setMetadata] = useState<string[]>([]);
  const [model, setModel] = useState("auto");
  const [hybrid, setHybrid] = useState(true);
  const [chunkSize, setChunkSize] = useState("800");
  const [overlap, setOverlap] = useState("100");
  const [busy, setBusy] = useState(false);

  const engines = useFetch<{ default: string; engines: string[] }>("/api/catalog/engines");
  const q = `engine=${encodeURIComponent(engine)}`;
  const size = Number(chunkSize);
  const lap = Number(overlap);
  const nameOk = INDEX_NAME.test(name);
  const chunksOk = Number.isInteger(size) && size >= 200 && size <= 4000 && Number.isInteger(lap) && lap >= 0 && lap <= size / 2;
  const sourceOk = kind === "documents" ? chunksOk : !!(engine && schema && table && textColumn);
  const defaultLabel = models?.options.find((o) => o.id === models.default)?.label;

  async function create() {
    setBusy(true);
    try {
      const source = kind === "table"
        ? { kind, engine, schema, table, text_column: textColumn, id_column: idColumn || undefined, metadata_columns: metadata }
        : { kind };
      const created = await api<VectorIndex>("/api/vector/indexes", { method: "POST", body: JSON.stringify({
        name, description: description.trim() || undefined, source, embedding_model: model, hybrid,
        ...(kind === "documents" ? { chunk_size: size, chunk_overlap: lap } : {}),
      }) });
      toast.success(`Created index ${created.name}`);
      onCreated(created);
    } catch (e) { toast.error(e); setBusy(false); }
  }

  const notReady = models !== null && !models.ready;
  return (
    <Dialog title="Create index" width={660} onClose={() => { if (!busy) onClose(); }}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!models?.ready || !nameOk || !sourceOk} onClick={create}>Create index</Button></>}>
      {modelsError && <Notice>{modelsError}</Notice>}
      {!models && !modelsError && <div role="status" aria-label="Loading" className="flex flex-col gap-3"><Skeleton className="h-8 w-full" /><Skeleton className="h-16 w-full" /><Skeleton className="h-8 w-2/3" /></div>}
      {notReady && <EmbeddingSetup />}
      {models?.ready && (
        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-4">
            <Field label="Name" required error={name && !nameOk ? "Use lowercase letters, digits and underscores, 2 to 63 characters, starting with a letter or digit." : undefined}>
              <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="support_docs" wrapperClassName="w-full" invalid={!!name && !nameOk} />
            </Field>
            <Field label="Embedding model" hint="Changing the model later means building a new index.">
              <Select className="w-full" value={model} onChange={setModel} aria-label="Embedding model"
                options={[{ value: "auto", label: defaultLabel ? `Auto (${defaultLabel})` : "Auto" }, ...models.options.map((o) => ({ value: o.id, label: o.label, description: o.source === "ollama" ? "Ollama" : "AI Gateway" }))]} />
            </Field>
          </div>
          <Field label="Description"><TextArea rows={2} value={description} onChange={(e) => setDescription(e.target.value)} placeholder="What this index holds" /></Field>
          <div>
            <div className="mb-1 font-semibold">Source</div>
            <Segmented value={kind} onChange={setKind} options={[{ value: "table", label: "From a table" }, { value: "documents", label: "From documents" }]} />
          </div>
          {kind === "table" && (
            <div className="grid grid-cols-2 gap-4">
              <Field label="Engine" error={engines.error}>
                <Select className="w-full" value={engine} aria-label="Engine" placeholder={engines.data ? "Select an engine" : "Loading..."}
                  onChange={(v) => { setEngine(v); setSchema(""); setTable(""); setTextColumn(""); setIdColumn(""); setMetadata([]); }}
                  options={(engines.data?.engines ?? []).map((e) => ({ value: e, label: e }))} />
              </Field>
              {engine ? (
                <Pick<SchemaRow[]> key={`s|${engine}`} label="Schema" path={`/api/catalog/schemas?${q}`} value={schema} placeholder="Select a schema"
                  names={(rows) => [...new Set(rows.map((r) => r.schema))].sort()}
                  onChange={(v) => { setSchema(v); setTable(""); setTextColumn(""); setIdColumn(""); setMetadata([]); }} />
              ) : <div />}
              {engine && schema && (
                <Pick<TableRow[]> key={`t|${engine}|${schema}`} label="Table" path={`/api/catalog/tables?schema=${encodeURIComponent(schema)}&${q}`} value={table} placeholder="Select a table"
                  names={(rows) => rows.map((r) => r.name)} onChange={(v) => { setTable(v); setTextColumn(""); setIdColumn(""); setMetadata([]); }} />
              )}
              {engine && schema && table && (
                <ColumnPickers key={`c|${engine}|${schema}|${table}`} path={`/api/catalog/columns?schema=${encodeURIComponent(schema)}&table=${encodeURIComponent(table)}&${q}`}
                  textColumn={textColumn} idColumn={idColumn} metadata={metadata} onText={setTextColumn} onId={setIdColumn} onMetadata={setMetadata} />
              )}
            </div>
          )}
          {kind === "documents" && (
            <>
              <p className="text-[var(--muted)]">The index starts empty. Upload PDF, DOCX, Markdown, text or HTML files on its page and they are split into chunks and embedded.</p>
              <div className="grid grid-cols-2 gap-4">
                <Field label="Chunk size (characters)" error={!chunksOk ? "Chunk size is 200 to 4000 characters and the overlap at most half of it." : undefined}>
                  <Input type="number" min="200" max="4000" step="50" value={chunkSize} onChange={(e) => setChunkSize(e.target.value)} wrapperClassName="w-full" invalid={!chunksOk} />
                </Field>
                <Field label="Chunk overlap (characters)">
                  <Input type="number" min="0" step="10" value={overlap} onChange={(e) => setOverlap(e.target.value)} wrapperClassName="w-full" invalid={!chunksOk} />
                </Field>
              </div>
            </>
          )}
          <div>
            <Check checked={hybrid} onChange={setHybrid}>Hybrid search</Check>
            <div className="mt-1 text-[12px] text-[var(--muted)]">Also builds a full-text index so queries can combine vector and keyword matching.</div>
          </div>
        </div>
      )}
    </Dialog>
  );
}
