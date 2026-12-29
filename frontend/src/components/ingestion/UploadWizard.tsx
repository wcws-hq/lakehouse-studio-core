// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { CircleAlert, CircleCheck, ChevronDown, ChevronRight, CloudUpload, FileText, Files } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Field, IconTile, Input, Page, PageHeader, Select, Spinner, cx, toast } from "@/components/shell";
import { FlowHeader, FooterBar } from "./FlowHeader";
import { Notice, Section, SchedulePicker, TargetPicker, Toggle, fmtBytes, nameProblem, targetNote, useTargetCheck } from "./parts";
import { ExportMenu } from "@/components/export";
import { postFiles, type Progress } from "./upload";
import type { ColumnSpec, Run, Schedule, Target, UploadFormat, UploadInfo } from "./types";

const TYPES = ["VARCHAR", "BIGINT", "INTEGER", "SMALLINT", "DOUBLE", "FLOAT", "DECIMAL(18,3)", "BOOLEAN", "DATE", "TIMESTAMP", "TIMESTAMP WITH TIME ZONE", "TIME", "BLOB", "UUID", "JSON"];
const FORMATS: UploadFormat[] = ["csv", "tsv", "json", "jsonl", "parquet", "xlsx"];
const SUPPORTED = /\.(csv|tsv|txt|json|jsonl|ndjson|parquet|xlsx)(\.(gz|zst))?$/i;
const MAX_FILES = 10;
const MAX_BYTES = 2 * 1024 ** 3;

function snake(name: string): string {
  let s = name.trim().replace(/[^0-9a-zA-Z]+/g, "_").replace(/([a-z0-9])([A-Z])/g, "$1_$2").toLowerCase().replace(/^_+|_+$/g, "").replace(/_+/g, "_");
  if (!s) s = "col";
  return /^\d/.test(s) ? `_${s}` : s;
}

type Options = { delimiter: string | null; header: boolean; sheet: string | null };
type Col = ColumnSpec & { inferred_type: string };
function problemWithFiles(files: File[]): string | null {
  if (files.length === 0) return null;
  if (files.length > MAX_FILES) return `Upload up to ${MAX_FILES} files at a time. You chose ${files.length}.`;
  const bad = files.find((f) => !SUPPORTED.test(f.name));
  if (bad) return `'${bad.name}' is not a supported file type. Upload CSV, TSV, JSON, JSON Lines, Parquet or Excel (.xlsx) files.`;
  if (files.reduce((n, f) => n + f.size, 0) > MAX_BYTES) return "The files are larger than 2 GB in total. Put them in a folder and use the Folder source instead.";
  if (files.some((f) => f.size === 0)) return `'${files.find((f) => f.size === 0)?.name}' is empty.`;
  return null;
}

export default function UploadWizard() {
  const router = useRouter();
  const picker = useRef<HTMLInputElement>(null);
  const [drag, setDrag] = useState(false);
  const [progress, setProgress] = useState<Progress | null>(null);
  const [info, setInfo] = useState<UploadInfo | null>(null);
  const [format, setFormat] = useState<UploadFormat>("csv");
  const [options, setOptions] = useState<Options>({ delimiter: null, header: true, sheet: null });
  const [columns, setColumns] = useState<Col[]>([]);
  const [reinspecting, setReinspecting] = useState(false);
  const [advanced, setAdvanced] = useState(false);
  const [name, setName] = useState("");
  const [target, setTarget] = useState<Target>({ engine: "duckdb", schema_name: "main", table: "", prefix: "", mode: "create", keys: [] });
  const [schedule, setSchedule] = useState<Schedule | null>(null);
  const [saving, setSaving] = useState(false);
  const [run, setRun] = useState<{ pipelineId: number; run: Run } | null>(null);
  const { check, error: checkError } = useTargetCheck(target, info !== null);

  function adopt(next: Omit<UploadInfo, "token" | "files" | "size">) {
    setFormat(next.format);
    setOptions(next.options);
    setColumns(next.columns);
  }

  async function upload(files: File[]) {
    const bad = problemWithFiles(files);
    if (bad) { toast.error(bad); return; }
    setProgress({ sent: 0, total: files.reduce((n, f) => n + f.size, 0), phase: "sending" });
    try {
      const data = await postFiles<UploadInfo>("/api/ingestion/uploads", files, setProgress);
      setInfo(data);
      adopt(data);
      const first = data.files[0].name;
      setName(data.files.length === 1 ? `Upload ${first}` : `Upload ${first} and ${data.files.length - 1} more`);
      setTarget((t) => ({ ...t, table: snake(first.replace(/\.[^.]+(\.(gz|zst))?$/i, "")) }));
    } catch (e) { toast.error(e); }
    finally { setProgress(null); }
  }

  const reinspect = useCallback(async (token: string, fmt: UploadFormat, opts: Options) => {
    setReinspecting(true);
    try {
      const next = await api<Omit<UploadInfo, "token" | "files" | "size">>(`/api/ingestion/uploads/${token}/inspect`, {
        method: "POST", body: JSON.stringify({ format: fmt, delimiter: opts.delimiter, header: opts.header, sheet: opts.sheet }),
      });
      setInfo((cur) => (cur ? { ...cur, ...next } : cur));
      adopt(next);
    } catch (e) { toast.error(e); }
    finally { setReinspecting(false); }
  }, []);

  function changeOptions(fmt: UploadFormat, opts: Options) {
    setFormat(fmt); setOptions(opts);
    if (info) reinspect(info.token, fmt, opts);
  }

  const patchCol = (i: number, p: Partial<ColumnSpec>) => setColumns((cs) => cs.map((c, j) => (j === i ? { ...c, ...p } : c)));

  const included = columns.filter((c) => c.include);
  const dupes = new Set(included.filter((c, i) => included.findIndex((o) => o.name === c.name) !== i).map((c) => c.name));
  const note = targetNote(target, check, checkError);
  const problem = !info ? null
    : nameProblem("Schema", target.schema_name) ?? nameProblem("Table", target.table)
      ?? (note?.tone === "err" ? note.text : null)
      ?? (!name.trim() ? "Enter a pipeline name" : included.length === 0 ? "Select at least one column"
        : dupes.size > 0 ? `Column name '${[...dupes][0]}' is used twice`
          : target.mode === "merge" && target.keys.length === 0 ? "Choose the key columns for merge" : null);

  const creating = useRef(false);
  const create = useCallback(async () => {
    if (!info || creating.current) return;
    creating.current = true;
    setSaving(true);
    try {
      const res = await api<{ pipeline: { id: number }; run: Run }>(`/api/ingestion/uploads/${info.token}/pipeline`, {
        method: "POST",
        body: JSON.stringify({ name: name.trim(), format, options, columns: columns.map(({ source, name: n, type, include }) => ({ source, name: n, type, include })), target, schedule }),
      });
      setRun({ pipelineId: res.pipeline.id, run: res.run });
      toast.success("Pipeline created", { description: name.trim() });
    } catch (e) { toast.error(e); }
    finally { creating.current = false; setSaving(false); }
  }, [info, name, format, options, columns, target, schedule]);

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && info && !problem && !saving) { e.preventDefault(); create(); }
    };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [info, problem, saving, create]);

  async function discard() {
    if (info) await api(`/api/ingestion/uploads/${info.token}`, { method: "DELETE", quiet: true }).catch(() => undefined);
    router.push("/ingestion");
  }

  async function chooseOther() {
    if (info) await api(`/api/ingestion/uploads/${info.token}`, { method: "DELETE", quiet: true }).catch(() => undefined);
    setInfo(null); setColumns([]);
  }

  if (run) return <RunProgress pipelineId={run.pipelineId} initial={run.run} target={target} />;

  return (
    <div className="flex min-h-full flex-col p-4">
      <FlowHeader active="upload" engine={target.engine} onEngine={(engine) => setTarget({ ...target, engine })} />
      <div className="space-y-4 pb-8">
        {!info ? (
          <DropZone drag={drag} setDrag={setDrag} progress={progress} onFiles={upload} picker={picker} />
        ) : (
          <div className="grid grid-cols-1 gap-8 xl:grid-cols-[340px_minmax(0,1fr)]">
            <div className="space-y-6">
              <Section title={info.files.length === 1 ? "File" : `Files (${info.files.length})`}
                right={<Button variant="link" onClick={chooseOther}>Choose other files</Button>}>
                <ul className="divide-y divide-[var(--divider)] rounded-lg border border-[var(--line)] bg-[var(--bg)]">
                  {info.files.map((f) => (
                    <li key={f.name} className="flex items-center gap-2 px-3 py-2">
                      <IconTile icon={<FileText />} hue="emerald" size="sm" />
                      <span className="min-w-0 flex-1 truncate" title={f.name}>{f.name}</span>
                      <span className="shrink-0 text-[12px] text-[var(--muted)]">{fmtBytes(f.size)}</span>
                    </li>
                  ))}
                </ul>
                <p className="text-[12px] text-[var(--muted)]">{info.row_count.toLocaleString()} rows, {columns.length} columns, read as {format.toUpperCase()}.</p>
              </Section>

              <Section title="Destination">
                <TargetPicker kind="upload" value={target} onChange={setTarget} columns={included.map((c) => c.name)} check={check} checkError={checkError} hideEngine stacked />
              </Section>

              <Section title="Pipeline" hint="The upload is saved as a pipeline, so you can run it again or put it on a schedule.">
                <Field label="Name"><Input value={name} onChange={(e) => setName(e.target.value)} invalid={!name.trim()} /></Field>
                <SchedulePicker value={schedule} onChange={setSchedule} />
              </Section>
            </div>

            <div className="min-w-0 space-y-4">
              <div>
                <button type="button" aria-expanded={advanced} onClick={() => setAdvanced((a) => !a)} className="flex cursor-pointer items-center gap-1 font-semibold hover:text-[var(--accent-text)]">
                  {advanced ? <ChevronDown size={16} /> : <ChevronRight size={16} />}Advanced attributes
                </button>
                {advanced && (
                  <div className="mt-3 grid grid-cols-1 gap-4 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 md:grid-cols-3">
                    <Field label="Format">
                      <Select aria-label="Format" value={format} onChange={(v) => changeOptions(v as UploadFormat, options)} options={FORMATS.map((f) => ({ value: f, label: f.toUpperCase() }))} />
                    </Field>
                    {(format === "csv" || format === "tsv") && (
                      <Field label="Column separator" hint="Leave blank to detect it.">
                        <Input value={options.delimiter ?? ""} maxLength={4} placeholder={format === "tsv" ? "tab" : "auto"}
                          onChange={(e) => setOptions({ ...options, delimiter: e.target.value || null })} onBlur={() => changeOptions(format, options)}
                          onKeyDown={(e) => e.key === "Enter" && changeOptions(format, options)} />
                      </Field>
                    )}
                    {format === "xlsx" && (
                      <Field label="Sheet" hint="Leave blank for the first sheet.">
                        <Input value={options.sheet ?? ""} onChange={(e) => setOptions({ ...options, sheet: e.target.value || null })} onBlur={() => changeOptions(format, options)}
                          onKeyDown={(e) => e.key === "Enter" && changeOptions(format, options)} />
                      </Field>
                    )}
                    {(format === "csv" || format === "tsv" || format === "xlsx") && (
                      <div className="pt-6"><Toggle checked={options.header} onChange={(h) => changeOptions(format, { ...options, header: h })} label="First row is a header" /></div>
                    )}
                  </div>
                )}
              </div>

              <div>
                <div className="mb-2 flex items-center gap-2">
                  <h3 className="text-[13px] font-semibold">Table preview</h3>
                  {reinspecting && <span className="flex items-center gap-1.5 text-[var(--muted)]"><Spinner size={14} />Reading the files again</span>}
                </div>
                <PreviewTable info={info} columns={columns} dupes={dupes} onPatch={patchCol} dim={reinspecting} />
                <p className="mt-2 text-[12px] text-[var(--muted)]">
                  The first {info.sample.rows.length} rows as read from the file. Rename columns and choose their types in the header. A value that does not fit its type fails the run. Names are stored in lowercase with underscores.
                </p>
              </div>
            </div>
          </div>
        )}
      </div>
      <FooterBar note={problem ?? (info ? "Press Ctrl+Enter or Cmd+Enter to create the table" : undefined)}>
        <Button variant="link" onClick={discard}>Cancel</Button>
        {info && <Button variant="primary" disabled={!!problem || saving} loading={saving} onClick={create}>{target.mode === "create" ? "Create table" : target.mode === "replace" ? "Overwrite table" : target.mode === "append" ? "Append to table" : "Merge into table"}</Button>}
      </FooterBar>
    </div>
  );
}

function DropZone({ drag, setDrag, progress, onFiles, picker }: { drag: boolean; setDrag: (d: boolean) => void; progress: Progress | null; onFiles: (f: File[]) => void; picker: React.RefObject<HTMLInputElement | null> }) {
  const busy = progress !== null;
  const pct = progress && progress.total ? Math.min(100, Math.round((progress.sent / progress.total) * 100)) : 0;
  return (
    <>
      <div
        role="button" tabIndex={busy ? -1 : 0} aria-label="Drop files here or press Enter to browse"
        onKeyDown={(e) => { if (!busy && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); picker.current?.click(); } }}
        onDragOver={(e) => { e.preventDefault(); if (!busy) setDrag(true); }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => { e.preventDefault(); setDrag(false); const fs = [...e.dataTransfer.files]; if (!busy && fs.length) onFiles(fs); }}
        className={cx("mx-auto flex min-h-[380px] max-w-[874px] flex-col items-center justify-center gap-4 rounded-2xl border-2 border-dashed px-5 py-10 text-center outline-none transition-[border-color,background-color,box-shadow] focus-visible:border-[var(--focus)] focus-visible:shadow-[0_0_0_3px_var(--ring)]",
          drag ? "border-[var(--accent)] bg-[var(--accent-bg)] shadow-[0_0_40px_-12px_var(--accent)]" : "border-[var(--control-border)] bg-[var(--surface-1)] hover:border-[var(--muted)]")}>
        {busy ? (
          <div className="w-full max-w-[420px] space-y-3" aria-live="polite">
            <IconTile icon={<Files />} hue="blue" size="lg" glow className="mx-auto" />
            <div>{progress.phase === "sending" ? `Uploading ${pct}%` : "Reading the files and inferring the schema"}</div>
            <div className="h-1.5 overflow-hidden rounded-full bg-[var(--tag-bg)]" role="progressbar" aria-valuenow={progress.phase === "sending" ? pct : undefined} aria-valuemin={0} aria-valuemax={100}>
              <div className={cx("h-full rounded-full bg-[image:var(--grad-primary)]", progress.phase === "reading" && "animate-pulse")} style={{ width: progress.phase === "sending" ? `${pct}%` : "100%" }} />
            </div>
            <div className="text-[12px] text-[var(--muted)]">{fmtBytes(progress.sent)} of {fmtBytes(progress.total)}</div>
          </div>
        ) : (
          <>
            <IconTile icon={<CloudUpload />} hue="emerald" size="lg" glow />
            <div className="text-[16px] font-semibold leading-6">Drop one or more files here, or <button type="button" tabIndex={-1} onClick={() => picker.current?.click()} className="cursor-pointer text-[var(--link)] hover:underline">browse</button></div>
            <div className="flex flex-wrap justify-center gap-1.5" aria-label="Supported file formats">
              {["CSV", "TSV", "JSON", "JSON Lines", "Parquet", "Excel (.xlsx)"].map((f) => <Badge key={f}>{f}</Badge>)}
            </div>
            <div className="text-[var(--muted)]">Up to {MAX_FILES} files and 2 GB in total. gzip compressed files are fine.</div>
            <div className="text-[12px] text-[var(--muted)]">Files uploaded together must have the same columns and load into one table.</div>
          </>
        )}
        <input ref={picker} type="file" multiple hidden accept=".csv,.tsv,.txt,.json,.jsonl,.ndjson,.parquet,.xlsx,.gz,.zst"
          onChange={(e) => { const fs = [...(e.target.files ?? [])]; e.target.value = ""; if (fs.length) onFiles(fs); }} />
      </div>
      <p className="mx-auto max-w-[874px] text-[var(--muted)]">
        For larger files, or to keep loading new files as they arrive, use the <Link href="/ingestion/new/folder" className="text-[var(--link)] hover:underline">Folder source</Link>.
      </p>
    </>
  );
}

function PreviewTable({ info, columns, dupes, onPatch, dim }: { info: UploadInfo; columns: Col[]; dupes: Set<string>; onPatch: (i: number, p: Partial<ColumnSpec>) => void; dim: boolean }) {
  const byName = new Map(info.sample.columns.map((c, i) => [c, i]));
  return (
    <div className={cx(dim && "opacity-60")}>
      <div className="mb-1 flex justify-end">
        <ExportMenu variant="button" fileName="upload-preview" frame={() => ({ columns: info.sample.columns.map((name) => ({ name })), rows: info.sample.rows })} />
      </div>
    <div className="max-h-[560px] overflow-auto rounded-xl border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]">
      <table className="border-collapse text-[13px]">
        <thead className="sticky top-0 z-10 bg-[var(--surface-2)]">
          <tr>
            {columns.map((c, i) => (
              <th key={c.source + i} scope="col" className={cx("min-w-[190px] border-b border-r border-[var(--divider)] p-2 text-left align-top font-normal last:border-r-0", !c.include && "opacity-50")}>
                <div className="flex items-center gap-2">
                  <input type="checkbox" aria-label={`Include ${c.source}`} className="size-4 shrink-0 accent-[var(--accent)]" checked={c.include} onChange={(e) => onPatch(i, { include: e.target.checked })} />
                  <Input aria-label={`Name for ${c.source}`} wrapperClassName="min-w-0 flex-1" value={c.name} invalid={c.include && dupes.has(c.name)}
                    onChange={(e) => onPatch(i, { name: e.target.value })} onBlur={() => onPatch(i, { name: snake(c.name) })} />
                </div>
                <div className="mt-1.5 pl-6">
                  <Select aria-label={`Type of ${c.source}`} className="w-full" value={c.type} onChange={(v) => onPatch(i, { type: v })}
                    options={[...new Set([c.type, c.inferred_type, ...TYPES])].map((t) => ({ value: t, label: t === c.inferred_type ? `${t} (detected)` : t }))} />
                  {c.name !== c.source && <div className="mt-1 truncate text-[11px] text-[var(--muted)]" title={`In the file: ${c.source}`}>In file: {c.source}</div>}
                </div>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {info.sample.rows.map((r, ri) => (
            <tr key={ri} className="border-b border-[var(--divider)] last:border-b-0">
              {columns.map((c, ci) => {
                const v = r[byName.get(c.source) ?? -1];
                return (
                  <td key={c.source + ci} className={cx("max-w-[260px] truncate border-r border-[var(--divider)] px-2 py-1.5 last:border-r-0", !c.include && "opacity-40", v === null && "text-[var(--muted)]")}
                    title={v === null || v === undefined ? undefined : String(typeof v === "object" ? JSON.stringify(v) : v)}>
                    {v === null || v === undefined ? "null" : typeof v === "object" ? JSON.stringify(v) : String(v)}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
    </div>
  );
}

/** Shows the first run of a new pipeline until it finishes. */
function RunProgress({ pipelineId, initial, target }: { pipelineId: number; initial: Run; target: Target }) {
  const [run, setRun] = useState<Run>(initial);
  const [error, setError] = useState<string | null>(null);
  const [elapsed, setElapsed] = useState(0);
  useEffect(() => {
    if (run.status !== "running") return;
    const t = setInterval(() => {
      api<Run>(`/api/ingestion/runs/${run.id}`).then(setRun).catch((e: Error) => setError(e.message));
      setElapsed(Math.round((Date.now() - run.started_at) / 1000));
    }, 1000);
    return () => clearInterval(t);
  }, [run.id, run.status, run.started_at]);
  const t = run.tables[0];
  const path = `${target.schema_name}.${target.table}`;
  return (
    <Page>
      <PageHeader icon={run.status === "failed" ? <CircleAlert /> : run.status === "success" ? <CircleCheck /> : <Spinner />} iconHue={run.status === "failed" ? "rose" : run.status === "success" ? "emerald" : "blue"}
        title={run.status === "running" ? "Loading data" : run.status === "success" ? "Table ready" : "Load failed"} breadcrumb={[{ label: "Add data", href: "/ingestion" }, { label: "File upload" }]} />
      <div className="max-w-[760px] space-y-4">
        {error && <Notice tone="err">{error}</Notice>}
        {run.status === "running" && (
          <div className="space-y-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 shadow-[var(--shadow-card)]" aria-live="polite">
            <div className="flex items-center gap-2"><Spinner />Loading into <span className="mono">{target.engine}.{path}</span>{elapsed > 0 && <span className="text-[var(--muted)]">{elapsed}s</span>}</div>
            <div className="h-1.5 overflow-hidden rounded-full bg-[var(--tag-bg)]"><div className="h-full w-full animate-pulse rounded-full bg-[image:var(--grad-primary)]" /></div>
          </div>
        )}
        {run.status === "success" && (
          <div className="flex items-start gap-3 rounded-xl border border-[var(--accent-4-line)] bg-[var(--ok-bg)] p-4">
            <CircleCheck className="mt-0.5 shrink-0 text-[var(--ok)]" size={20} />
            <div>
              <div className="font-semibold">{t?.action === "created" ? "Table created" : t?.action === "appended" ? "Rows appended" : t?.action === "merged" ? "Rows merged" : "Table replaced"}</div>
              <div className="mt-1"><span className="mono">{target.engine}.{path}</span></div>
              <div className="mt-1 text-[var(--muted)]">{run.rows_loaded.toLocaleString()} rows loaded{run.duration_ms ? ` in ${(run.duration_ms / 1000).toFixed(1)} s` : ""}.</div>
            </div>
          </div>
        )}
        {run.status === "failed" && (
          <div className="flex items-start gap-3 rounded-xl border border-[var(--accent-6-line)] bg-[var(--err-bg)] p-4">
            <CircleAlert className="mt-0.5 shrink-0 text-[var(--err)]" size={20} />
            <div className="whitespace-pre-wrap break-words">{run.error ?? "The run failed"}</div>
          </div>
        )}
        <div className="flex flex-wrap gap-2">
          {run.status === "success" && t?.catalog && <Button variant="primary" href={`/catalog?obj=${t.catalog}/${t.schema}/${t.name}`}>View table</Button>}
          {run.status === "success" && target.engine === "duckdb" && <Button href={`/sql?query=${encodeURIComponent(`select * from "${target.schema_name}"."${target.table}" limit 100`)}`}>Query in SQL Editor</Button>}
          <Button href={`/ingestion/pipelines/${pipelineId}`}>View pipeline</Button>
          <Button variant="ghost" href="/ingestion">Back to Add data</Button>
          {run.status === "failed" && <Button variant="ghost" href="/ingestion/new/upload">Upload again</Button>}
        </div>
      </div>
    </Page>
  );
}
