// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { CalendarClock, ChartLine, Clock, ListChecks, Pencil, Play, Table2, Trash2 } from "lucide-react";
import { READ_ONLY_REASON, useHasPermission } from "@/components/auth/session";
import type { Overview } from "@/components/catalog/api";
import { Badge, Button, Dialog, EmptyState, Skeleton, toast } from "@/components/shell";
import { Card, LoadError, Notice, Stat, StatRow, StatRowSkeleton, send, useFetch, when } from "../shared";
import ColumnsTable from "./ColumnsTable";
import DriftPanel from "./DriftPanel";
import ProfileCharts from "./ProfileCharts";
import RunsPanel from "./RunsPanel";
import SettingsDialog from "./SettingsDialog";
import { RUN_LABEL, RUN_TONE, fmt, profileUrl, windowText, type Metrics, type State } from "./types";

const MANAGE_REASON = "Setting up, running or removing a profile needs MANAGE on this table. Ask its owner or an administrator.";

function describe(s: State): string {
  const c = s.config;
  if (!c) return "";
  const kind = c.mode === "snapshot" ? "Snapshot of the whole table" : `Time series on ${c.timestamp_column}, one ${s.options?.granularities.find((g) => g.value === c.granularity)?.label ?? c.granularity} window per run`;
  return `${kind}. Reads at most ${fmt(c.sample_rows)} rows.`;
}

/** The Profile tab of a table in the catalog: the settings of its data profile, a run now button, the newest measurements of every column with charts, the drift from the
 *  run before and the run history. Everyone who may browse the table sees that a profile exists; the numbers need SELECT and no row filter or column mask. */
export default function ProfileTab({ ov }: { ov: Overview }) {
  const path = profileUrl(ov);
  const state = useFetch<State>(path);
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [starting, setStarting] = useState(false);
  const [runId, setRunId] = useState<number | null>(null);
  const startGuard = useRef(false);
  const canWrite = useHasPermission("catalog.write");
  const s = state.data;
  const running = starting || (s?.running ?? null) !== null;
  const { reload } = state;
  useEffect(() => {
    if (!running) return;
    const id = setInterval(reload, 2000);
    return () => clearInterval(id);
  }, [running, reload]);
  const version = `${s?.latest?.id ?? 0}-${s?.latest?.status ?? "none"}`;
  const metrics = useFetch<Metrics>(s?.exists && s.config && !s.values_hidden ? `${profileUrl(ov)}/metrics?v=${version}${runId !== null ? `&run_id=${runId}` : ""}` : null);
  const reason = !canWrite ? READ_ONLY_REASON : s && !s.can_manage ? MANAGE_REASON : undefined;

  async function runNow() {
    if (startGuard.current) return;
    startGuard.current = true;
    setStarting(true);
    try {
      await send("POST", `${profileUrl(ov)}/run`);
      toast.info("Profile started");
      reload();
    } catch { /* api() already showed the server's message */ } finally { startGuard.current = false; setStarting(false); }
  }

  async function remove() {
    setDeleteBusy(true);
    try {
      await send("DELETE", path);
      toast.success("Profile deleted");
      setDeleting(false);
      setRunId(null);
      reload();
    } catch { /* api() already showed the server's message */ } finally { setDeleteBusy(false); }
  }

  if (state.error && !s) return <Notice tone="err"><LoadError message={state.error} onRetry={reload} /></Notice>;
  if (!s) return <div className="flex flex-col gap-4 py-2" role="status" aria-label="Loading the profile"><StatRowSkeleton count={4} /><Skeleton className="h-48 w-full" /></div>;

  if (!s.exists) {
    return (
      <>
        <EmptyState art="chart" title="This table has no data profile" className="pt-10"
          description={s.can_manage ? "A profile measures every column (nulls, distinct values, ranges, top values) each time it runs and shows how the table drifts between runs."
            : "Nobody has set one up. A profile can be set up by someone who manages the table."}
          action={<Button variant="primary" disabled={!!reason || !s.options} title={reason} onClick={() => setEditing(true)}>Set up a profile</Button>} />
        {editing && s.options && <SettingsDialog table={ov} config={null} options={s.options} onClose={() => setEditing(false)} onSaved={() => { setEditing(false); reload(); }} />}
      </>
    );
  }

  if (!s.config) {
    const latest = s.latest;
    return (
      <Card title="Data profile" icon={<ChartLine />} hue="blue" hint="A profile of this table exists.">
        <div className="flex flex-wrap items-center gap-2">
          {latest ? <Badge tone={RUN_TONE[latest.status]} dot>{RUN_LABEL[latest.status]}</Badge> : <Badge>Not run yet</Badge>}
          {latest?.finished_at ? <span className="text-[var(--muted)]">Last run {when(latest.finished_at)}</span> : null}
        </div>
        <div className="mt-2 text-[var(--muted)]">The settings and the numbers are shown to people with SELECT on the table.</div>
      </Card>
    );
  }

  const c = s.config;
  const latest = s.latest;
  const shown = metrics.data?.run ?? s.latest_success;
  const failed = latest && (latest.status === "failed" || latest.status === "refused") ? latest : null;
  return (
    <div className="flex flex-col gap-4">
      {state.error && <Notice tone="err"><LoadError message={state.error} onRetry={reload} /></Notice>}
      <Card title="Data profile" icon={<ChartLine />} hue="blue" hint={describe(s)}
        actions={<>
          {running ? <Badge tone="info" dot>Running</Badge> : latest ? <Badge tone={RUN_TONE[latest.status]} dot>{RUN_LABEL[latest.status]}</Badge> : <Badge>Not run yet</Badge>}
          <Button size="sm" variant="primary" icon={<Play />} loading={running} disabled={!!reason || running} title={reason} onClick={() => void runNow()}>Run now</Button>
          <Button size="sm" icon={<Pencil />} disabled={!!reason || !s.options} title={reason} onClick={() => setEditing(true)}>Settings</Button>
          <Button size="sm" variant="danger" icon={<Trash2 />} disabled={!!reason} title={reason} onClick={() => setDeleting(true)}>Delete</Button>
        </>}>
        <div className="text-[13px] text-[var(--muted)]">
          {c.cron ? <>Schedule <span className="mono">{c.cron}</span> {c.timezone}{c.enabled ? (c.next_run_at ? `, next run ${when(c.next_run_at)}` : "") : ", switched off"}</> : "Runs only when you press Run now"}
          . Runs as {c.owner}, who owns the table, so row filters and column masks that apply to that account decide what is measured.
        </div>
        {failed && (
          <Notice tone={failed.status === "refused" ? "warn" : "err"} className="mt-3">
            The last run {failed.status === "refused" ? "was refused" : "failed"} {when(failed.finished_at)}.{" "}
            {failed.error ?? (s.values_hidden ? "The reason is shown to people with SELECT on the table." : "")}
          </Notice>
        )}
      </Card>

      {s.values_hidden ? (
        <Notice tone="info">A data policy applies to you on this table, or you do not hold SELECT on it. The figures of a profile describe the whole table, so they are not shown to you. You can still see when it ran.</Notice>
      ) : (
        <>
          {runId !== null && (
            <Notice tone="info"><span className="inline-flex flex-wrap items-center gap-2">Showing run #{runId}, not the newest.<Button size="sm" onClick={() => setRunId(null)}>Show the newest</Button></span></Notice>
          )}
          {metrics.error ? <Notice tone="err"><LoadError message={metrics.error} onRetry={metrics.reload} /></Notice> : !metrics.data ? (
            <div role="status" aria-label="Loading the measurements"><StatRowSkeleton count={4} /></div>
          ) : !shown ? (
            <EmptyState compact art="chart" title="No measurements yet" description={running ? "The first run is going. This page updates when it ends." : "Press Run now to measure the table for the first time."} />
          ) : (
            <>
              <StatRow>
                <Stat label={windowText(shown) ? "Rows in the window" : "Rows"} value={fmt(shown.row_count)} icon={<Table2 />} hue="blue"
                  sub={shown.sampled ? `${fmt(shown.rows_profiled)} read (sample)` : "all read"} />
                <Stat label="Columns measured" value={fmt(shown.columns_profiled)} icon={<ListChecks />} hue="violet" sub={shown.columns_masked ? `${shown.columns_masked} masked` : undefined} />
                <Stat label="Measured" value={<span className="text-[15px]">{when(shown.finished_at)}</span>} icon={<Clock />} hue="cyan" sub={`run #${shown.id}`} />
                <Stat label="Next run" value={<span className="text-[15px]">{c.cron && c.enabled && c.next_run_at ? when(c.next_run_at) : "Manual"}</span>} icon={<CalendarClock />} hue="amber" />
              </StatRow>
              {windowText(shown) && <div className="text-[12px] text-[var(--muted)]">Window {windowText(shown)} (UTC times without a zone are read as UTC).</div>}
              {shown.sampled && (
                <Notice tone="warn">The table has more than the {fmt(c.sample_rows)} rows this profile may read, so its figures come from a sample of {fmt(shown.rows_profiled)} rows. Counts are those of the sample, shares and ranges describe the whole table approximately.</Notice>
              )}
              {(shown.columns_masked ?? 0) > 0 && (
                <Notice tone="info">{shown.columns_masked} column{shown.columns_masked === 1 ? " is" : "s are"} masked for the account that runs this profile, so they show no figure. Everything else was measured on the whole table.</Notice>
              )}
              <section aria-label="Charts" className="@container"><ProfileCharts table={ov} columns={metrics.data.columns} version={version} /></section>
              <section aria-label="Columns">
                <h3 className="mb-2 text-[15px] font-semibold">Columns</h3>
                <ColumnsTable columns={metrics.data.columns} />
              </section>
              <section aria-label="Drift">
                <h3 className="mb-2 text-[15px] font-semibold">Drift from the run before</h3>
                <DriftPanel table={ov} runId={runId} version={version} />
              </section>
            </>
          )}
        </>
      )}

      <section aria-label="Runs">
        <h3 className="mb-2 text-[15px] font-semibold">Runs</h3>
        <RunsPanel table={ov} version={version} selected={runId} onSelect={setRunId} />
        {!s.values_hidden && <div className="mt-2 text-[12px] text-[var(--muted)]">Choose a finished run to see its columns and its drift.</div>}
      </section>

      {editing && s.options && <SettingsDialog table={ov} config={c} options={s.options} onClose={() => setEditing(false)} onSaved={() => { setEditing(false); reload(); }} />}
      {deleting && (
        <Dialog title="Delete this profile?" onClose={() => setDeleting(false)} dismissOnBackdrop={!deleteBusy}
          description="Its settings, schedule, runs and measurements are removed. The table is not changed."
          footer={<><Button onClick={() => setDeleting(false)} disabled={deleteBusy}>Cancel</Button><Button variant="danger" loading={deleteBusy} onClick={() => void remove()}>Delete profile</Button></>}>
          <div className="text-[13px]">You can set it up again later, but the history cannot be recovered.</div>
        </Dialog>
      )}
    </div>
  );
}
