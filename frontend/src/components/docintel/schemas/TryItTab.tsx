// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState, type ReactNode } from "react";
import { Coins, ExternalLink, FileSearch, Gauge, Hash, Play, Timer } from "lucide-react";
import { Badge, Button, EmptyState, Field, Select, Table, toast, type Column } from "@/components/shell";
import { Segmented } from "@/components/ml/ui";
import type { ConfigCtx } from "../ConfigEditorFrame";
import { send, useDocAccess } from "../api";
import { ModelNotice } from "../projects/ModelNotice";
import { projectHref } from "../ProjectShell";
import type { DocumentRecord, ExtractOptions, ExtractionResult, ExtractionSchema, FieldResult } from "../types";
import { Card, ConfidenceBar, JsonBlock, Notice, PaneSkeleton, Stat, StatRow, StatusChip, fmtCost, fmtMs, fmtNum, fmtPct } from "../ui";
import { DocumentPicker } from "./DocumentPicker";
import { normalizeSchema, schemaIssues, schemaStats } from "./fieldModel";

type Engine = ExtractOptions["engine"];
const ENGINES: { value: Engine; label: string }[] = [
  { value: "auto", label: "Automatic: rules and a model when one is available" },
  { value: "rules", label: "Rules only: no model" },
  { value: "llm", label: "Model only" },
  { value: "hybrid", label: "Rules first, model for the rest" },
];

/** A value as a person reads it: amounts with their currency, yes and no, nested data as compact JSON. */
function formatValue(v: unknown): ReactNode {
  if (v === null || v === undefined || v === "") return <span className="text-[var(--faint)]">-</span>;
  if (typeof v === "boolean") return v ? "Yes" : "No";
  if (typeof v === "number") return v.toLocaleString(undefined, { maximumFractionDigits: 6 });
  if (typeof v === "string") return v;
  if (typeof v === "object" && !Array.isArray(v)) {
    const o = v as Record<string, unknown>;
    if ("amount" in o && "currency" in o) return `${typeof o.amount === "number" ? o.amount.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 6 }) : String(o.amount)} ${String(o.currency ?? "")}`.trim();
  }
  return <code className="font-mono text-[12px]">{JSON.stringify(v)}</code>;
}

/** The rows of an array field, one line per row with its columns. */
function ItemsTable({ field }: { field: FieldResult }) {
  const items = field.items ?? [];
  const columns = [...new Set(items.flatMap((i) => Object.keys(i.values)))];
  if (items.length === 0) return <span className="text-[var(--faint)]">No rows</span>;
  return (
    <details>
      <summary className="cursor-pointer text-[var(--accent-text)]">{items.length} {items.length === 1 ? "row" : "rows"}</summary>
      <div className="mt-1.5 max-h-56 overflow-auto rounded border border-[var(--line)]">
        <table className="w-full text-[12px]">
          <thead><tr>{columns.map((c) => <th key={c} scope="col" className="whitespace-nowrap border-b border-[var(--line)] px-2 py-1 text-left font-semibold text-[var(--muted)]">{c}</th>)}<th scope="col" className="border-b border-[var(--line)] px-2 py-1 text-right font-semibold text-[var(--muted)]">Confidence</th></tr></thead>
          <tbody>
            {items.map((row, i) => (
              <tr key={i}>
                {columns.map((c) => <td key={c} className="border-b border-[var(--divider)] px-2 py-1 align-top">{formatValue(row.values[c])}</td>)}
                <td className="border-b border-[var(--divider)] px-2 py-1 text-right"><ConfidenceBar compact value={row.confidence} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}

type Source = "draft" | "saved";

/** Runs the schema on a document and shows every field with its value, confidence, status and the quote it came from. The working draft runs without saving it. */
export function TryItTab({ ctx }: { ctx: ConfigCtx<ExtractionSchema> }) {
  const access = useDocAccess();
  const [doc, setDoc] = useState<DocumentRecord | null>(null);
  const [engine, setEngine] = useState<Engine>("auto");
  const [source, setSource] = useState<Source>("draft");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [out, setOut] = useState<{ result: ExtractionResult; document: DocumentRecord; label: string } | null>(null);

  const draft = useMemo(() => normalizeSchema(ctx.body), [ctx.body]);
  const problems = useMemo(() => schemaStats(draft, schemaIssues(draft)).errors, [draft]);
  // Without edits the draft is the saved version, so there is nothing to choose.
  const useDraft = ctx.dirty && source === "draft";
  const blocked = useDraft && (problems > 0 || ctx.errors.length > 0);
  const canRun = !!access?.run && !!doc && !busy && !blocked;

  async function run() {
    if (!doc) return;
    setBusy(true);
    setError(null);
    try {
      const result = await send<ExtractionResult>("POST", "/api/docintel/extract", {
        document_id: doc.id, project_id: ctx.projectId,
        schema: useDraft ? draft : { id: ctx.record.id, version: ctx.version },
        options: { engine }, reuse: false,
      }, true);
      setOut({ result, document: doc, label: useDraft ? "the working draft" : `version ${ctx.version}` });
      toast.success(`Extracted ${Object.keys(result.fields).length} fields from ${doc.filename}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "The extraction failed.");
    } finally {
      setBusy(false);
    }
  }

  const rows = out ? Object.values(out.result.fields) : [];
  const missing = new Set(out?.result.missing_required ?? []);
  const columns: Column<FieldResult>[] = [
    { key: "field", header: "Field", width: "20%", cell: (f) => <><div className="truncate font-mono text-[12px] font-medium" title={f.name}>{f.name}</div><div className="text-[11px] text-[var(--muted)]">{f.type}{missing.has(f.name) ? ", required and missing" : ""}</div></> },
    {
      key: "value", header: "Value", width: "28%",
      cell: (f) => (
        <div className="min-w-0 py-1 break-words">
          {f.items ? <ItemsTable field={f} /> : formatValue(f.normalized_value ?? f.value)}
          {f.validation_errors.length > 0 && <div className="mt-0.5 text-[11px] text-[var(--err)]">{f.validation_errors.join("; ")}</div>}
        </div>
      ),
    },
    { key: "confidence", header: "Confidence", width: "17%", cell: (f) => <ConfidenceBar value={f.status === "missing" ? null : f.confidence} /> },
    { key: "status", header: "Status", width: "12%", cell: (f) => <StatusChip status={f.status} /> },
    {
      key: "citation", header: "Where it was found", cell: (f) => {
        const c = f.citations[0];
        if (!c) return <span className="text-[var(--faint)]">-</span>;
        return (
          <div className="min-w-0 py-1">
            <div className="line-clamp-2 break-words text-[12px]" title={c.quote}>{c.quote ? `"${c.quote}"` : "-"}</div>
            <div className="text-[11px] text-[var(--muted)]">{c.page ? `Page ${c.page}` : ""}{c.page ? ", " : ""}{c.source}{c.grounded ? "" : ", not verified in the text"}</div>
          </div>
        );
      },
    },
  ];

  return (
    <div className="flex flex-col gap-4">
      <div className="grid items-start gap-4 xl:grid-cols-[minmax(320px,440px)_minmax(0,1fr)]">
        <Card title="Document" icon={<FileSearch />} hue="blue" hint="Drop a file or choose one that is already in this project.">
          <DocumentPicker projectId={ctx.projectId} value={doc} onChange={setDoc} disabled={busy} />
        </Card>
        <Card title="Run" icon={<Play />} hue="emerald" hint="The run is recorded in the project history. No version is saved.">
          <div className="flex flex-col gap-4">
            <ModelNotice />
            {ctx.dirty && (
              <Field label="Schema to run">
                <Segmented value={source} onChange={setSource} options={[{ value: "draft", label: "Working draft, unsaved" }, { value: "saved", label: `Saved version ${ctx.version}` }]} />
              </Field>
            )}
            {!ctx.dirty && <p className="text-[var(--muted)]">Runs version {ctx.version} of this schema.</p>}
            {blocked && <Notice tone="err">The working draft has problems that must be fixed first. See the Editor tab.</Notice>}
            <Field label="Engine">
              <Select value={engine} onChange={setEngine} aria-label="Engine" className="w-full" options={ENGINES} />
            </Field>
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="primary" icon={<Play />} loading={busy} disabled={!canRun} onClick={run}
                title={access && !access.run ? "Your role cannot run extractions" : !doc ? "Choose a document first" : undefined}>Run extraction</Button>
              {!doc && <span className="text-[12px] text-[var(--muted)]">Choose a document to run on.</span>}
              {doc && <span className="min-w-0 truncate text-[12px] text-[var(--muted)]">on {doc.filename}</span>}
            </div>
          </div>
        </Card>
      </div>

      {error && (
        <Notice tone="err">
          <div className="font-medium">The extraction failed</div>
          <div>{error}</div>
          <Button size="sm" className="mt-2" onClick={run} disabled={!canRun}>Retry</Button>
        </Notice>
      )}

      {busy ? <Card title="Extracting"><PaneSkeleton rows={6} /></Card>
        : !out ? (!error && <EmptyState compact art="search" title="No result yet" description="Run the schema on a document to see each field, how sure the extraction is, and the text it came from." />)
        : (
          <>
            <StatRow>
              <Stat label="Overall confidence" value={fmtPct(out.result.overall_confidence)} icon={<Gauge />} hue="emerald" tone={out.result.overall_confidence >= 0.85 ? "ok" : out.result.overall_confidence >= 0.6 ? "warn" : "err"} />
              <Stat label="Time" value={fmtMs(out.result.usage.total_ms)} icon={<Timer />} hue="blue" sub={`parse ${fmtMs(out.result.usage.parse_ms)}, model ${fmtMs(out.result.usage.llm_ms)}`} />
              <Stat label="Tokens" value={fmtNum(out.result.usage.tokens_in + out.result.usage.tokens_out)} icon={<Hash />} hue="violet" sub={`${fmtNum(out.result.usage.tokens_in)} in, ${fmtNum(out.result.usage.tokens_out)} out, ${out.result.usage.model_calls} ${out.result.usage.model_calls === 1 ? "call" : "calls"}`} />
              <Stat label="Cost" value={fmtCost(out.result.usage.cost_usd)} icon={<Coins />} hue="amber" sub={`${out.result.usage.pages} ${out.result.usage.pages === 1 ? "page" : "pages"}`} />
            </StatRow>
            <Card title="Result" hint={<>Of {out.label} on {out.document.filename}. Engine <Badge tone="neutral">{out.result.engine}</Badge>{out.result.model && <> model <Badge tone="info">{out.result.model}</Badge></>}</>}
              actions={<Button href={projectHref(ctx.projectId, "documents", out.document.id)} icon={<ExternalLink />}>Open in the viewer</Button>} flush>
              <div className="flex flex-col gap-3">
                {(out.result.missing_required.length > 0 || out.result.needs_review || out.result.warnings.length > 0) && (
                  <div className="flex flex-col gap-1.5 px-4">
                    {out.result.missing_required.length > 0 && <Notice tone="err">Required but not found: <span className="font-mono">{out.result.missing_required.join(", ")}</span></Notice>}
                    {out.result.needs_review && <Notice tone="warn">This result would be sent to review.</Notice>}
                    {out.result.warnings.map((w, i) => <Notice key={i} tone="warn">{w}</Notice>)}
                  </div>
                )}
                <Table columns={columns} rows={rows} rowKey={(f) => f.name} minWidth={760}
                  rowClassName={(f) => (missing.has(f.name) ? "bg-[var(--err-bg)]" : undefined)}
                  empty={<EmptyState compact art="list" title="The result has no fields" />} />
                <details className="px-4 pb-4">
                  <summary className="cursor-pointer text-[var(--muted)]">Raw result</summary>
                  <JsonBlock value={out.result} maxHeight={320} className="mt-2" />
                </details>
              </div>
            </Card>
          </>
        )}
    </div>
  );
}
