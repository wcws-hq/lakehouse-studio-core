// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, MoreVertical, Play, Plus, Sparkles } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, EmptyState, Field, IconButton, Menu, SearchInput, Skeleton, Tabs, TextArea, toast, type BadgeTone } from "@/components/shell";
import { Check, ConfirmDialog, ErrorBanner, Pager, useFetch } from "@/components/admin/ui";
import { DataGrid } from "@/components/grid";
import { fmtDateTime } from "./SpaceDetailsPanel";
import { canEditSpace } from "./spaceApi";
import type { BenchResult, BenchRun, Benchmark, ResultPreview, VyxColumn, VyxSpace } from "./types";
import { ago } from "./types";

type Preview = { columns: VyxColumn[]; rows: unknown[][]; row_count: number; truncated: boolean };

const RUN_GRID = "grid grid-cols-[32px_minmax(0,2fr)_minmax(0,1.3fr)_minmax(0,1.6fr)_minmax(0,1.4fr)_minmax(0,1.2fr)_40px] items-center";
const BENCH_GRID = "grid grid-cols-[minmax(0,2.4fr)_minmax(0,5fr)_minmax(0,2fr)_40px] items-start gap-3";
const HEAD = "h-[var(--row-h)] border-b border-[var(--line)] text-[12px] font-semibold tracking-wide text-[var(--muted)]";

function BenchmarkDialog({ space, bench, onClose, onSaved }: { space: VyxSpace; bench: Benchmark | null; onClose: () => void; onSaved: () => void }) {
  const [question, setQuestion] = useState(bench?.question ?? "");
  const [sql, setSql] = useState(bench?.sql ?? "");
  const [note, setNote] = useState(bench?.note ?? "");
  const [busy, setBusy] = useState<"save" | "generate" | "run" | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);

  async function generate() {
    setBusy("generate");
    try { setSql((await api<{ sql: string }>(`/api/vyx/spaces/${space.id}/benchmarks/generate`, { method: "POST", body: JSON.stringify({ question: question.trim() }) })).sql); setPreview(null); } catch (e) { toast.error(e); } finally { setBusy(null); }
  }
  async function run() {
    setBusy("run");
    try { setPreview(await api<Preview>(`/api/vyx/spaces/${space.id}/run`, { method: "POST", body: JSON.stringify({ sql }) })); } catch (e) { toast.error(e); setPreview(null); } finally { setBusy(null); }
  }
  async function save() {
    setBusy("save");
    try {
      const body = JSON.stringify({ question: question.trim(), sql: sql.trim() || null, note: note.trim() });
      await api(bench ? `/api/vyx/benchmarks/${bench.id}` : `/api/vyx/spaces/${space.id}/benchmarks`, { method: bench ? "PUT" : "POST", body });
      toast.success(bench ? "Benchmark saved" : "Benchmark added");
      onSaved();
      onClose();
    } catch (e) { toast.error(e); setBusy(null); }
  }

  return (
    <Dialog title={bench ? "Edit benchmark" : "Add benchmark"} width={680} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy === "save"} disabled={!question.trim() || busy !== null} onClick={save}>{bench ? "Save" : "Add benchmark"}</Button></>}>
      <div className="space-y-4">
        <Field label="Question"><TextArea rows={2} value={question} maxLength={500} onChange={(e) => setQuestion(e.target.value)} placeholder={'e.g. "What was our revenue over the last 4 months?"'} /></Field>
        <div>
          <div className="mb-1 flex items-center justify-between">
            <span className="font-medium">Ground truth SQL answer (optional)</span>
            <span className="flex gap-2">
              <Button size="sm" icon={<Play />} disabled={!sql.trim() || busy !== null} loading={busy === "run"} onClick={run}>Run</Button>
              <Button size="sm" icon={<Sparkles />} disabled={!question.trim() || busy !== null} loading={busy === "generate"} onClick={generate}>Generate SQL</Button>
            </span>
          </div>
          <TextArea rows={7} value={sql} spellCheck={false} maxLength={20000} aria-label="Ground truth SQL answer" onChange={(e) => { setSql(e.target.value); setPreview(null); }} className="mono text-[12px] leading-4"
            placeholder="Enter a ground truth SQL statement that correctly answers your benchmark question. This statement will be executed, and the query results will be compared to Vyx's results to determine accuracy. Questions without a ground truth SQL statement will be marked for manual review." />
        </div>
        {preview && (
          <div className="overflow-hidden rounded-lg border border-[var(--divider)]">
            <div className="border-b border-[var(--divider)] bg-[var(--raised)] px-3 py-1 text-[12px] text-[var(--muted)] tnum">{preview.row_count.toLocaleString()} row{preview.row_count === 1 ? "" : "s"}{preview.rows.length < preview.row_count ? `, showing ${preview.rows.length}` : ""}</div>
            <DataGrid columns={preview.columns} rows={preview.rows.slice(0, 5)} maxHeight={200} toolbar={false} download={false} footer={false} />
          </div>
        )}
        <Field label="Evaluation note"><TextArea rows={2} value={note} maxLength={1000} onChange={(e) => setNote(e.target.value)} placeholder={'e.g. "Check that the response includes a year-over-year comparison"'} /></Field>
      </div>
    </Dialog>
  );
}

function SqlCell({ sql }: { sql: string | null }) {
  const [open, setOpen] = useState(false);
  if (!sql) return <span className="text-[var(--muted)]">No ground truth SQL, needs manual review</span>;
  const lines = sql.split("\n");
  const shown = open ? lines : lines.slice(0, 3);
  return (
    <div className="mono rounded-lg border border-[var(--divider)] bg-[var(--surface-1)] p-2 text-[12px] leading-5">
      <pre className="whitespace-pre-wrap break-words">{shown.join("\n")}</pre>
      {lines.length > 3 && <button type="button" onClick={() => setOpen((o) => !o)} className="cursor-pointer text-[var(--link)] hover:underline">{open ? "Show less" : `... ${lines.length - 3} more lines`}</button>}
    </div>
  );
}

const VERDICT: Record<BenchResult["verdict"], { tone: BadgeTone; label: string }> = {
  correct: { tone: "ok", label: "Correct" }, incorrect: { tone: "err", label: "Incorrect" }, manual: { tone: "warn", label: "Needs review" }, error: { tone: "err", label: "Error" },
};
const STATUS: Record<BenchRun["status"], { tone: BadgeTone; label: string }> = {
  running: { tone: "info", label: "Running" }, completed: { tone: "ok", label: "Completed" }, failed: { tone: "err", label: "Failed" },
};

function PreviewTable({ preview }: { preview: ResultPreview | null }) {
  if (!preview) return <p className="mt-1 text-[var(--muted)]">No result.</p>;
  return (
    <div className="mt-1 overflow-hidden rounded-lg border border-[var(--divider)]">
      <DataGrid columns={preview.columns.map((name) => ({ name }))} rows={preview.rows} maxHeight={200} toolbar={false} download={false} footer={false} />
      <div className="border-t border-[var(--divider)] bg-[var(--surface-1)] px-2 py-0.5 text-[11px] text-[var(--muted)] tnum">{preview.row_count.toLocaleString()} row{preview.row_count === 1 ? "" : "s"}{preview.rows.length < preview.row_count ? `, first ${preview.rows.length} shown` : ""}</div>
    </div>
  );
}

function ResultDetail({ r }: { r: BenchResult }) {
  return (
    <div className="mb-5 last:mb-0">
      <div className="flex items-center gap-2"><Badge tone={VERDICT[r.verdict].tone} dot>{VERDICT[r.verdict].label}</Badge><span className="min-w-0 flex-1 truncate font-semibold" title={r.question}>{r.question}</span></div>
      <p className="mt-1 break-words text-[var(--muted)]">{r.detail}</p>
      {(r.generated_sql || r.expected_sql) && (
        <div className="mt-2 grid grid-cols-1 gap-3 xl:grid-cols-2">
          {([["Ground truth", r.expected_sql, r.expected_preview], ["Vyx answer", r.generated_sql, r.generated_preview]] as const).map(([label, sql, preview]) => (
            <div key={label} className="min-w-0">
              <div className="text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">{label}</div>
              {sql ? <pre className="mono mt-1 max-h-[180px] overflow-auto whitespace-pre-wrap break-words rounded-lg border border-[var(--divider)] bg-[var(--surface-1)] p-2 text-[12px] leading-4">{sql}</pre> : <p className="mt-1 text-[var(--muted)]">{label === "Ground truth" ? "No ground truth SQL." : "No SQL was produced."}</p>}
              {sql && <PreviewTable preview={preview} />}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/** Accuracy of an evaluation as a bar: green for the share graded correct, accent while it is still running. */
function Accuracy({ run }: { run: BenchRun }) {
  if (run.status === "running") {
    return (
      <span className="flex items-center gap-2" title={`${run.done} of ${run.total} questions answered`}>
        <span className="h-1.5 w-20 overflow-hidden rounded-full bg-[var(--surface-4)]"><span className="block h-full rounded-full bg-[image:var(--grad-primary)] transition-[width]" style={{ width: `${run.total ? (run.done / run.total) * 100 : 0}%` }} /></span>
        <span className="text-[var(--muted)] tnum">{run.done}/{run.total}</span>
      </span>
    );
  }
  if (run.accuracy === null) return <span className="text-[var(--muted)]">Manual review</span>;
  return (
    <span className="flex items-center gap-2" title={`${run.correct} of ${run.graded} graded answers were correct`}>
      <span className="h-1.5 w-20 overflow-hidden rounded-full bg-[var(--surface-4)]"><span className="block h-full rounded-full bg-[var(--ok)]" style={{ width: `${run.accuracy}%` }} /></span>
      <span className="font-medium tnum">{run.accuracy}%</span><span className="text-[12px] text-[var(--muted)] tnum">({run.correct}/{run.graded})</span>
    </span>
  );
}

function RunRow({ run, busy, onDelete, onRerun }: { run: BenchRun; busy: boolean; onDelete: (r: BenchRun) => void; onRerun: (ids: string[]) => void }) {
  const [open, setOpen] = useState(false);
  const failed = run.results.filter((r) => (r.verdict === "incorrect" || r.verdict === "error") && r.benchmark_id).map((r) => r.benchmark_id as string);
  return (
    <>
      <div role="row" aria-expanded={open} className={`${RUN_GRID} h-[var(--row-h)] cursor-pointer border-b border-[var(--divider)] hover:bg-[var(--hover)]`} onClick={() => setOpen((o) => !o)}>
        <div className="pl-2 text-[var(--muted)]">{open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}</div>
        <div className="truncate px-3 font-medium">{run.name}</div>
        <div className="px-3"><Badge tone={STATUS[run.status].tone} dot>{STATUS[run.status].label}</Badge></div>
        <div className="px-3"><Accuracy run={run} /></div>
        <div className="truncate px-3">{run.created_by}</div>
        <div className="truncate px-3 text-[var(--muted)]" title={fmtDateTime(run.updated_at)}>{ago(run.updated_at)}</div>
        <div onClick={(e) => e.stopPropagation()}>
          <Menu align="end" trigger={<IconButton size="sm" label="Evaluation actions" icon={<MoreVertical />} />} items={[
            { label: `Rerun failed questions (${failed.length})`, disabled: busy || failed.length === 0, onSelect: () => onRerun(failed) },
            { type: "separator" },
            { label: "Delete", danger: true, onSelect: () => onDelete(run) },
          ]} />
        </div>
      </div>
      {open && (
        <div className="border-b border-[var(--divider)] bg-[var(--surface-1)] px-10 py-4">
          {run.results.length === 0 && <p className="text-[var(--muted)]">{run.status === "running" ? "Waiting for the first answer..." : "No results were recorded."}</p>}
          {run.status === "failed" && run.done < run.total && <p className="mb-3 text-[var(--err)]">This evaluation stopped after {run.done} of {run.total} questions, for example because the server restarted. Run it again to grade the rest.</p>}
          {run.results.map((r) => <ResultDetail key={r.id} r={r} />)}
        </div>
      )}
    </>
  );
}

export default function BenchmarkView({ space }: { space: VyxSpace }) {
  const editable = canEditSpace(space);
  const benches = useFetch<{ items: Benchmark[] }>(editable ? `/api/vyx/spaces/${space.id}/benchmarks` : null);
  const [polling, setPolling] = useState(false);
  const runs = useFetch<{ items: BenchRun[] }>(editable ? `/api/vyx/spaces/${space.id}/benchmark-runs` : null, polling ? 3000 : 0);
  const [tab, setTab] = useState<"evals" | "questions">("evals");
  const [search, setSearch] = useState("");
  const [pageSize, setPageSize] = useState(10);
  const [page, setPage] = useState(0);
  const [dialog, setDialog] = useState<Benchmark | "new" | null>(null);
  const [picking, setPicking] = useState(false);
  const [removing, setRemoving] = useState<Benchmark | null>(null);
  const [removingRun, setRemovingRun] = useState<BenchRun | null>(null);

  const items = useMemo(() => benches.data?.items ?? [], [benches.data]);
  const running = (runs.data?.items ?? []).some((r) => r.status === "running");
  // Poll only while something is running.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { setPolling(running); }, [running]);

  const filtered = useMemo(() => items.filter((b) => (b.question + (b.sql ?? "") + b.note).toLowerCase().includes(search.toLowerCase())), [items, search]);
  const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const current = Math.min(page, pages - 1);

  async function start(ids?: string[]) {
    try {
      await api(`/api/vyx/spaces/${space.id}/benchmark-runs`, { method: "POST", body: JSON.stringify({ benchmark_ids: ids ?? null }) });
      toast.success("Evaluation started");
      setTab("evals");
      runs.reload();
    } catch (e) { toast.error(e); }
  }

  if (!editable) return <EmptyState art="chart" title="Benchmarks need edit access" description="You need edit access to this space to use benchmarks." />;
  return (
    <div className="h-full overflow-auto pb-2">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <div className="min-w-0 flex-1">
          <h2 className="text-[16px] font-semibold">Benchmarks</h2>
          <p className="text-[var(--muted)]">Ask Vyx a fixed set of questions and grade each answer against a ground truth query.</p>
        </div>
        <Button icon={<Plus />} onClick={() => setDialog("new")}>Add benchmark</Button>
        <div className="inline-flex">
          <Button variant="primary" icon={<Play />} disabled={items.length === 0 || running} onClick={() => { void start(); }} className="rounded-r-none">Run all benchmarks</Button>
          <Menu align="end" trigger={<Button variant="primary" aria-label="More ways to run" disabled={items.length === 0 || running} iconRight={<ChevronDown />} className="rounded-l-none border-l border-l-[color-mix(in_srgb,var(--on-grad)_30%,transparent)] px-2" />}
            items={[{ label: "Select benchmarks to run", onSelect: () => setPicking(true) }]} />
        </div>
      </div>
      <Tabs tabs={[{ value: "evals", label: "Evaluations" }, { value: "questions", label: "Questions", count: items.length }]} value={tab} onChange={setTab} />
      {(benches.error || runs.error) && <div className="mt-4"><ErrorBanner>{benches.error ?? runs.error}</ErrorBanner></div>}

      {tab === "evals" && (
        <div className="mt-2" role="table" aria-label="Evaluations">
          <div role="row" className={`${RUN_GRID} ${HEAD}`}>
            <div /><div className="px-3">Evaluation name</div><div className="px-3">Execution status</div><div className="px-3">Accuracy</div><div className="px-3">Created by</div><div className="px-3">Last updated</div><div />
          </div>
          {!runs.data && !runs.error && <div className="space-y-2 py-3"><Skeleton className="h-4 w-3/4" /><Skeleton className="h-4 w-1/2" /><Skeleton className="h-4 w-2/3" /></div>}
          {runs.data?.items.map((r) => <RunRow key={r.id} run={r} busy={running} onDelete={setRemovingRun} onRerun={(ids) => { void start(ids.filter((id) => items.some((b) => b.id === id))); }} />)}
          {runs.data && runs.data.items.length === 0 && (
            <EmptyState art="chart" title="No evaluation runs yet" description="Create benchmarks and run them to evaluate your space's accuracy and identify context gaps."
              action={<Button variant="primary" icon={<Plus />} onClick={() => setDialog("new")}>Add benchmark</Button>} />
          )}
        </div>
      )}

      {tab === "questions" && (
        <div className="mt-4">
          <SearchInput value={search} onValueChange={(v) => { setSearch(v); setPage(0); }} placeholder="Search questions and answers" aria-label="Search questions and answers" wrapperClassName="w-[453px] max-w-full" />
          {filtered.length > 0 && (
            <div className={`mt-4 ${BENCH_GRID} ${HEAD} items-center!`}>
              <div>Question</div><div>Ground truth SQL answer</div><div>Evaluation note</div><div />
            </div>
          )}
          {!benches.data && !benches.error && <div className="space-y-2 py-3"><Skeleton className="h-4 w-3/4" /><Skeleton className="h-4 w-1/2" /></div>}
          {filtered.slice(current * pageSize, (current + 1) * pageSize).map((b) => (
            <div key={b.id} className={`${BENCH_GRID} border-b border-[var(--divider)] py-3`}>
              <div className="min-w-0 break-words font-medium">{b.question}</div>
              <div className="min-w-0"><SqlCell sql={b.sql} /></div>
              <div className="min-w-0 break-words text-[var(--muted)]">{b.note || "-"}</div>
              <div><Menu align="end" trigger={<IconButton size="sm" label="Benchmark actions" icon={<MoreVertical />} />}
                items={[{ label: "Edit", onSelect: () => setDialog(b) }, { label: "Delete", danger: true, onSelect: () => setRemoving(b) }]} /></div>
            </div>
          ))}
          {benches.data && filtered.length === 0 && <EmptyState art={items.length === 0 ? "list" : "search"} title={items.length === 0 ? "No benchmark questions yet" : "No questions match that search"} compact
            description={items.length === 0 ? "Add the questions you expect people to ask, with the query that answers each one correctly." : undefined}
            action={items.length === 0 ? <Button variant="primary" icon={<Plus />} onClick={() => setDialog("new")}>Add benchmark</Button> : undefined} />}
          {filtered.length > 0 && <Pager page={current} pages={pages} onPage={setPage} total={filtered.length} label="questions" pageSize={pageSize} onPageSize={(n) => { setPageSize(n); setPage(0); }} />}
        </div>
      )}

      {dialog && <BenchmarkDialog space={space} bench={dialog === "new" ? null : dialog} onClose={() => setDialog(null)} onSaved={benches.reload} />}
      {picking && <PickDialog items={items} onClose={() => setPicking(false)} onRun={(ids) => { setPicking(false); void start(ids); }} />}
      {removing && <ConfirmDialog danger title="Delete benchmark" confirmLabel="Delete" onClose={() => setRemoving(null)} body={<>Delete the benchmark <strong>{removing.question}</strong>? Past evaluations keep their results.</>}
        onConfirm={async () => { await api(`/api/vyx/benchmarks/${removing.id}`, { method: "DELETE" }); toast.success("Benchmark deleted"); benches.reload(); }} />}
      {removingRun && <ConfirmDialog danger title="Delete evaluation" confirmLabel="Delete" onClose={() => setRemovingRun(null)} body={<>Delete <strong>{removingRun.name}</strong> and its results?</>}
        onConfirm={async () => { await api(`/api/vyx/benchmark-runs/${removingRun.id}`, { method: "DELETE" }); toast.success("Evaluation deleted"); runs.reload(); }} />}
    </div>
  );
}

function PickDialog({ items, onClose, onRun }: { items: Benchmark[]; onClose: () => void; onRun: (ids: string[]) => void }) {
  const [picked, setPicked] = useState<string[]>(items.map((b) => b.id));
  return (
    <Dialog title="Select benchmarks to run" width={560} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" icon={<Play />} disabled={picked.length === 0} onClick={() => onRun(picked)}>Run {picked.length}</Button></>}>
      <div className="max-h-[420px] space-y-2 overflow-auto">
        {items.map((b) => <Check key={b.id} checked={picked.includes(b.id)} onChange={(v) => setPicked(v ? [...picked, b.id] : picked.filter((x) => x !== b.id))}>{b.question}</Check>)}
      </div>
    </Dialog>
  );
}
