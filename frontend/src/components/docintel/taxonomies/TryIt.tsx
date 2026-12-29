// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState, type DragEvent, type ReactNode } from "react";
import { ChevronRight, ExternalLink, FileText, FlaskConical, Play, Upload } from "lucide-react";
import { Badge, Button, EmptyState, Field, SearchInput, Select, Skeleton, Table, cx, toast, type Column } from "@/components/shell";
import { Toggle } from "@/components/ingestion/parts";
import type { ConfigCtx } from "../ConfigEditorFrame";
import { send, uploadDocument, useDebounced, useFetch } from "../api";
import { projectHref, useProjectCtx } from "../ProjectShell";
import type { Citation, ClassificationResult, DocumentRow, EngineMode, LabelScore, Page, Taxonomy } from "../types";
import { Card, ConfidenceBar, JsonBlock, KeyValueList, LoadError, Notice, StatusChip, fmtCost, fmtMs, fmtNum, fmtPct } from "../ui";

type EngineChoice = "" | EngineMode;
type Source = "saved" | "draft";

const ENGINES: { value: EngineChoice; label: string }[] = [
  { value: "", label: "The taxonomy's policy" }, { value: "auto", label: "Automatic" }, { value: "llm", label: "Language model" },
  { value: "embedding", label: "Embedding similarity" }, { value: "local", label: "Trained model" }, { value: "ensemble", label: "Ensemble" },
];

const SCORES_SHOWN = 8;

function LabelRow({ label }: { label: LabelScore }) {
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2">
      <div className="min-w-0 flex-1">
        <div className="font-medium" title={label.label}>{label.label}</div>
        {label.path.length > 1 && label.level_confidences.length > 0 && (
          <ol className="mt-0.5 flex flex-wrap items-center gap-1 text-[12px] text-[var(--muted)]" aria-label="Confidence at each level">
            {label.path.map((p, i) => (
              <li key={i} className="inline-flex items-center gap-1">
                {i > 0 && <ChevronRight size={12} aria-hidden />}
                {p} <span className="tabular-nums">{fmtPct(label.level_confidences[i])}</span>
              </li>
            ))}
          </ol>
        )}
      </div>
      <ConfidenceBar value={label.confidence} />
    </li>
  );
}

function CitationItem({ c }: { c: Citation }) {
  return (
    <li className="rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2">
      <blockquote className="border-l-2 border-[var(--accent-line)] pl-3 text-[13px] italic">{c.quote}</blockquote>
      <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[12px] text-[var(--muted)]">
        {c.page !== null && <span>Page {c.page}</span>}
        <Badge tone={c.grounded ? "ok" : "warn"}>{c.grounded ? "Found in the document" : "Not found verbatim"}</Badge>
        <span>{c.source}</span>
      </div>
    </li>
  );
}

/** Candidate answers of the engines, as `engine_details.candidates` reports them (a label and confidence when present, otherwise the raw value). */
function Candidates({ candidates }: { candidates: Record<string, unknown> }) {
  const rows = Object.entries(candidates);
  if (rows.length === 0) return null;
  const read = (v: unknown): ReactNode => {
    const o = v !== null && typeof v === "object" ? (v as Record<string, unknown>) : null;
    if (typeof o?.error === "string") return <span className="text-[var(--err)]">{o.error}</span>;
    const top = Array.isArray(o?.top) ? (o.top as { label?: unknown; confidence?: unknown }[]).filter((t) => typeof t.label === "string" && typeof t.confidence === "number") : [];
    if (top.length === 0) return <span className="font-mono text-[12px]">{JSON.stringify(v)}</span>;
    return <span>{top.map((t, i) => <span key={String(t.label)}>{i > 0 ? ", " : ""}{String(t.label)} <span className="text-[var(--muted)]">{fmtPct(t.confidence as number)}</span></span>)}</span>;
  };
  return (
    <div>
      <h4 className="mb-1 font-medium">Candidates</h4>
      <ul className="flex flex-col gap-1">{rows.map(([engine, v]) => <li key={engine} className="flex gap-3"><span className="w-28 shrink-0 text-[var(--muted)]">{engine}</span><span className="min-w-0 break-words">{read(v)}</span></li>)}</ul>
    </div>
  );
}

/** The result of one classification: the labels with their confidences, every score, how the engine decided, the evidence and what it cost. */
function ResultView({ result, projectId, documentId }: { result: ClassificationResult; projectId: string; documentId: string }) {
  const [all, setAll] = useState(false);
  const scores = Object.entries(result.scores).sort((a, b) => b[1] - a[1]);
  const details = result.engine_details ?? {};
  const candidates = details.candidates !== null && typeof details.candidates === "object" ? (details.candidates as Record<string, unknown>) : {};
  const rest = Object.fromEntries(Object.entries(details).filter(([k]) => k !== "candidates" && k !== "selected_by" && k !== "local_model_version"));
  const u = result.usage;
  const pageRows = result.pages ?? [];
  const fieldRows = Object.entries(result.fields ?? {});
  const top = (r: ClassificationResult) => r.labels[0];
  const pageColumns: Column<[string, ClassificationResult]>[] = [
    { key: "name", header: result.pages ? "Page" : "Field", width: "30%", cell: ([n]) => n },
    { key: "label", header: "Label", cell: ([, r]) => (top(r) ? top(r).label : <span className="text-[var(--muted)]">{r.unknown ? "Unknown" : "No label"}</span>) },
    { key: "conf", header: "Confidence", width: "170px", cell: ([, r]) => <ConfidenceBar value={top(r)?.confidence} /> },
  ];

  return (
    <div className="flex flex-col gap-4">
      <Card title="Result" icon={<FlaskConical />} hue="violet"
        actions={<Button href={projectHref(projectId, "documents", documentId)} size="sm" icon={<ExternalLink />}>Open in viewer</Button>}>
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone="info">{result.engine || "engine"}</Badge>
            {result.unknown && <Badge tone="warn">Unknown</Badge>}
            {result.needs_review && <Badge tone="warn">Needs review</Badge>}
            {result.taxonomy_ref && <span className="text-[12px] text-[var(--muted)]">{result.taxonomy_ref.name} v{result.taxonomy_ref.version}</span>}
          </div>
          {result.labels.length === 0
            ? <p className="text-[var(--muted)]">{result.unknown ? "No label was confident enough, so the document counts as unknown." : "The result has no label."}</p>
            : <ul className="flex flex-col gap-2">{result.labels.map((l) => <LabelRow key={l.label} label={l} />)}</ul>}
        </div>
      </Card>
      {result.warnings.length > 0 && <Notice tone="warn"><ul className="list-disc pl-4">{result.warnings.map((w) => <li key={w}>{w}</li>)}</ul></Notice>}
      {(pageRows.length > 0 || fieldRows.length > 0) && (
        <Card title={result.pages ? "Pages" : "Fields"} hint={result.pages ? "Each page classified on its own." : "Each extracted field classified on its own."} flush>
          <Table columns={pageColumns} rows={result.pages ? pageRows.map((r, i): [string, ClassificationResult] => [`Page ${i + 1}`, r]) : fieldRows} rowKey={([n]) => n} minWidth={520} density="dense" />
        </Card>
      )}
      <Card title="All scores" hint="Probability of every label that can be assigned.">
        {scores.length === 0 ? <p className="text-[var(--muted)]">The engine returned no scores.</p> : (
          <>
            <ul className="flex flex-col gap-1.5">
              {(all ? scores : scores.slice(0, SCORES_SHOWN)).map(([label, v]) => (
                <li key={label} className="flex items-center justify-between gap-4"><span className="min-w-0 truncate font-mono text-[12px]" title={label}>{label}</span><ConfidenceBar value={v} label={label} /></li>
              ))}
            </ul>
            {scores.length > SCORES_SHOWN && <Button variant="ghost" size="sm" className="mt-2" onClick={() => setAll(!all)}>{all ? "Show fewer" : `Show all ${scores.length}`}</Button>}
          </>
        )}
      </Card>
      <Card title="How it was decided">
        <div className="flex flex-col gap-4">
          <KeyValueList rows={[
            ["Engine", result.engine || "-"],
            ["Selected by", typeof details.selected_by === "string" ? details.selected_by : "-"],
            ["Trained model version", typeof details.local_model_version === "number" ? `v${details.local_model_version}` : "-"],
            ["Language model", result.model ?? "-"],
            ["Scope", result.scope],
          ]} />
          <Candidates candidates={candidates} />
          {Object.keys(rest).length > 0 && <div><h4 className="mb-1 font-medium">More details</h4><JsonBlock value={rest} maxHeight={200} /></div>}
        </div>
      </Card>
      {result.rationale && <Card title="Rationale" hint="The engine's own explanation."><p className="whitespace-pre-wrap">{result.rationale}</p></Card>}
      {result.citations.length > 0 && <Card title="Citations" hint="Passages the answer rests on."><ul className="flex flex-col gap-2">{result.citations.map((c, i) => <CitationItem key={i} c={c} />)}</ul></Card>}
      <Card title="Usage">
        <KeyValueList rows={[
          ["Pages", fmtNum(u.pages)], ["Model calls", fmtNum(u.model_calls)], ["Tokens in and out", `${fmtNum(u.tokens_in)} and ${fmtNum(u.tokens_out)}`], ["Cache hits", fmtNum(u.cache_hits)],
          ["Parse time", fmtMs(u.parse_ms)], ["Model time", fmtMs(u.llm_ms)], ["Total time", fmtMs(u.total_ms)], ["Cost", fmtCost(u.cost_usd)],
        ]} />
      </Card>
    </div>
  );
}

/** Document picker of the Try it tab: the project's documents, or a file dropped or chosen from disk. */
function DocumentPicker({ selected, onSelect }: { selected: string | null; onSelect: (id: string) => void }) {
  const { project } = useProjectCtx();
  const [q, setQ] = useState("");
  const dq = useDebounced(q);
  const [busy, setBusy] = useState(false);
  const [over, setOver] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const list = useFetch<Page<DocumentRow>>(`/api/docintel/projects/${encodeURIComponent(project.id)}/documents?limit=30${dq.trim() ? `&q=${encodeURIComponent(dq.trim())}` : ""}`);

  async function upload(f: File | undefined) {
    if (!f) return;
    setBusy(true);
    try {
      const doc = await uploadDocument(project.id, f);
      toast.success(`Uploaded ${doc.filename}`);
      list.reload();
      onSelect(doc.id);
    } catch (e) { toast.error(e); } finally { setBusy(false); if (file.current) file.current.value = ""; }
  }
  const drop = (e: DragEvent) => { e.preventDefault(); setOver(false); void upload(e.dataTransfer.files[0]); };

  return (
    <Card title="Document" icon={<FileText />} hue="blue" hint="Pick one of the project's documents or upload a new one.">
      <div className="flex flex-col gap-3">
        <div onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)} onDrop={drop}
          className={cx("flex flex-col items-center gap-2 rounded-lg border border-dashed px-3 py-4 text-center", over ? "border-[var(--accent)] bg-[var(--accent-bg)]" : "border-[var(--control-border)]")}>
          <input ref={file} type="file" className="sr-only" tabIndex={-1} aria-label="File to upload" onChange={(e) => void upload(e.target.files?.[0])} />
          <Button icon={<Upload />} loading={busy} onClick={() => file.current?.click()}>Upload a file</Button>
          <span className="text-[12px] text-[var(--muted)]">or drop it here</span>
        </div>
        <SearchInput value={q} onValueChange={setQ} placeholder="Search documents" aria-label="Search documents" wrapperClassName="w-full" />
        {list.error ? <LoadError compact title="The documents could not be loaded" message={list.error} onRetry={list.reload} />
          : !list.data ? <div className="flex flex-col gap-2"><Skeleton className="h-9 rounded-lg" /><Skeleton className="h-9 rounded-lg" /><Skeleton className="h-9 rounded-lg" /></div>
            : list.data.items.length === 0 ? <EmptyState compact art="search" title={dq.trim() ? "No document matches" : "No documents yet"} description={dq.trim() ? undefined : "Upload a file to try the taxonomy on it."} />
              : (
                <ul role="radiogroup" aria-label="Documents" className="flex max-h-[300px] flex-col gap-1 overflow-auto">
                  {list.data.items.map((d) => (
                    <li key={d.id}>
                      <label className={cx("flex cursor-pointer items-center gap-2 rounded-lg border px-2.5 py-1.5 has-[:focus-visible]:shadow-[0_0_0_3px_var(--ring)]", selected === d.id ? "border-[var(--accent-line)] bg-[var(--accent-bg)]" : "border-transparent hover:bg-[var(--hover)]")}>
                        <input type="radio" name="try-document" className="sr-only" checked={selected === d.id} onChange={() => onSelect(d.id)} />
                        <span className="min-w-0 flex-1">
                          <span className="block truncate" title={d.filename}>{d.filename}</span>
                          <span className="block truncate text-[12px] text-[var(--muted)]">{d.pages ? `${d.pages} ${d.pages === 1 ? "page" : "pages"}` : "Not parsed yet"}{d.latest?.label ? `, last label ${d.latest.label}` : ""}</span>
                        </span>
                        <StatusChip status={d.status} />
                      </label>
                    </li>
                  ))}
                </ul>
              )}
      </div>
    </Card>
  );
}

/** The Try it tab: classify one document with the saved version or the unsaved draft of the taxonomy and see exactly how the answer came about. */
export function TryIt({ ctx }: { ctx: ConfigCtx<Taxonomy> }) {
  const { project } = useProjectCtx();
  const [documentId, setDocumentId] = useState<string | null>(null);
  const [engine, setEngine] = useState<EngineChoice>("");
  const [rationale, setRationale] = useState(true);
  const [source, setSource] = useState<Source>(ctx.dirty ? "draft" : "saved");
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<{ value: ClassificationResult; documentId: string } | null>(null);
  const runsDraft = source === "draft";

  async function run() {
    if (!documentId) return;
    setRunning(true);
    setError(null);
    try {
      const value = await send<ClassificationResult>("POST", "/api/docintel/classify", {
        document_id: documentId, project_id: project.id,
        taxonomy: runsDraft ? ctx.body : { id: ctx.record.id, version: ctx.version },
        options: { engine: engine || undefined, rationale, citations: true },
      }, true);
      setResult({ value, documentId });
    } catch (e) { setError((e as Error).message); } finally { setRunning(false); }
  }

  return (
    <div className="grid gap-4 xl:grid-cols-[minmax(320px,380px)_minmax(0,1fr)]">
      <div className="flex flex-col gap-4">
        <DocumentPicker selected={documentId} onSelect={setDocumentId} />
        <Card title="Options" icon={<FlaskConical />} hue="violet">
          <div className="flex flex-col gap-4">
            <Field label="Taxonomy">
              <Select value={source} onChange={setSource} className="w-full" aria-label="Taxonomy to run"
                options={[{ value: "saved", label: `Saved version ${ctx.version}` }, { value: "draft", label: ctx.dirty ? "Working draft (unsaved changes)" : "Working draft" }]} />
            </Field>
            {runsDraft && ctx.dirty && <Notice tone="info">The draft has no stored identity yet, so the trained model of this taxonomy may not apply to it. Save a version to test the whole engine setup.</Notice>}
            {ctx.errors.length > 0 && runsDraft && <Notice tone="warn">The draft has validation problems, so the run may be refused.</Notice>}
            <Field label="Engine" hint="Override the taxonomy's engine policy for this run only.">
              <Select value={engine} onChange={setEngine} className="w-full" aria-label="Engine" options={ENGINES} />
            </Field>
            <Toggle checked={rationale} onChange={setRationale} label="Explain the answer" hint="Ask the engine for a short rationale. Engines that cannot explain return none." />
            <Button variant="primary" icon={<Play />} loading={running} disabled={!documentId} onClick={() => void run()}>Classify</Button>
            {!documentId && <p className="text-[12px] text-[var(--muted)]">Choose a document first.</p>}
          </div>
        </Card>
      </div>
      <div className="min-w-0">
        {error ? (
          <Card><LoadError title="The document could not be classified" message={error} onRetry={() => void run()} /></Card>
        ) : running && !result ? (
          <div className="flex flex-col gap-3" role="status" aria-label="Classifying"><Skeleton className="h-28 rounded-xl" /><Skeleton className="h-40 rounded-xl" /></div>
        ) : result ? (
          <div className={cx(running && "opacity-60 transition-opacity")} aria-busy={running}>
            <ResultView result={result.value} projectId={project.id} documentId={result.documentId} />
          </div>
        ) : (
          <Card><EmptyState compact art="search" title="Try the taxonomy on a document" description="Choose or upload a document and press Classify. You will see the labels with their confidence, every score, which engine answered and the evidence it used." /></Card>
        )}
      </div>
    </div>
  );
}
