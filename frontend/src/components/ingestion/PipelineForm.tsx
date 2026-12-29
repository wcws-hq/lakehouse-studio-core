// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { Check, CircleCheck, Pencil } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Field, Input, Page, PageHeader, Select, Spinner, TextArea, cx, toast } from "@/components/shell";
import { DEFAULT_RETRY, retryErrors, retrySummary, type RetryPolicy } from "@/components/retry/RetryPolicyEditor";
import { errorMessage } from "@/components/workspace/ui";
import ResultTable from "@/components/workspace/ResultTable";
import { Segmented, useFetch } from "@/components/jobs/ui";
import { FlowHeader, FooterBar } from "./FlowHeader";
import { KIND_HUE, KIND_ICON } from "./kinds";
import { Grid, KeyValueEditor, Notice, RetrySection, Section, SchedulePicker, TargetPicker, Toggle, fmtBytes, nameProblem, targetNote, useTargetCheck } from "./parts";
import { SOURCES } from "./connectors";
import {
  KIND_LABEL, describeSchedule, type Capabilities, type DatabaseSource, type FilesSource, type Kind, type PipelineDetail, type RestSource, type Sample, type Schedule, type Target,
} from "./types";

const EMPTY_DB: DatabaseSource = {
  dialect: "postgresql", host: "127.0.0.1", port: 5432, database: "", username: "", password: "", tables: [],
  max_parallel: 5, split_threshold_rows: 5_000_000, chunk_rows: 1_000_000, chunk_megabytes: 256,
};
const MAX_PARALLEL = 16; // what the server lets an owner choose; an administrator can raise it (LAKEHOUSE_INGEST_MAX_PARALLEL), and the server answers if this is too much
const EMPTY_REST: RestSource = {
  base_url: "", path: "", method: "GET", auth: { type: "none", token: "", name: "", api_key: "", location: "header", username: "", password: "" }, headers: {}, params: {},
  data_selector: "", paginator: { type: "auto", next_url_path: "", cursor_path: "", cursor_param: "cursor", limit: 100, limit_param: "limit", offset_param: "offset", page_param: "page", base_page: 1, total_path: "" },
  incremental: null, max_pages: null,
};
const EMPTY_FILES: FilesSource = {
  location: "", glob: "**/*.csv", format: "csv", delimiter: null, header: true, sheet: null, incremental: true,
  credentials: { aws_access_key_id: "", aws_secret_access_key: "", endpoint_url: "", region_name: "" },
};
const DEFAULT_PORT: Record<string, number | null> = { postgresql: 5432, mysql: 3306, sqlite: null };

type Source = DatabaseSource | RestSource | FilesSource;

function defaults(kind: Kind, dialect?: string): { source: Source; target: Target } {
  const target: Target = { engine: "duckdb", schema_name: "main", table: kind === "database" ? null : "", prefix: "", mode: "append", keys: [] };
  if (kind === "database") {
    const d = dialect === "mysql" || dialect === "sqlite" ? dialect : "postgresql";
    return { source: { ...EMPTY_DB, dialect: d, port: DEFAULT_PORT[d], host: d === "sqlite" ? "" : EMPTY_DB.host }, target };
  }
  return { source: kind === "rest" ? EMPTY_REST : EMPTY_FILES, target };
}

/** Paths whose value is a secret. The API never returns them, and a blank value keeps the stored one. */
const SECRET_PATHS: Record<string, string[][]> = {
  database: [["password"]],
  rest: [["auth", "token"], ["auth", "api_key"], ["auth", "password"]],
  cloud: [["credentials", "aws_secret_access_key"]],
};

function redact<T>(value: T, kind: Kind): T {
  const out = structuredClone(value) as Record<string, unknown>;
  for (const path of SECRET_PATHS[kind] ?? []) {
    let cur = out as Record<string, unknown> | undefined;
    for (const p of path.slice(0, -1)) cur = cur?.[p] as Record<string, unknown> | undefined;
    if (cur && path[path.length - 1] in cur) cur[path[path.length - 1]] = "";
  }
  return out as T;
}

function pickSecrets(from: Source, into: Source, kind: Kind): Source {
  const out = structuredClone(into) as Record<string, unknown>;
  for (const path of SECRET_PATHS[kind] ?? []) {
    let src = from as unknown as Record<string, unknown> | undefined;
    let dst = out as Record<string, unknown> | undefined;
    for (const p of path.slice(0, -1)) { src = src?.[p] as Record<string, unknown> | undefined; dst = dst?.[p] as Record<string, unknown> | undefined; }
    const last = path[path.length - 1];
    if (src && dst && !dst[last]) dst[last] = src[last];
  }
  return out as unknown as Source;
}

async function savePipeline(existing: PipelineDetail | undefined, body: Record<string, unknown>, runAfter: boolean): Promise<number> {
  const json = JSON.stringify(body);
  const p = existing
    ? await api<{ id: number }>(`/api/ingestion/pipelines/${existing.id}`, { method: "PUT", body: json })
    : await api<{ id: number }>("/api/ingestion/pipelines", { method: "POST", body: json });
  toast.success(existing ? "Pipeline saved" : "Pipeline created", { description: String(body.name) });
  if (runAfter) {
    await api(`/api/ingestion/pipelines/${p.id}/run`, { method: "POST" });
    toast.success("Run started", { description: String(body.name) });
  }
  return p.id;
}

export default function PipelineForm({ kind, existing, dialect }: { kind: Kind; existing?: PipelineDetail; dialect?: string }) {
  return kind === "cloud" || kind === "folder" ? <StorageForm kind={kind} existing={existing} /> : <StepperForm kind={kind as "database" | "rest"} existing={existing} dialect={dialect} />;
}

// ---------- folder and S3: one page ----------

type FilesPreview = { files: { path: string; size: number; modified: string }[]; total: number; capped: boolean; columns: { source: string; type: string }[]; sample: Sample | null; inspected_file?: string };

function StorageForm({ kind, existing }: { kind: "cloud" | "folder"; existing?: PipelineDetail }) {
  const router = useRouter();
  const init = useMemo(() => defaults(kind), [kind]);
  const [name, setName] = useState(existing?.name ?? "");
  const [source, setSource] = useState<FilesSource>((existing?.source as unknown as FilesSource) ?? (init.source as FilesSource));
  const [target, setTarget] = useState<Target>(existing?.target ?? init.target);
  const [schedule, setSchedule] = useState<Schedule | null>(existing?.schedule ?? null);
  const [retry, setRetry] = useState<RetryPolicy>(existing?.retry ?? DEFAULT_RETRY);
  const [notify, setNotify] = useState(existing?.notify_on_retry ?? false);
  const [columns, setColumns] = useState<string[]>([]);
  const [saving, setSaving] = useState<"save" | "run" | null>(null);
  const busy = useRef(false);
  const { check, error: checkError } = useTargetCheck(target);
  const secretsSet = existing?.secrets_set ?? [];
  const note = targetNote(target, check, checkError);
  const folder = kind === "folder";

  const problem = nameProblem("Schema", target.schema_name) ?? nameProblem("Table", target.table) ?? (note?.tone === "err" ? note.text : null)
    ?? (!source.location.trim() ? (folder ? "Enter the folder path" : "Enter the bucket URL") : !name.trim() ? "Enter a pipeline name"
      : target.mode === "merge" && target.keys.length === 0 ? "Choose the key columns for merge" : (retryErrors(retry)[0] ?? null));

  async function save(runAfter: boolean) {
    if (busy.current) return;
    busy.current = true;
    setSaving(runAfter ? "run" : "save");
    try {
      const id = await savePipeline(existing, { name: name.trim(), kind, source, target, schedule, retry, notify_on_retry: notify }, runAfter);
      router.push(`/ingestion/pipelines/${id}`);
    } catch (e) { toast.error(e); busy.current = false; setSaving(null); }
  }

  return (
    <div className="flex min-h-full flex-col p-4">
      {existing ? (
        <PageHeader className="mb-5" icon={<Pencil />} iconHue={KIND_HUE[kind]} title={`Edit ${existing.name}`}
          breadcrumb={[{ label: "Ingestion pipelines", href: "/ingestion/pipelines" }, { label: existing.name, href: `/ingestion/pipelines/${existing.id}` }, { label: "Edit" }]} />
      ) : (
        <FlowHeader active={kind} engine={target.engine} onEngine={(engine) => setTarget({ ...target, engine })} />
      )}
      <div className="max-w-[880px] space-y-4 pb-8">
        <FilesSection kind={kind} value={source} onChange={setSource} pipelineId={existing?.id ?? null} secretSet={secretsSet.includes("credentials.aws_secret_access_key")} onColumns={setColumns} />
        <Section title="Destination">
          <TargetPicker kind={kind} value={target} onChange={setTarget} columns={columns} check={check} checkError={checkError} hideEngine={!existing} />
        </Section>
        <Section title="Pipeline">
          <Field label="Name"><Input value={name} onChange={(e) => setName(e.target.value)} placeholder={`My ${KIND_LABEL[kind].toLowerCase()} pipeline`} wrapperClassName="w-full max-w-[420px]" invalid={!!name && !name.trim()} /></Field>
          <SchedulePicker value={schedule} onChange={setSchedule} />
        </Section>
        <RetrySection retry={retry} onRetry={setRetry} notify={notify} onNotify={setNotify} />
      </div>
      <FooterBar note={problem}>
        <Button variant="link" href={existing ? `/ingestion/pipelines/${existing.id}` : "/ingestion"}>Cancel</Button>
        <Button disabled={!!problem || saving !== null} loading={saving === "save"} onClick={() => save(false)}>{existing ? "Save" : "Create pipeline"}</Button>
        <Button variant="primary" disabled={!!problem || saving !== null} loading={saving === "run"} onClick={() => save(true)}>{existing ? "Save and run" : "Create and run"}</Button>
      </FooterBar>
    </div>
  );
}

function FilesSection({ kind, value, onChange, pipelineId, secretSet, onColumns }: { kind: "cloud" | "folder"; value: FilesSource; onChange: (v: FilesSource) => void; pipelineId: number | null; secretSet: boolean; onColumns: (c: string[]) => void }) {
  const caps = useFetch<Capabilities>("/api/ingestion/capabilities");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [preview, setPreview] = useState<FilesPreview | null>(null);
  const set = (p: Partial<FilesSource>) => onChange({ ...value, ...p });
  const isS3 = value.location.startsWith("s3://");
  const provider = caps.data?.cloud_providers.find((p) => value.location.startsWith(p.scheme));
  const folder = kind === "folder";

  async function run() {
    if (!value.location.trim()) return;
    setBusy(true); setError(null);
    try {
      const res = await api<FilesPreview>("/api/ingestion/files/preview", { method: "POST", quiet: true, body: JSON.stringify({ kind, source: value, pipeline_id: pipelineId }) });
      setPreview(res);
      onColumns(["_source_file", "_source_modified", ...res.columns.map((c) => c.source)]);
    } catch (e) { setError(errorMessage(e)); setPreview(null); }
    finally { setBusy(false); }
  }

  return (
    <>
      <Section title={folder ? "Folder" : "Bucket"}
        hint={folder ? "Files are read in place from a folder on the machine running the API." : "Reads files from a bucket. Credentials are stored on this machine and never shown again."}>
        {error && <Notice tone="err">{error}</Notice>}
        <div className="flex items-end gap-2">
          <Field label={folder ? "Folder path" : "Bucket URL"} hint={folder ? "Absolute path, for example /Users/me/incoming" : "For example s3://my-bucket/exports"} className="w-full max-w-[420px]">
            <Input aria-label={folder ? "Folder path" : "Bucket URL"} value={value.location} onChange={(e) => set({ location: e.target.value })} onKeyDown={(e) => e.key === "Enter" && run()}
              placeholder={folder ? "/Users/me/incoming" : "s3://my-bucket/exports"} />
          </Field>
          <Button onClick={run} disabled={busy || !value.location.trim()} loading={busy} className="mb-[22px]">Preview files</Button>
        </div>
        {!folder && provider && !provider.available && <Notice tone="warn">{provider.label} is not available: {provider.hint}</Notice>}
        {!folder && value.location && !provider && <Notice tone="warn">Use a bucket URL that starts with s3://, gs:// or az://.</Notice>}
        {!folder && isS3 && (
          <Grid>
            <Field label="Access key ID" hint="Leave blank to use the default AWS credential chain."><Input value={value.credentials.aws_access_key_id} onChange={(e) => set({ credentials: { ...value.credentials, aws_access_key_id: e.target.value } })} autoComplete="off" /></Field>
            <Field label="Secret access key" hint={secretSet ? "A key is stored. Leave blank to keep it." : undefined}><Input type="password" autoComplete="new-password" value={value.credentials.aws_secret_access_key} onChange={(e) => set({ credentials: { ...value.credentials, aws_secret_access_key: e.target.value } })} /></Field>
            <Field label="Endpoint URL" hint="Only for S3 compatible stores such as MinIO."><Input value={value.credentials.endpoint_url} onChange={(e) => set({ credentials: { ...value.credentials, endpoint_url: e.target.value } })} /></Field>
            <Field label="Region"><Input value={value.credentials.region_name} onChange={(e) => set({ credentials: { ...value.credentials, region_name: e.target.value } })} /></Field>
          </Grid>
        )}
      </Section>

      <Section title="Files">
        <Grid>
          <Field label="File pattern" hint="Glob relative to the location. ** matches subfolders."><Input value={value.glob} onChange={(e) => set({ glob: e.target.value })} onKeyDown={(e) => e.key === "Enter" && run()} /></Field>
          <Field label="File format">
            <Select aria-label="File format" value={value.format} onChange={(v) => set({ format: v as FilesSource["format"] })} options={["csv", "tsv", "json", "jsonl", "parquet", "xlsx"].map((f) => ({ value: f, label: f.toUpperCase() }))} />
          </Field>
          {(value.format === "csv" || value.format === "tsv") && <Field label="Column separator" hint="Leave blank to detect."><Input maxLength={4} value={value.delimiter ?? ""} onChange={(e) => set({ delimiter: e.target.value || null })} /></Field>}
          {value.format === "xlsx" && <Field label="Sheet" hint="Leave blank for the first sheet."><Input value={value.sheet ?? ""} onChange={(e) => set({ sheet: e.target.value || null })} /></Field>}
        </Grid>
        {(value.format === "csv" || value.format === "tsv" || value.format === "xlsx") && <Toggle checked={value.header} onChange={(header) => set({ header })} label="First row is a header" />}
        <Toggle checked={value.incremental} onChange={(incremental) => set({ incremental })} label="Only new and changed files" hint="Remembers the newest modification time it has read. Needs append or merge mode." />
      </Section>

      {preview && (
        <Section title="Matching files" hint={`${preview.total.toLocaleString()}${preview.capped ? "+" : ""} file${preview.total === 1 ? "" : "s"} match`}>
          {preview.total === 0 && <Notice tone="warn">No files match yet. {folder ? "The pipeline can still be saved and will pick up files as they arrive." : "Check the bucket URL and pattern."}</Notice>}
          {preview.files.length > 0 && (
            <>
              <div className="max-h-44 overflow-auto rounded-lg border border-[var(--line)] bg-[var(--bg)]">
                {preview.files.map((f) => (
                  <div key={f.path} className="flex justify-between gap-4 border-b border-[var(--divider)] px-3 py-1.5 last:border-b-0"><span className="mono truncate">{f.path}</span><span className="shrink-0 text-[var(--muted)]">{fmtBytes(f.size)}</span></div>
                ))}
              </div>
              {preview.sample && (
                <div>
                  <div className="mb-1.5 font-semibold">Schema read from {preview.inspected_file}</div>
                  <ResultTable columns={preview.sample.columns} rows={preview.sample.rows} maxHeight={220} />
                </div>
              )}
              <p className="text-[12px] text-[var(--muted)]">Two columns are added to every row: _source_file and _source_modified.</p>
            </>
          )}
        </Section>
      )}
    </>
  );
}

// ---------- database and REST: stepper ----------

const STEPS = ["Connection", "Ingestion setup", "Source", "Destination", "Schedule"] as const;

type SourceTable = { schema: string | null; name: string; columns: { name: string; type: string }[]; primary_key: string[] };

function StepperForm({ kind, existing, dialect }: { kind: "database" | "rest"; existing?: PipelineDetail; dialect?: string }) {
  const router = useRouter();
  const caps = useFetch<Capabilities>("/api/ingestion/capabilities");
  const init = useMemo(() => defaults(kind, dialect), [kind, dialect]);
  const [name, setName] = useState(existing?.name ?? "");
  const [source, setSource] = useState<Source>((existing?.source as unknown as Source) ?? init.source);
  const [target, setTarget] = useState<Target>(existing?.target ?? init.target);
  const [schedule, setSchedule] = useState<Schedule | null>(existing?.schedule ?? null);
  const [retry, setRetry] = useState<RetryPolicy>(existing?.retry ?? DEFAULT_RETRY);
  const [notify, setNotify] = useState(existing?.notify_on_retry ?? false);
  const [step, setStep] = useState(0);
  const [view, setView] = useState<"wizard" | "json">("wizard");
  const [json, setJson] = useState("");
  const [saving, setSaving] = useState<"save" | "run" | null>(null);
  const busy = useRef(false);
  const [tables, setTables] = useState<SourceTable[] | null>(null);
  const [connected, setConnected] = useState(existing !== undefined);
  const { check, error: checkError } = useTargetCheck(target, kind === "rest");
  const secretsSet = existing?.secrets_set ?? [];
  const db = kind === "database" ? (source as DatabaseSource) : null;
  const rest = kind === "rest" ? (source as RestSource) : null;
  const dialectInfo = db ? caps.data?.dialects.find((d) => d.value === db.dialect) : undefined;
  const sourceTitle = db ? (SOURCES.find((s) => s.dialect === db.dialect)?.title ?? "database") : "a REST API";
  const note = kind === "rest" ? targetNote(target, check, checkError) : null;

  const stepProblem = (i: number): string | null => {
    if (i === 0) {
      if (db) {
        if (dialectInfo && !dialectInfo.available) return dialectInfo.hint;
        if (db.dialect === "sqlite" ? !db.database.trim() : !db.host.trim() || !db.database.trim()) return db.dialect === "sqlite" ? "Enter the database file path" : "Enter the host and database name";
        return connected ? null : "Test the connection to continue";
      }
      return rest && !/^https?:\/\/\S+$/.test(rest.base_url.trim()) ? "Enter the base URL, starting with http:// or https://" : null;
    }
    if (i === 1) return name.trim() ? null : "Enter a pipeline name";
    if (i === 2) {
      if (db) {
        if (db.tables.length === 0) return "Select at least one table";
        return target.mode === "merge" && db.tables.some((t) => t.primary_key.length === 0) ? "Every table needs key columns for merge" : null;
      }
      return null;
    }
    if (i === 3) {
      if (db) return nameProblem("Schema", target.schema_name);
      return nameProblem("Schema", target.schema_name) ?? nameProblem("Table", target.table) ?? (note?.tone === "err" ? note.text : null)
        ?? (target.mode === "merge" && target.keys.length === 0 ? "Choose the key columns for merge" : null);
    }
    if (i === 4) return retryErrors(retry)[0] ?? null;
    return null;
  };
  const firstBad = STEPS.findIndex((_, i) => stepProblem(i) !== null);
  const reachable = (i: number) => firstBad === -1 || i <= firstBad;
  const problem = stepProblem(step);

  async function save(runAfter: boolean) {
    if (busy.current) return;
    busy.current = true;
    setSaving(runAfter ? "run" : "save");
    try {
      const id = await savePipeline(existing, { name: name.trim(), kind, source, target, schedule, retry, notify_on_retry: notify }, runAfter);
      router.push(`/ingestion/pipelines/${id}`);
    } catch (e) { toast.error(e); busy.current = false; setSaving(null); }
  }

  function toJson() {
    setJson(JSON.stringify({ name, kind, source: redact(source, kind), target, schedule, retry, notify_on_retry: notify }, null, 2));
    setView("json");
  }

  function fromJson() {
    try {
      const parsed = JSON.parse(json) as { name?: string; source?: Source; target?: Target; schedule?: Schedule | null; retry?: RetryPolicy; notify_on_retry?: boolean };
      if (!parsed || typeof parsed !== "object" || !parsed.source || !parsed.target) throw new Error("The definition needs a source and a target.");
      setName(parsed.name ?? "");
      setSource(pickSecrets(source, parsed.source, kind));
      setTarget(parsed.target);
      setSchedule(parsed.schedule ?? null);
      setRetry(parsed.retry ?? DEFAULT_RETRY);
      setNotify(parsed.notify_on_retry ?? false);
      setConnected(existing !== undefined);
      setTables(null);
      setView("wizard");
    } catch (e) { toast.error(`The JSON could not be applied: ${errorMessage(e)}`); }
  }

  const stepBody: ReactNode = step === 0 ? (
    db ? <DatabaseConnection value={db} onChange={(v) => { setSource(v); setConnected(false); setTables(null); }} caps={caps.data} secretSet={secretsSet.includes("password")}
      pipelineId={existing?.id ?? null} connected={connected} onTables={(t) => { setTables(t); setConnected(true); }} onDisconnected={() => { setTables(null); setConnected(false); }} />
      : <RestConnection value={rest!} onChange={setSource} secretsSet={secretsSet} />
  ) : step === 1 ? (
    <div className="space-y-4">
      <p className="text-[var(--muted)]">Name the pipeline. It keeps the connection, the source selection, the destination and the schedule, and records every run.</p>
      <Field label="Pipeline name" required><Input aria-label="Pipeline name" autoFocus value={name} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full max-w-[420px]" placeholder={`Ingest data from ${sourceTitle}`} /></Field>
    </div>
  ) : step === 2 ? (
    db ? <DatabaseTables value={db} onChange={setSource} pipelineId={existing?.id ?? null} tables={tables} onTables={setTables} mode={target.mode} />
      : <RestSourceStep value={rest!} onChange={setSource} pipelineId={existing?.id ?? null} secretsSet={secretsSet} />
  ) : step === 3 ? (
    <TargetPicker kind={kind} value={target} onChange={setTarget} check={check} checkError={checkError} />
  ) : (
    <div className="space-y-6">
      <SchedulePicker value={schedule} onChange={setSchedule} />
      <RetrySection plain retry={retry} onRetry={setRetry} notify={notify} onNotify={setNotify} />
      <Section plain title="Review">
        <dl className="grid grid-cols-[140px_minmax(0,1fr)] gap-x-4 gap-y-2">
          {[
            ["Name", name],
            ["Source", db ? `${sourceTitle}: ${db.dialect === "sqlite" ? db.database : `${db.host}/${db.database}`}, ${db.tables.length} table${db.tables.length === 1 ? "" : "s"}` : `${rest!.method} ${rest!.base_url}${rest!.path}`],
            ["Destination", `${target.engine}.${target.schema_name}.${target.table ?? `${target.prefix}*`}`],
            ["Mode", target.mode],
            ["Schedule", describeSchedule(schedule)],
            ["Retries", retrySummary(retry)],
          ].map(([k, v]) => (<div key={k} className="contents"><dt className="text-[var(--muted)]">{k}</dt><dd className="mono break-all">{v}</dd></div>))}
        </dl>
      </Section>
    </div>
  );

  const Icon = KIND_ICON[kind];
  return (
    <Page>
      <PageHeader icon={existing ? <Pencil /> : <Icon />} iconHue={KIND_HUE[kind]}
        title={<span className="inline-flex items-center gap-3">{existing ? `Edit ${existing.name}` : `Ingest data from ${sourceTitle}`}{rest && <Badge tone="info">Custom</Badge>}</span>}
        description={existing ? undefined : "Connect, choose what to copy, pick a destination and a schedule. Every step is checked before you can continue."}
        breadcrumb={existing
          ? [{ label: "Ingestion pipelines", href: "/ingestion/pipelines" }, { label: existing.name, href: `/ingestion/pipelines/${existing.id}` }, { label: "Edit" }]
          : [{ label: "Add data", href: "/ingestion" }, { label: sourceTitle }]}
        actions={<Segmented label="View" value={view} onChange={(v) => (v === "json" ? toJson() : view === "json" && fromJson())} options={[{ value: "wizard", label: "Wizard" }, { value: "json", label: "JSON" }]} />} />

      {view === "json" ? (
        <div className="mx-auto max-w-[920px] space-y-3">
          <p className="text-[var(--muted)]">The pipeline definition. Secret values are left blank and keep what is stored. Switch back to Wizard to apply your edits.</p>
          <TextArea aria-label="Pipeline definition" spellCheck={false} value={json} onChange={(e) => setJson(e.target.value)} className="mono h-[560px] text-[12px] leading-5" />
        </div>
      ) : (
        <div className="mx-auto flex max-w-[1180px] justify-center gap-8">
          <ol className="w-[210px] shrink-0 pt-6" aria-label="Steps">
            {STEPS.map((label, i) => {
              const done = i < step && stepProblem(i) === null;
              const current = i === step;
              const can = reachable(i);
              return (
                <li key={label} className="relative">
                  <button type="button" disabled={!can} aria-current={current ? "step" : undefined} onClick={() => setStep(i)}
                    className="flex h-8 w-full cursor-pointer items-center gap-3 text-left disabled:cursor-default">
                    <span className={cx("flex size-8 shrink-0 items-center justify-center rounded-full border text-[13px] font-semibold transition-shadow",
                      current ? "border-transparent bg-[image:var(--grad-primary)] text-[var(--on-grad)] shadow-[var(--glow-soft)]" : done ? "border-[var(--accent-4-line)] bg-[var(--ok-bg)] text-[var(--ok)]" : "border-[var(--control-border)] text-[var(--muted)]")}>
                      {done ? <Check size={16} /> : i + 1}
                    </span>
                    <span className={cx("text-[13px]", current ? "font-semibold text-[var(--text)]" : can ? "" : "text-[var(--muted)]")}>{label}</span>
                  </button>
                  {i < STEPS.length - 1 && <span aria-hidden className={cx("ml-[15px] block h-8 w-px", done ? "bg-[var(--ok)]" : "bg-[var(--divider)]")} />}
                </li>
              );
            })}
          </ol>
          <div className="relative flex min-h-[560px] w-full min-w-0 max-w-[920px] flex-col rounded-xl border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]">
            <span aria-hidden className="pointer-events-none absolute inset-x-8 -top-px h-px bg-[linear-gradient(90deg,transparent,var(--accent),var(--accent-2),transparent)] opacity-70" />
            <h2 className="flex h-14 items-center rounded-t-xl border-b border-[var(--divider)] bg-[var(--raised)] px-6 text-[16px] font-semibold">{STEPS[step]}</h2>
            <div className="flex-1 px-6 py-5">{stepBody}</div>
            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[var(--divider)] px-6 py-4">
              <Button variant="link" href={existing ? `/ingestion/pipelines/${existing.id}` : "/ingestion"}>Close</Button>
              <div className="flex items-center gap-3">
                {problem && <span className="max-w-[320px] truncate text-[var(--muted)]" title={problem}>{problem}</span>}
                {step > 0 && <Button onClick={() => setStep(step - 1)}>Back</Button>}
                {step < STEPS.length - 1 ? (
                  <Button variant="primary" disabled={!!problem} onClick={() => setStep(step + 1)}>Next</Button>
                ) : (
                  <>
                    <Button disabled={firstBad !== -1 || saving !== null} loading={saving === "save"} onClick={() => save(false)}>{existing ? "Save" : "Create"}</Button>
                    <Button variant="primary" disabled={firstBad !== -1 || saving !== null} loading={saving === "run"} onClick={() => save(true)}>{existing ? "Save and run" : "Create and run"}</Button>
                  </>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </Page>
  );
}

function DatabaseConnection({ value, onChange, caps, secretSet, pipelineId, connected, onTables, onDisconnected }:
  { value: DatabaseSource; onChange: (v: DatabaseSource) => void; caps: Capabilities | null; secretSet: boolean; pipelineId: number | null; connected: boolean; onTables: (t: SourceTable[]) => void; onDisconnected: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [count, setCount] = useState<number | null>(null);
  const sqlite = value.dialect === "sqlite";
  const dialect = caps?.dialects.find((d) => d.value === value.dialect);
  const edit = (p: Partial<DatabaseSource>) => { onChange({ ...value, ...p }); setCount(null); setError(null); onDisconnected(); };

  async function connect() {
    setBusy(true); setError(null);
    try {
      const res = await api<{ tables: SourceTable[] }>("/api/ingestion/database/tables", { method: "POST", quiet: true, body: JSON.stringify({ source: value, pipeline_id: pipelineId }) });
      onTables(res.tables);
      setCount(res.tables.length);
    } catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); }
  }

  return (
    <div className="space-y-5">
      <p className="text-[var(--muted)]">Provide credentials to connect to the source. Read-only access is enough. The password is stored on this machine and never shown again.</p>
      {dialect && !dialect.available && <Notice tone="warn">{dialect.label} is not available: {dialect.hint}</Notice>}
      <Grid>
        <Field label="Database type">
          <Select aria-label="Database type" value={value.dialect}
            onChange={(v) => { const d = caps?.dialects.find((x) => x.value === v); edit({ dialect: v as DatabaseSource["dialect"], port: d?.default_port ?? DEFAULT_PORT[v] ?? null, tables: [], host: v === "sqlite" ? "" : value.host || "127.0.0.1" }); }}
            options={(caps?.dialects ?? [{ value: "postgresql", label: "PostgreSQL", available: true }]).map((d) => ({ value: d.value, label: d.available ? d.label : `${d.label} (not installed)` }))} />
        </Field>
        {sqlite ? (
          <Field label="File path" required hint="Absolute path of the SQLite file on this machine."><Input aria-label="File path" value={value.database} onChange={(e) => edit({ database: e.target.value, tables: [] })} placeholder="/Users/me/data/app.db" /></Field>
        ) : (
          <Field label="Host" required hint="Host name without a scheme, for example db.example.com."><Input aria-label="Host" value={value.host} onChange={(e) => edit({ host: e.target.value })} /></Field>
        )}
        {!sqlite && (
          <>
            <Field label="Port" hint={`Default ${DEFAULT_PORT[value.dialect] ?? ""}.`}><Input aria-label="Port" type="number" value={value.port ?? ""} onChange={(e) => edit({ port: e.target.value ? Number(e.target.value) : null })} /></Field>
            <Field label="Database" required><Input aria-label="Database" value={value.database} onChange={(e) => edit({ database: e.target.value, tables: [] })} /></Field>
            <Field label="User" hint="User identity used to read from the database."><Input aria-label="User" value={value.username} onChange={(e) => edit({ username: e.target.value })} autoComplete="off" /></Field>
            <Field label="Password" hint={secretSet ? "A password is stored. Leave blank to keep it." : undefined}>
              <Input aria-label="Password" type="password" value={value.password} onChange={(e) => edit({ password: e.target.value })} autoComplete="new-password" />
            </Field>
          </>
        )}
      </Grid>
      <div className="flex items-center gap-3">
        <Button onClick={connect} disabled={busy || (dialect ? !dialect.available : false) || (sqlite ? !value.database.trim() : !value.host.trim() || !value.database.trim())} loading={busy}>Test connection</Button>
        {connected && count !== null && <span className="flex items-center gap-1.5 text-[var(--ok)]"><CircleCheck size={16} />Connected. {count} table{count === 1 ? "" : "s"} found.</span>}
        {connected && count === null && <span className="text-[var(--muted)]">Connection saved with this pipeline. Test it again after changing a field.</span>}
      </div>
      {error && <Notice tone="err">{error}</Notice>}
    </div>
  );
}

function DatabaseTables({ value, onChange, pipelineId, tables, onTables, mode }: { value: DatabaseSource; onChange: (v: DatabaseSource) => void; pipelineId: number | null; tables: SourceTable[] | null; onTables: (t: SourceTable[]) => void; mode: string }) {
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const loading = tables === null && error === null;

  useEffect(() => {
    if (tables !== null) return;
    let alive = true;
    api<{ tables: SourceTable[] }>("/api/ingestion/database/tables", { method: "POST", quiet: true, body: JSON.stringify({ source: value, pipeline_id: pipelineId }) })
      .then((r) => alive && onTables(r.tables))
      .catch((e) => alive && setError(errorMessage(e)));
    return () => { alive = false; };
  }, [tables, value, pipelineId, onTables]);

  const find = (t: SourceTable) => value.tables.find((x) => x.name === t.name && x.schema_name === t.schema);
  const toggle = (t: SourceTable) => {
    const cur = find(t);
    onChange({ ...value, tables: cur ? value.tables.filter((x) => x !== cur) : [...value.tables, { schema_name: t.schema, name: t.name, cursor: null, primary_key: t.primary_key }] });
  };
  const patch = (t: SourceTable, p: Partial<DatabaseSource["tables"][number]>) => onChange({ ...value, tables: value.tables.map((x) => (x.name === t.name && x.schema_name === t.schema ? { ...x, ...p } : x)) });
  const shown = (tables ?? []).filter((t) => `${t.schema ?? ""}.${t.name}`.toLowerCase().includes(query.trim().toLowerCase()));
  const allOn = shown.length > 0 && shown.every((t) => find(t));
  const th = "border-b border-[var(--line)] bg-[var(--surface-2)] p-2 text-left text-[12px] font-semibold tracking-wide text-[var(--muted)]";

  return (
    <div className="space-y-4">
      <p className="text-[var(--muted)]">Choose the tables to copy. With a cursor column, each run reads only rows whose cursor is at or past the last value seen. Use append or merge for that. Replace always reads the whole table.</p>
      {error && <Notice tone="err">{error}</Notice>}
      {loading && <div className="flex items-center gap-2 text-[var(--muted)]"><Spinner />Reading the table list</div>}
      {tables && (
        <>
          <div className="flex items-center gap-3">
            <Input aria-label="Filter tables" wrapperClassName="w-[260px]" placeholder="Filter tables" value={query} onChange={(e) => setQuery(e.target.value)} />
            <span className="text-[var(--muted)]">{value.tables.length} of {tables.length} selected</span>
          </div>
          <div className="overflow-auto rounded-lg border border-[var(--line)]">
            <table className="w-full border-collapse text-[13px]">
              <thead>
                <tr>
                  <th className={`${th} w-10`}>
                    <input type="checkbox" aria-label="Select all shown tables" className="size-4 accent-[var(--accent)]" checked={allOn}
                      onChange={() => onChange({ ...value, tables: allOn ? value.tables.filter((x) => !shown.some((t) => t.name === x.name && t.schema === x.schema_name))
                        : [...value.tables, ...shown.filter((t) => !find(t)).map((t) => ({ schema_name: t.schema, name: t.name, cursor: null, primary_key: t.primary_key }))] })} />
                  </th>
                  <th className={th}>Table</th>
                  <th className={th}>Incremental cursor column</th>
                  <th className={th}>{mode === "merge" ? "Key columns" : "Primary key"}</th>
                </tr>
              </thead>
              <tbody>
                {shown.length === 0 && <tr><td colSpan={4} className="px-3 py-6 text-center text-[var(--muted)]">{tables.length === 0 ? "The database has no tables." : "No table matches the filter."}</td></tr>}
                {shown.map((t) => {
                  const cur = find(t);
                  return (
                    <tr key={`${t.schema}.${t.name}`} className="border-b border-[var(--divider)] last:border-b-0">
                      <td className="p-2"><input type="checkbox" aria-label={`Use ${t.name}`} className="size-4 accent-[var(--accent)]" checked={!!cur} onChange={() => toggle(t)} /></td>
                      <td className="mono p-2">{t.schema ? `${t.schema}.` : ""}{t.name} <span className="text-[12px] text-[var(--muted)]">{t.columns.length} columns</span></td>
                      <td className="p-2">
                        {cur ? (
                          <Select aria-label={`Cursor of ${t.name}`} className="w-56" value={cur.cursor ?? ""} onChange={(v) => patch(t, { cursor: v || null })}
                            options={[{ value: "", label: "None, read the whole table" }, ...t.columns.map((c) => ({ value: c.name, label: `${c.name} (${c.type})` }))]} />
                        ) : <span className="text-[var(--muted)]">-</span>}
                      </td>
                      <td className="p-2">
                        {cur ? <Input aria-label={`Key columns of ${t.name}`} wrapperClassName="w-56" value={cur.primary_key.join(", ")} placeholder="id"
                          onChange={(e) => patch(t, { primary_key: e.target.value.split(",").map((k) => k.trim()).filter(Boolean) })} /> : <span className="text-[var(--muted)]">{t.primary_key.join(", ") || "-"}</span>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <ReadingSettings value={value} onChange={onChange} />
        </>
      )}
    </div>
  );
}

/** How a run reads the tables: the most chunks it reads at once (it starts at 2 and adapts), and when a big table is cut into key ranges. */
function ReadingSettings({ value, onChange }: { value: DatabaseSource; onChange: (v: DatabaseSource) => void }) {
  const num = (raw: string, fallback: number) => (/^\d+$/.test(raw) && Number(raw) >= 1 ? Number(raw) : fallback);
  return (
    <Section plain title="Reading" hint="A run reads 2 chunks at once, adds one after 5 healthy chunks, and halves the number on a timeout or a lost connection. Tables above the row limit are read in key ranges when they are read from the start.">
      <Grid>
        <Field label="Most chunks read at once" hint={`1 to ${MAX_PARALLEL}. Each one holds a connection to the source.`}>
          <Input type="number" min={1} max={MAX_PARALLEL} aria-label="Most chunks read at once" value={value.max_parallel ?? 5} onChange={(e) => onChange({ ...value, max_parallel: num(e.target.value, 5) })} />
        </Field>
        <Field label="Cut tables above (rows)" hint="Needs a numeric or date primary key, or cursor, to cut on.">
          <Input type="number" min={1} aria-label="Cut tables above this many rows" value={value.split_threshold_rows ?? 5_000_000} onChange={(e) => onChange({ ...value, split_threshold_rows: num(e.target.value, 5_000_000) })} />
        </Field>
        <Field label="Rows per range" hint="Target size of one key range.">
          <Input type="number" min={1} aria-label="Rows per range" value={value.chunk_rows ?? 1_000_000} onChange={(e) => onChange({ ...value, chunk_rows: num(e.target.value, 1_000_000) })} />
        </Field>
        <Field label="Megabytes per range" hint="Wide rows get fewer rows per range so a range stays about this size.">
          <Input type="number" min={1} aria-label="Megabytes per range" value={value.chunk_megabytes ?? 256} onChange={(e) => onChange({ ...value, chunk_megabytes: num(e.target.value, 256) })} />
        </Field>
      </Grid>
    </Section>
  );
}

// ---------- REST ----------

function RestConnection({ value, onChange, secretsSet }: { value: RestSource; onChange: (v: RestSource) => void; secretsSet: string[] }) {
  const set = (p: Partial<RestSource>) => onChange({ ...value, ...p });
  const setAuth = (p: Partial<RestSource["auth"]>) => onChange({ ...value, auth: { ...value.auth, ...p } });
  const stored = (path: string) => secretsSet.includes(path);
  const badUrl = value.base_url.trim() !== "" && !/^https?:\/\/\S+$/.test(value.base_url.trim());
  return (
    <div className="space-y-5">
      <p className="text-[var(--muted)]">Provide the API address and how to authenticate. Secrets are stored on this machine and never shown again.</p>
      <Field label="Base URL" required error={badUrl ? "Start with http:// or https://" : undefined}>
        <Input aria-label="Base URL" value={value.base_url} invalid={badUrl} onChange={(e) => set({ base_url: e.target.value })} placeholder="https://api.example.com/v1" />
      </Field>
      <Grid>
        <Field label="Authentication">
          <Select aria-label="Authentication" value={value.auth.type} onChange={(v) => setAuth({ type: v as RestSource["auth"]["type"] })}
            options={[{ value: "none", label: "None" }, { value: "bearer", label: "Bearer token" }, { value: "api_key", label: "API key" }, { value: "basic", label: "Basic (user and password)" }]} />
        </Field>
        <div className="space-y-3">
          {value.auth.type === "bearer" && <Field label="Token" hint={stored("auth.token") ? "A token is stored. Leave blank to keep it." : undefined}><Input type="password" autoComplete="new-password" value={value.auth.token} onChange={(e) => setAuth({ token: e.target.value })} /></Field>}
          {value.auth.type === "api_key" && (
            <Grid>
              <Field label="Name"><Input value={value.auth.name} onChange={(e) => setAuth({ name: e.target.value })} placeholder="X-API-Key" /></Field>
              <Field label="Sent in"><Select aria-label="Sent in" value={value.auth.location} onChange={(v) => setAuth({ location: v as "header" | "query" })} options={[{ value: "header", label: "Header" }, { value: "query", label: "Query parameter" }]} /></Field>
              <div className="md:col-span-2"><Field label="Key" hint={stored("auth.api_key") ? "A key is stored. Leave blank to keep it." : undefined}><Input type="password" autoComplete="new-password" value={value.auth.api_key} onChange={(e) => setAuth({ api_key: e.target.value })} /></Field></div>
            </Grid>
          )}
          {value.auth.type === "basic" && (
            <Grid>
              <Field label="User"><Input value={value.auth.username} onChange={(e) => setAuth({ username: e.target.value })} /></Field>
              <Field label="Password" hint={stored("auth.password") ? "A password is stored. Leave blank to keep it." : undefined}><Input type="password" autoComplete="new-password" value={value.auth.password} onChange={(e) => setAuth({ password: e.target.value })} /></Field>
            </Grid>
          )}
        </div>
      </Grid>
      <Field label="Headers" hint="For secrets use the authentication options above."><KeyValueEditor value={value.headers} onChange={(headers) => set({ headers })} keyLabel="Header" /></Field>
    </div>
  );
}

function RestSourceStep({ value, onChange, pipelineId, secretsSet }: { value: RestSource; onChange: (v: RestSource) => void; pipelineId: number | null; secretsSet: string[] }) {
  void secretsSet;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<{ items: unknown[]; count: number; paginator: string | null } | null>(null);
  const set = (p: Partial<RestSource>) => onChange({ ...value, ...p });
  const setPag = (p: Partial<RestSource["paginator"]>) => onChange({ ...value, paginator: { ...value.paginator, ...p } });
  const pt = value.paginator.type;

  async function test() {
    setBusy(true); setError(null);
    try { setResult(await api("/api/ingestion/rest/test", { method: "POST", quiet: true, body: JSON.stringify({ source: value, pipeline_id: pipelineId }) })); }
    catch (e) { setError(errorMessage(e)); setResult(null); }
    finally { setBusy(false); }
  }

  return (
    <div className="space-y-6">
      <p className="text-[var(--muted)]">Each page of the response is flattened into a table. Lists inside records become child tables linked by key.</p>
      {error && <Notice tone="err">{error}</Notice>}
      <Grid>
        <div className="grid grid-cols-[110px_minmax(0,1fr)] gap-3">
          <Field label="Method"><Select aria-label="Method" value={value.method} onChange={(v) => set({ method: v as "GET" | "POST" })} options={[{ value: "GET", label: "GET" }, { value: "POST", label: "POST" }]} /></Field>
          <Field label="Endpoint path"><Input aria-label="Endpoint path" value={value.path} onChange={(e) => set({ path: e.target.value })} placeholder="/orders" /></Field>
        </div>
        <Field label="JSON path to the records" hint="Leave blank to detect. For example data.items or results."><Input value={value.data_selector} onChange={(e) => set({ data_selector: e.target.value })} /></Field>
        <Field label="Maximum pages per run" hint="Optional safety limit."><Input type="number" min={1} value={value.max_pages ?? ""} onChange={(e) => set({ max_pages: e.target.value ? Number(e.target.value) : null })} /></Field>
      </Grid>
      <Field label="Query parameters"><KeyValueEditor value={value.params} onChange={(params) => set({ params })} keyLabel="Parameter" /></Field>

      <Section plain title="Pagination">
        <Grid>
          <Field label="Strategy">
            <Select aria-label="Pagination" value={pt} onChange={(v) => setPag({ type: v as RestSource["paginator"]["type"] })}
              options={[{ value: "auto", label: "Detect automatically" }, { value: "none", label: "Single page" }, { value: "json_link", label: "Next URL in the response body" }, { value: "header_link", label: "Next URL in the Link header" },
                { value: "offset", label: "Offset and limit" }, { value: "page_number", label: "Page number" }, { value: "cursor", label: "Cursor in the response body" }]} />
          </Field>
          <div>
            {pt === "json_link" && <Field label="JSON path of the next URL" hint="Defaults to next."><Input value={value.paginator.next_url_path} onChange={(e) => setPag({ next_url_path: e.target.value })} placeholder="links.next" /></Field>}
            {pt === "cursor" && (
              <Grid>
                <Field label="JSON path of the next cursor"><Input value={value.paginator.cursor_path} onChange={(e) => setPag({ cursor_path: e.target.value })} placeholder="cursors.next" /></Field>
                <Field label="Request parameter"><Input value={value.paginator.cursor_param} onChange={(e) => setPag({ cursor_param: e.target.value })} /></Field>
              </Grid>
            )}
            {pt === "offset" && (
              <Grid cols={3}>
                <Field label="Page size"><Input type="number" min={1} value={value.paginator.limit} onChange={(e) => setPag({ limit: Number(e.target.value) })} /></Field>
                <Field label="Limit parameter"><Input value={value.paginator.limit_param} onChange={(e) => setPag({ limit_param: e.target.value })} /></Field>
                <Field label="Offset parameter"><Input value={value.paginator.offset_param} onChange={(e) => setPag({ offset_param: e.target.value })} /></Field>
              </Grid>
            )}
            {pt === "page_number" && (
              <Grid>
                <Field label="Page parameter"><Input value={value.paginator.page_param} onChange={(e) => setPag({ page_param: e.target.value })} /></Field>
                <Field label="First page number"><Input type="number" value={value.paginator.base_page} onChange={(e) => setPag({ base_page: Number(e.target.value) })} /></Field>
              </Grid>
            )}
          </div>
        </Grid>
        {(pt === "offset" || pt === "page_number") && (
          <Field label="JSON path of the total count" hint="Optional. Without it, paging stops at the first empty page."><Input wrapperClassName="max-w-sm" value={value.paginator.total_path} onChange={(e) => setPag({ total_path: e.target.value })} placeholder="total" /></Field>
        )}
      </Section>

      <Section plain title="Incremental loading">
        <Toggle checked={value.incremental !== null} onChange={(on) => set({ incremental: on ? { cursor_path: "", start_param: "", initial_value: "" } : null })}
          label="Load incrementally" hint="Send the highest cursor value seen so far as a request parameter, so each run asks only for newer records." />
        {value.incremental && (
          <Grid cols={3}>
            <Field label="Cursor field in each record" hint="JSON path, for example updated_at."><Input value={value.incremental.cursor_path} onChange={(e) => set({ incremental: { ...value.incremental!, cursor_path: e.target.value } })} /></Field>
            <Field label="Request parameter" hint="For example since."><Input value={value.incremental.start_param} onChange={(e) => set({ incremental: { ...value.incremental!, start_param: e.target.value } })} /></Field>
            <Field label="Initial value" hint="Optional starting point."><Input value={value.incremental.initial_value} onChange={(e) => set({ incremental: { ...value.incremental!, initial_value: e.target.value } })} /></Field>
          </Grid>
        )}
      </Section>

      <div className="flex items-center gap-3">
        <Button onClick={test} disabled={busy || !value.base_url.trim()} loading={busy}>Test request</Button>
        {result && <span className="text-[var(--muted)]">{result.count} record{result.count === 1 ? "" : "s"} on the first page{result.paginator ? `, pagination: ${result.paginator}` : ""}</span>}
      </div>
      {result && result.items.length > 0 && <pre className="mono max-h-72 overflow-auto rounded-lg border border-[var(--line)] bg-[var(--bg)] p-3 text-[12px]">{JSON.stringify(result.items.slice(0, 3), null, 2)}</pre>}
      {result && result.items.length === 0 && <Notice tone="warn">The response had no records. Check the endpoint path and the JSON path to the records.</Notice>}
    </div>
  );
}
