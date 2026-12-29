// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { CircleAlert, CircleCheck, Play, TriangleAlert } from "lucide-react";
import { Button, Chip, Dialog, Field, Input, Select, TextArea, toast } from "@/components/shell";
import { TablePicker } from "@/components/quality/shared";
import { Toggle } from "@/components/ingestion/parts";
import { send, useFetch } from "../api";
import { useProjectCtx } from "../ProjectShell";
import type { BatchRecord, BatchSource, ConfigRef } from "../types";
import { ConfigRefPicker, cleanRef } from "../ConfigRefPicker";
import { NumField } from "../evaluation/shared";
import { VolumeFolderPicker } from "./VolumeFolderPicker";

type Kind = "volume" | "table" | "paths";
const KINDS: { value: Kind; label: string; hint: string }[] = [
  { value: "volume", label: "Volume folder", hint: "Every matching file under a folder of a catalog volume." },
  { value: "table", label: "Table column", hint: "The files named in one column of a table (volume paths or URLs)." },
  { value: "paths", label: "List of paths", hint: "Volume paths or URLs you type or paste, one per line." },
];

type ColumnInfo = { name: string; type: string };

/** Picks a table and the column of it that holds file locations. */
function TableSource({ table, column, where, onTable, onColumn, onWhere }: { table: string; column: string; where: string; onTable: (t: string) => void; onColumn: (c: string) => void; onWhere: (w: string) => void }) {
  const [, schema, name] = table.split(".");
  const columns = useFetch<ColumnInfo[]>(table && schema && name ? `/api/catalog/columns?schema=${encodeURIComponent(schema)}&table=${encodeURIComponent(name)}` : null);
  const names = (columns.data ?? []).map((c) => c.name);
  // A table's likely path column is chosen once its columns are known.
  useEffect(() => {
    if (columns.data && !columns.data.some((c) => c.name === column)) {
      const guess = columns.data.find((c) => /(path|url|uri|file)/i.test(c.name)) ?? columns.data[0];
      onColumn(guess?.name ?? "");
    }
  }, [columns.data, column, onColumn]);
  return (
    <div className="grid gap-4 md:grid-cols-2">
      <div className="flex flex-col gap-1">
        <span className="font-medium">Table</span>
        <TablePicker value={table} onChange={(t) => { onTable(t); onColumn(""); }} className="w-full" />
      </div>
      <div className="flex flex-col gap-1">
        <span className="font-medium">Column with the file location</span>
        <Select aria-label="Column with the file location" value={column || null} onChange={onColumn} disabled={names.length === 0} placeholder={table ? "Choose a column" : "Choose a table first"} className="w-full"
          options={(columns.data ?? []).map((c) => ({ value: c.name, label: c.name, description: c.type }))} />
        {columns.error && <span role="alert" className="text-[12px] text-[var(--err)]">{columns.error}</span>}
      </div>
      <div className="md:col-span-2">
        <Field label="Row filter" hint="Optional SQL condition, for example region = 'EU'. Only matching rows are processed.">
          <Input value={where} onChange={(e) => onWhere(e.target.value)} placeholder="No filter" spellCheck={false} className="font-mono text-[12px]" />
        </Field>
      </div>
    </div>
  );
}

/**
 * Starts a batch: where the documents come from, which schema, taxonomy and policy process them, and the limits (concurrency, rate, retries,
 * stop on errors). The summary at the bottom lists what blocks the start and what the batch will do.
 */
export function NewBatchDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (batch: BatchRecord) => void }) {
  const { project } = useProjectCtx();
  const [name, setName] = useState("");
  const [kind, setKind] = useState<Kind>("volume");
  const [volumePath, setVolumePath] = useState("");
  const [pattern, setPattern] = useState("*");
  const [recursive, setRecursive] = useState(true);
  const [table, setTable] = useState("");
  const [column, setColumn] = useState("");
  const [where, setWhere] = useState("");
  const [pathsText, setPathsText] = useState("");
  const [skipProcessed, setSkipProcessed] = useState(true);
  const [schemaRef, setSchemaRef] = useState<ConfigRef | null>(null);
  const [taxonomyRef, setTaxonomyRef] = useState<ConfigRef | null>(null);
  const [policyRef, setPolicyRef] = useState<ConfigRef | null>(null);
  const [dryRun, setDryRun] = useState(false);
  const [concurrency, setConcurrency] = useState<number | null>(2);
  const [rate, setRate] = useState<number | null>(null);
  const [attempts, setAttempts] = useState<number | null>(3);
  const [maxItems, setMaxItems] = useState<number | null>(null);
  const [stopPct, setStopPct] = useState<number | null>(null);
  const [autoResume, setAutoResume] = useState(true);
  const [busy, setBusy] = useState(false);

  const paths = pathsText.split("\n").map((p) => p.trim()).filter(Boolean);
  const problems: string[] = [];
  if (kind === "volume") {
    if (!volumePath) problems.push("Choose the volume folder to read.");
    if (!pattern.trim()) problems.push("Enter a file pattern, for example *.pdf.");
  } else if (kind === "table") {
    if (!table) problems.push("Choose the table to read.");
    else if (!column) problems.push("Choose the column that holds the file locations.");
  } else if (paths.length === 0) problems.push("List at least one path or URL.");
  const whole = (v: number | null, lo: number, hi?: number) => v !== null && Number.isInteger(v) && v >= lo && (hi === undefined || v <= hi);
  if (!whole(concurrency, 1, 16)) problems.push("Concurrency must be a whole number from 1 to 16.");
  if (!whole(attempts, 1, 8)) problems.push("Attempts per document must be a whole number from 1 to 8.");
  if (rate !== null && !whole(rate, 1)) problems.push("The rate limit must be a whole number of at least 1 per minute.");
  if (maxItems !== null && !whole(maxItems, 1)) problems.push("The item limit must be a whole number of at least 1.");
  if (stopPct !== null && (stopPct < 0 || stopPct > 100)) problems.push("The error rate that stops the batch must be between 0 and 100 percent.");

  const settings = project.settings;
  const warnings: string[] = [];
  const hasSchema = !!(schemaRef ?? settings.default_schema);
  const hasTaxonomy = !!(taxonomyRef ?? settings.default_taxonomy);
  if (!hasSchema && !hasTaxonomy) warnings.push("No schema or taxonomy is chosen here or set as a project default, so documents are only parsed.");
  if (dryRun) warnings.push("Dry run: decisions are simulated and no actions (webhooks, writes, notifications) are performed.");

  const sourceText = kind === "volume" ? `${pattern.trim() || "*"} in ${volumePath || "the chosen folder"}${recursive ? " and its subfolders" : ""}`
    : kind === "table" ? `column ${column || "?"} of ${table || "the chosen table"}` : `${paths.length} listed path${paths.length === 1 ? "" : "s"}`;
  const valid = problems.length === 0;

  async function start() {
    setBusy(true);
    try {
      const source: BatchSource = kind === "volume" ? { kind, path: volumePath, recursive, pattern: pattern.trim() || "*", skip_processed: skipProcessed }
        : kind === "table" ? { kind, table, column, ...(where.trim() ? { where: where.trim() } : {}), skip_processed: skipProcessed }
        : { kind, paths, skip_processed: skipProcessed };
      const options = { dry_run: dryRun, ...(cleanRef(schemaRef) ? { schema_ref: cleanRef(schemaRef) } : {}), ...(cleanRef(taxonomyRef) ? { taxonomy_ref: cleanRef(taxonomyRef) } : {}), ...(cleanRef(policyRef) ? { policy_ref: cleanRef(policyRef) } : {}) };
      const made = await send<BatchRecord>("POST", "/api/docintel/batches", {
        project_id: project.id, name: name.trim(), source, options, concurrency, rate_per_minute: rate, max_attempts: attempts, max_items: maxItems,
        stop_on_error_rate: stopPct === null ? null : stopPct / 100, auto_resume: autoResume,
      });
      toast.success(`Started batch ${made.name || made.id}`);
      onCreated(made);
    } catch { setBusy(false); }
  }

  return (
    <Dialog title="New batch" width={780} onClose={() => { if (!busy) onClose(); }}
      description="Process many documents through this project with progress, retries and limits."
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" icon={<Play />} loading={busy} disabled={!valid} onClick={start}>Start batch</Button></>}>
      <div className="flex flex-col gap-5">
        <Field label="Name" hint="Optional. Shown in the batch list."><Input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} placeholder="For example: October invoices" autoFocus /></Field>

        <section aria-label="Source" className="flex flex-col gap-3">
          <div>
            <div className="font-medium">Source</div>
            <div className="text-[12px] text-[var(--muted)]">{KINDS.find((k) => k.value === kind)?.hint}</div>
          </div>
          <div role="group" aria-label="Kind of source" className="flex flex-wrap gap-2">
            {KINDS.map((k) => <Chip key={k.value} selected={kind === k.value} onClick={() => setKind(k.value)}>{k.label}</Chip>)}
          </div>
          {kind === "volume" && (
            <>
              <VolumeFolderPicker value={volumePath} onChange={setVolumePath} />
              <div className="grid gap-4 md:grid-cols-2">
                <Field label="File pattern" hint="A glob on the file name, for example *.pdf or invoice-*.png."><Input value={pattern} onChange={(e) => setPattern(e.target.value)} spellCheck={false} className="font-mono text-[12px]" /></Field>
                <div className="flex items-end pb-1"><Toggle checked={recursive} onChange={setRecursive} label="Include subfolders" /></div>
              </div>
            </>
          )}
          {kind === "table" && <TableSource table={table} column={column} where={where} onTable={setTable} onColumn={setColumn} onWhere={setWhere} />}
          {kind === "paths" && (
            <Field label="Paths or URLs" hint={`${paths.length} listed. Volume paths look like catalog.schema.volume/folder/file.pdf.`}>
              <TextArea value={pathsText} onChange={(e) => setPathsText(e.target.value)} rows={5} spellCheck={false} className="font-mono text-[12px]" placeholder={"main.default.docs/inbox/a.pdf\nhttps://example.com/b.pdf"} />
            </Field>
          )}
          <Toggle checked={skipProcessed} onChange={setSkipProcessed} label="Skip documents already processed" hint="A file whose content already has a result for the same versions is not processed again." />
        </section>

        <section aria-label="Processing" className="flex flex-col gap-3 border-t border-[var(--divider)] pt-4">
          <div>
            <div className="font-medium">Processing</div>
            <div className="text-[12px] text-[var(--muted)]">Leave a choice on Project default to use the setting of the project.</div>
          </div>
          <div className="grid gap-4 md:grid-cols-3">
            <ConfigRefPicker kind="schema" projectId={project.id} value={schemaRef} onChange={setSchemaRef} noneLabel="Project default" />
            <ConfigRefPicker kind="taxonomy" projectId={project.id} value={taxonomyRef} onChange={setTaxonomyRef} noneLabel="Project default" />
            <ConfigRefPicker kind="policy" projectId={project.id} value={policyRef} onChange={setPolicyRef} noneLabel="Project default" />
          </div>
          <Toggle checked={dryRun} onChange={setDryRun} label="Dry run" hint="Run the decision policy without performing its actions." />
        </section>

        <section aria-label="Limits" className="flex flex-col gap-3 border-t border-[var(--divider)] pt-4">
          <div className="font-medium">Limits</div>
          <div className="grid gap-4 md:grid-cols-3">
            <NumField label="Concurrency" hint="Documents processed at once (1 to 16)." min={1} max={16} step={1} value={concurrency} onChange={setConcurrency} placeholder="2" />
            <NumField label="Rate limit" suffix="per min" hint="Most documents started per minute." min={1} step={1} value={rate} onChange={setRate} placeholder="No limit" />
            <NumField label="Attempts per document" hint="Failed documents are retried (1 to 8)." min={1} max={8} step={1} value={attempts} onChange={setAttempts} placeholder="3" />
            <NumField label="Item limit" hint="Stop after this many documents." min={1} step={1} value={maxItems} onChange={setMaxItems} placeholder="All" />
            <NumField label="Pause when failures exceed" suffix="%" hint="Checked after the first 20 documents." min={0} max={100} step={1} value={stopPct} onChange={setStopPct} placeholder="Never" />
          </div>
          <Toggle checked={autoResume} onChange={setAutoResume} label="Continue after a server restart" hint="An interrupted batch resumes by itself when the API starts again." />
        </section>

        <section aria-label="Summary" aria-live="polite" className="flex flex-col gap-1.5 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2.5">
          {problems.map((p) => <div key={p} className="flex items-start gap-2 text-[var(--err)]"><CircleAlert size={16} aria-hidden className="mt-0.5 shrink-0" />{p}</div>)}
          {warnings.map((w) => <div key={w} className="flex items-start gap-2 text-[var(--warn)]"><TriangleAlert size={16} aria-hidden className="mt-0.5 shrink-0" />{w}</div>)}
          {valid && (
            <div className="flex items-start gap-2 text-[var(--ok)]">
              <CircleCheck size={16} aria-hidden className="mt-0.5 shrink-0" />
              <span className="text-[var(--text)]">Ready: will process {sourceText}{skipProcessed ? ", skipping documents already processed" : ""}, {concurrency} at a time{rate ? `, at most ${rate} per minute` : ""}, up to {attempts} attempt{attempts === 1 ? "" : "s"} each{maxItems ? `, stopping after ${maxItems}` : ""}{stopPct !== null ? `, pausing above ${stopPct}% failures` : ""}.</span>
            </div>
          )}
        </section>
      </div>
    </Dialog>
  );
}
