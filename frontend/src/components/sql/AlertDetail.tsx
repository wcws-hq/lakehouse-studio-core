// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Activity, Bell, ChevronDown, CopyPlus, Info, MoreVertical, Pause, Pencil, Play, Send, Share2, Sigma, SlidersHorizontal, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, IconButton, IconTile, Input, Menu, Page, PageHeader, Skeleton, SkeletonText, Table, cx, toast, type Column, type Hue } from "@/components/shell";
import { ownerLabel } from "@/components/workspace/privacy";
import { ConfirmDialog, NameDialog } from "./lists/Dialogs";
import { MultiSelect } from "./lists/MultiSelect";
import { EvaluationStrip, ScheduleButton, StateBadge, scheduleText, STATE_HUE, STATE_LABEL } from "./lists/AlertParts";
import { AssignOwner } from "./lists/AlertOwner";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { READ_ONLY_REASON, useAuth, useCanChange } from "@/components/auth/session";
import { Fact, Facts, FavoriteStar, LoadError, TableMinWidth } from "./lists/ListParts";
import type { Alert, Evaluation, WorkspaceDestination } from "./lists/types";
import { describeCondition, formatDuration, fullDate } from "./format";
import type { AlertState } from "./types";

const POLL_MS = 5000;
const EMPTY_WORDS = { UNKNOWN: "show Unknown", OK: "treat as OK", TRIGGERED: "treat as triggered", ERROR: "show an error" } as const;
const STATES: AlertState[] = ["UNKNOWN", "OK", "TRIGGERED", "ERROR"];
const clock = (iso: string) => new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
const toIso = (local: string) => (local ? new Date(local).toISOString() : "");

/** Card with a tinted icon and a title; `action` sits at the right of the header. */
function Card({ icon, hue, title, action, children, className }: { icon: ReactNode; hue: Hue; title: string; action?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section aria-label={title} className={cx("rounded-xl border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]", className)}>
      <header className="flex items-center gap-2.5 px-4 pt-4">
        <IconTile icon={icon} hue={hue} size="sm" />
        <h2 className="min-w-0 flex-1 truncate font-semibold">{title}</h2>
        {action}
      </header>
      <div className="p-4">{children}</div>
    </section>
  );
}

function Destinations({ names }: { names: string[] }) {
  if (names.length === 0) return <span className="text-[var(--muted)]">None. Add one in Edit.</span>;
  return <span className="flex flex-wrap gap-1.5">{names.map((n, i) => <Badge key={`${n}-${i}`} icon={<Send />}>{n}</Badge>)}</span>;
}

function DetailSkeleton() {
  return (
    <Page>
      <div role="status" aria-label="Loading alert">
        <Skeleton className="mb-3 h-3 w-24" />
        <div className="mb-6 flex items-center gap-3">
          <Skeleton className="size-10 rounded-[10px]" />
          <div className="flex-1"><Skeleton className="h-5 w-64" /><Skeleton className="mt-2 h-3 w-48" /></div>
          <Skeleton className="h-8 w-72" />
        </div>
        <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_320px]">
          <div className="flex flex-col gap-4">
            <div className="rounded-xl border border-[var(--line)] bg-[var(--panel)] p-4"><SkeletonText lines={3} /></div>
            <div className="rounded-xl border border-[var(--line)] bg-[var(--panel)] p-4"><SkeletonText lines={6} /></div>
          </div>
          <div className="rounded-xl border border-[var(--line)] bg-[var(--panel)] p-4"><SkeletonText lines={5} /></div>
        </div>
      </div>
    </Page>
  );
}

export default function AlertDetail() {
  const id = useSearchParams().get("id") ?? "";
  const router = useRouter();
  const [alert, setAlert] = useState<Alert | null>(null);
  const [evaluations, setEvaluations] = useState<Evaluation[]>([]);
  const [anyRuns, setAnyRuns] = useState(false);
  const [workspace, setWorkspace] = useState<WorkspaceDestination[]>([]);
  const [ownDestinations, setOwnDestinations] = useState<{ id: string; label: string }[]>([]);
  const [statuses, setStatuses] = useState<string[]>([]);
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [reload, setReload] = useState(0);
  const [dialog, setDialog] = useState<"delete" | "clone" | "share" | null>(null);
  const [evaluating, setEvaluating] = useState(false);

  useEffect(() => {
    if (!id) return; // /alerts/detail with no ?id= would otherwise request /api/alerts/ (the list route) and its sub-paths; the render below shows "not found"
    let cancelled = false;
    const sp = new URLSearchParams({ limit: "200" });
    statuses.forEach((s) => sp.append("state", s));
    if (start) sp.set("since", toIso(start));
    if (end) sp.set("until", toIso(end));
    const load = () => {
      Promise.all([
        api<Alert>(`/api/alerts/${id}`),
        api<Evaluation[]>(`/api/alerts/${id}/evaluations?${sp}`),
        api<{ id: string; label: string }[]>(`/api/alerts/${id}/destinations`),
      ])
        .then(([a, e, d]) => { if (!cancelled) { setAlert(a); setEvaluations(e); setOwnDestinations(d); setAnyRuns(a.last_evaluated_at !== null); setError(null); } })
        .catch((err: Error) => { if (!cancelled) { if (/not found/i.test(err.message)) setNotFound(true); else setError(err.message); } });
    };
    load();
    const poll = setInterval(load, POLL_MS);
    return () => { cancelled = true; clearInterval(poll); };
  }, [id, reload, statuses, start, end]);

  useEffect(() => {
    api<WorkspaceDestination[]>("/api/settings/notification-destinations").then(setWorkspace).catch(() => setWorkspace([]));
  }, []);

  const refresh = useCallback(() => setReload((n) => n + 1), []);
  const patch = async (body: object, done?: string) => {
    await api(`/api/alerts/${id}`, { method: "PATCH", body: JSON.stringify(body) });
    if (done) toast.success(done);
    refresh();
  };

  const me = useAuth().status.user?.username ?? "";
  const canChange = useCanChange();
  const subscribed = alert !== null && alert.subscribers.includes(me.toLowerCase());
  async function toggleSubscription() {
    try {
      await api(`/api/alerts/${id}/subscription`, { method: subscribed ? "DELETE" : "PUT" });
      toast.success(subscribed ? "You will no longer be emailed" : "You will be emailed when the alert notifies");
      refresh();
    } catch (e) { toast.error(e); }
  }

  async function runNow() {
    setEvaluating(true);
    try {
      const r = await api<{ evaluation: { state: AlertState } }>(`/api/alerts/${id}/evaluate`, { method: "POST" });
      toast.success(`Alert evaluated: ${STATE_LABEL[r.evaluation.state]}`);
      refresh();
    } catch (e) { toast.error(e); }
    setEvaluating(false);
  }

  if (!id || notFound) return <Page><EmptyState art="search" title="Alert not found" description="It may have been deleted or moved to the trash." action={<Button href="/alerts">Back to alerts</Button>} /></Page>;
  if (!alert) return error ? <Page><LoadError message={error} onRetry={refresh} /></Page> : <DetailSkeleton />;

  const linked = alert.destination_ids.map((d) => workspace.find((w) => w.id === d)?.name ?? "Deleted destination");
  const destinationNames = [...linked, ...ownDestinations.map((d) => d.label)];
  const condition = describeCondition(alert);
  const name = alert.name || "Untitled alert";
  const canManage = alert.my_level === "CAN_MANAGE";

  const columns: Column<Evaluation>[] = [
    { key: "at", header: "Evaluated at", width: "176px", cell: (e) => <span title={fullDate(e.evaluated_at)}>{clock(e.evaluated_at)}</span> },
    { key: "state", header: "Status", width: "112px", cell: (e) => <StateBadge state={e.state} /> },
    {
      key: "value", header: "Value",
      cell: (e) => (
        <span className="block min-w-0">
          <span className="mono text-[12px]">{e.value ?? "-"}</span>{alert.threshold_column && e.threshold !== null && <span className="text-[var(--muted)]"> against <span className="mono text-[12px]">{e.threshold}</span></span>} <span className="text-[var(--muted)]">{formatDuration(e.duration_ms)}</span>
          {e.error && <span className="mono block truncate text-[12px] text-[var(--err)]" title={e.error}>{e.error.split("\n")[0]}</span>}
        </span>
      ),
    },
    { key: "trigger", header: "Trigger", width: "96px", cell: (e) => (e.trigger === "manual" ? <Badge>Manual</Badge> : <Badge tone="info">Schedule</Badge>) },
    { key: "notified", header: "Notified", width: "150px", cell: (e) => (e.notified.length ? <span className="flex gap-1">{e.notified.map((n, i) => <Badge key={`${n}-${i}`} tone="ok">{n}</Badge>)}</span> : <span className="text-[var(--faint)]">-</span>) },
    { key: "failed", header: "Failed", width: "150px", cell: (e) => (e.failed.length ? <span className="flex gap-1">{e.failed.map((n, i) => <Badge key={`${n}-${i}`} tone="err">{n}</Badge>)}</span> : <span className="text-[var(--faint)]">-</span>) },
  ];

  return (
    <Page>
      <PageHeader breadcrumb={[{ label: "Alerts", href: "/alerts" }, { label: name }]} icon={<Bell />} iconHue={STATE_HUE[alert.state]}
        title={(
          <span className="flex items-center gap-2">
            <span className="min-w-0 truncate">{name}</span>
            <button type="button" aria-label={alert.favorite ? "Remove from favorites" : "Add to favorites"} onClick={() => patch({ favorite: !alert.favorite }).catch((e) => toast.error(e))}
              className="inline-flex shrink-0 cursor-pointer text-[var(--muted)] hover:text-[var(--text)] [&_svg]:size-[18px]"><FavoriteStar on={alert.favorite} /></button>
          </span>
        )}
        description={(
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <StateBadge state={alert.state} />
            <span>{alert.last_evaluated_at ? `Evaluated ${clock(alert.last_evaluated_at)}` : "Not evaluated yet"}</span>
            <span>{scheduleText(alert.schedule_cron, alert.schedule_timezone, alert.paused)}</span>
          </span>
        )}
        actions={(
          <>
            <Menu align="end" items={[{ label: "Clone", icon: <CopyPlus />, onSelect: () => setDialog("clone") }, ...(canManage ? [{ type: "separator" as const }, { label: "Move to trash", icon: <Trash2 />, danger: true, onSelect: () => setDialog("delete") }] : [])]}
              trigger={<IconButton label="More actions" icon={<MoreVertical />} />} />
            <Button icon={<Share2 />} onClick={() => setDialog("share")}>Share</Button>
            <Button icon={<Bell />} onClick={toggleSubscription}>{subscribed ? "Unsubscribe" : "Subscribe"}</Button>
            <ScheduleButton cron={alert.schedule_cron} timezone={alert.schedule_timezone} paused={alert.paused} disabled={!canManage} title={canManage ? undefined : "You can run this alert but not change it"}
              onSave={(s) => patch({ schedule_cron: s.cron, schedule_timezone: s.timezone, paused: s.cron === null ? false : alert.paused }, "Schedule saved")} />
            {alert.schedule_cron !== null && (
              <Button icon={alert.paused ? <Play /> : <Pause />} disabled={!canManage} onClick={() => patch({ paused: !alert.paused }, alert.paused ? "Alert resumed" : "Alert paused").catch((e) => toast.error(e))}>{alert.paused ? "Resume" : "Pause"}</Button>
            )}
            <Button icon={<Pencil />} href={`/alerts/edit?id=${alert.id}`} disabled={!canManage}>Edit</Button>
            <Button variant="primary" icon={<Play />} onClick={runNow} loading={evaluating} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON}>Run now</Button>
          </>
        )} />
      {error && <LoadError message={error} onRetry={refresh} />}

      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_320px]">
        <div className="flex min-w-0 flex-col gap-4">
          <Card icon={<Sigma />} hue="violet" title="Condition">
            <p className="mono inline-block max-w-full rounded-lg border border-[var(--accent-2-line)] bg-[var(--accent-2-bg)] px-3 py-1.5 text-[13px] text-[var(--accent-2)] [overflow-wrap:anywhere]">{condition}</p>
            <p className="mt-2 text-[var(--muted)]">
              {alert.aggregation === "first" ? "Checked against the first row of the query result." : "Checked against the aggregate of the column over every row of the query result."} If the query returns no rows: {EMPTY_WORDS[alert.empty_state]}.
            </p>
            {alert.threshold_column && (
              <p className="mt-2 text-[var(--muted)]">
                Compared with {alert.threshold_aggregation === "first" ? "the first row of" : `the ${alert.threshold_aggregation} of`} the column <span className="mono text-[12px] text-[var(--text)]">{alert.threshold_column}</span>, read again at every evaluation.
                {alert.last_threshold !== null && <> Last time it held <span className="mono text-[12px] text-[var(--text)]">{alert.last_threshold}</span>.</>}
              </p>
            )}
            <details className="group mt-4">
              <summary className="flex cursor-pointer list-none items-center gap-2 font-medium [&::-webkit-details-marker]:hidden">
                Query <ChevronDown size={16} className="text-[var(--muted)] group-open:rotate-180" />
              </summary>
              <div className="mt-2">
                {alert.query_name === null ? <span className="text-[var(--err)]">The query was deleted. Edit the alert to choose another one.</span> : (
                  <>
                    <Link href={`/sql?saved=${alert.query_id}`} className="text-[var(--link)] hover:underline">{alert.query_name}</Link>
                    <pre className="mono mt-2 max-h-[260px] overflow-auto whitespace-pre-wrap rounded-lg border border-[var(--divider)] bg-[var(--surface-1)] p-3 text-[12px] leading-[18px] [overflow-wrap:anywhere]">{alert.query_statement}</pre>
                  </>
                )}
              </div>
            </details>
          </Card>

          <Card icon={<Activity />} hue="cyan" title="Evaluation history" action={<EvaluationStrip evaluations={evaluations} />}>
            <div className="mb-3 flex flex-wrap items-center gap-2">
              <MultiSelect label="Status" searchable={false} value={statuses} onChange={setStatuses} menuWidth={160} options={STATES.map((s) => ({ value: s, label: STATE_LABEL[s] }))} />
              <label className="flex items-center gap-2 text-[var(--muted)]">Start
                <Input type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} aria-label="Start" /></label>
              <label className="flex items-center gap-2 text-[var(--muted)]">End
                <Input type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)} aria-label="End" /></label>
              {(statuses.length > 0 || start || end) && <Button variant="ghost" onClick={() => { setStatuses([]); setStart(""); setEnd(""); }}>Clear filters</Button>}
            </div>
            <TableMinWidth columns={columns} min={170}>
              <Table columns={columns} rows={evaluations} rowKey={(e) => String(e.id)}
                empty={anyRuns
                  ? <EmptyState art="search" compact title="No runs match these filters" description="Change the status or time range to see more evaluations." />
                  : <EmptyState art="chart" compact title="No runs yet" description="Once the alert runs, each evaluation shows up here. Run it now to see the first one." action={<Button variant="primary" icon={<Play />} onClick={runNow} loading={evaluating}>Run now</Button>} />} />
            </TableMinWidth>
          </Card>
        </div>

        <aside aria-label="Alert information" className="grid gap-4 md:grid-cols-2 xl:grid-cols-1">
          <Card icon={<Info />} hue="blue" title="About this alert">
            <Facts labelWidth={80}>
              <Fact label="Owner">{ownerLabel(alert.owner)}</Fact>
              <Fact label="Created">{new Date(alert.created_at).toLocaleDateString("en-US", { month: "long", day: "numeric", year: "numeric" })}</Fact>
              <Fact label="Schedule">{scheduleText(alert.schedule_cron, alert.schedule_timezone, alert.paused)}</Fact>
              {alert.next_run_at && <Fact label="Next run">{clock(alert.next_run_at)}</Fact>}
              <Fact label="Warehouse">{alert.warehouse_name ?? <span className="text-[var(--muted)]">Engine of the query</span>}</Fact>
              <Fact label="Query">{alert.query_name === null ? <span className="text-[var(--err)]">Deleted</span> : <Link href={`/sql?saved=${alert.query_id}`} className="text-[var(--link)] hover:underline">{alert.query_name}</Link>}</Fact>
            </Facts>
          </Card>
          <Card icon={<Activity />} hue={STATE_HUE[alert.state]} title="Latest status">
            <div className="flex flex-wrap items-center gap-2"><StateBadge state={alert.state} />{alert.last_evaluated_at ? <span className="text-[var(--muted)]">{clock(alert.last_evaluated_at)}</span> : <span className="text-[var(--muted)]">Not evaluated yet</span>}</div>
            {alert.last_value !== null && <p className="mt-3 text-[var(--muted)]">Value <span className="mono ml-1 text-[13px] text-[var(--text)]">{alert.last_value}</span></p>}
            {alert.state === "ERROR" && alert.last_error && <pre className="mono mt-3 whitespace-pre-wrap rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] p-2 text-[12px] text-[var(--err)] [overflow-wrap:anywhere]">{alert.last_error}</pre>}
          </Card>
          <Card icon={<Send />} hue="amber" title="Notifications">
            <Facts labelWidth={80}>
              <Fact label="Frequency">{alert.notify_frequency === "always" ? "Each time the alert is evaluated" : alert.notify_frequency === "interval" ? `At most every ${(alert.retrigger_seconds ?? 0) / 60} minutes` : "Just once, when the state changes"}{alert.notify_on_ok ? ", and when it returns to OK" : ""}</Fact>
              <Fact label="Emails">{alert.subscribers.length ? alert.subscribers.join(", ") : <span className="text-[var(--muted)]">None</span>}</Fact>
              <Fact label="Send to"><Destinations names={destinationNames} /></Fact>
            </Facts>
          </Card>
          <Card icon={<SlidersHorizontal />} hue="cyan" title="Message template">
            <Facts labelWidth={80}>
              <Fact label="Subject">{alert.notify_subject ?? <span className="text-[var(--muted)]">Default</span>}</Fact>
              <Fact label="Body">{alert.notify_body ?? <span className="text-[var(--muted)]">Default</span>}</Fact>
            </Facts>
          </Card>
        </aside>
      </div>

      {dialog === "share" && (
        <ObjectAccessDialog open kind="alert" objectId={id} title={name} canEdit={canManage} onChanged={refresh} onClose={() => setDialog(null)}
          extra={<AssignOwner alertId={id} owner={alert.owner} onAssigned={() => { setDialog(null); refresh(); }} />} />
      )}
      {dialog === "delete" && (
        <ConfirmDialog title="Move alert to trash" confirmLabel="Move to trash" onClose={() => setDialog(null)} onConfirm={async () => { await api(`/api/alerts/${id}`, { method: "DELETE" }); toast.success("Alert moved to trash"); router.push("/alerts"); }}>
          Move <strong>{name}</strong> to the trash? It stops running. You can restore it from Trash in the workspace.
        </ConfirmDialog>
      )}
      {dialog === "clone" && (
        <NameDialog title="Clone alert" label="Name of the copy" initial={`Clone of ${name}`.slice(0, 200)} confirmLabel="Clone" onClose={() => setDialog(null)}
          onConfirm={async (copyName) => {
            const copy = await api<Alert>(`/api/alerts/${id}/clone`, { method: "POST", body: JSON.stringify({ name: copyName }) });
            toast.success("Alert cloned");
            router.push(`/alerts/detail?id=${copy.id}`);
          }} />
      )}
    </Page>
  );
}
