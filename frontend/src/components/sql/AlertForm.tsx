// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Activity, Bell, ChevronDown, FileCode, Play, Send, SlidersHorizontal, Sigma } from "lucide-react";
import { api } from "@/app/lib";
import { Button, EmptyState, Field, IconTile, Input, PageHeader, Select, Skeleton, SkeletonText, cx, toast, type Hue } from "@/components/shell";
import { AlertDestinations, MessageTemplate, type PendingUrl } from "./AlertNotifications";
import { fullDate } from "./format";
import { ScheduleButton, StateBadge } from "./lists/AlertParts";
import { CHECK } from "./lists/ListParts";
import { MultiSelect } from "./lists/MultiSelect";
import type { Alert, Frequency, ListedQuery, QueryListing, WorkspaceDestination } from "./lists/types";
import type { AlertAggregation, AlertOperator, EmptyState as EmptyRule } from "./types";

const OPERATORS: { value: AlertOperator; label: string }[] = [
  { value: ">", label: "is greater than" },
  { value: ">=", label: "is greater than or equal to" },
  { value: "<", label: "is less than" },
  { value: "<=", label: "is less than or equal to" },
  { value: "==", label: "is equal to" },
  { value: "!=", label: "is not equal to" },
  { value: "is_null", label: "is null" },
  { value: "is_not_null", label: "is not null" },
];
const EMPTY_RULES: { value: EmptyRule; label: string }[] = [
  { value: "UNKNOWN", label: "Show Unknown" },
  { value: "OK", label: "Treat as OK" },
  { value: "TRIGGERED", label: "Treat as triggered" },
  { value: "ERROR", label: "Show an error" },
];
const AGGREGATIONS: { value: AlertAggregation; label: string }[] = [
  { value: "first", label: "None (first row)" },
  { value: "sum", label: "Sum" },
  { value: "avg", label: "Average" },
  { value: "count", label: "Count" },
  { value: "count_distinct", label: "Count distinct" },
  { value: "min", label: "Min" },
  { value: "max", label: "Max" },
  { value: "median", label: "Median" },
  { value: "stddev", label: "Standard deviation" },
];
const FREQUENCIES: { value: Frequency; label: string }[] = [
  { value: "once", label: "Just once, when the state changes" },
  { value: "always", label: "Each time the alert is evaluated" },
  { value: "interval", label: "At most every" },
];
const THRESHOLD_SOURCES: { value: "value" | "column"; label: string }[] = [
  { value: "value", label: "Static value" },
  { value: "column", label: "Column of the result" },
];
const RETRIGGERS = [300, 900, 1800, 3600, 10800, 21600, 43200, 86400, 604800];
const retriggerLabel = (s: number) => (s < 3600 ? `${s / 60} minutes` : s < 86400 ? `${s / 3600} ${s === 3600 ? "hour" : "hours"}` : `${s / 86400} ${s === 86400 ? "day" : "days"}`);

/** Settings card: tinted icon and title; the body collapses. */
function Panel({ icon, hue, title, children, defaultOpen = false }: { icon: ReactNode; hue: Hue; title: string; children: ReactNode; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <section className="rounded-xl border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]">
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="flex h-14 w-full cursor-pointer items-center gap-2.5 rounded-xl px-4 text-left font-semibold hover:bg-[var(--hover)]">
        <IconTile icon={icon} hue={hue} size="sm" />
        <span className="flex-1">{title}</span>
        <ChevronDown size={16} className={cx("text-[var(--muted)] transition-transform", open && "rotate-180")} />
      </button>
      {open && <div className="border-t border-[var(--divider)] p-4">{children}</div>}
    </section>
  );
}

function Card({ icon, hue, title, action, children }: { icon: ReactNode; hue: Hue; title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section aria-label={title} className="rounded-xl border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]">
      <header className="flex min-h-14 items-center gap-2.5 px-4 pt-3">
        <IconTile icon={icon} hue={hue} size="sm" />
        <h2 className="min-w-0 flex-1 truncate font-semibold">{title}</h2>
        {action}
      </header>
      <div className="p-4">{children}</div>
    </section>
  );
}

/** Set when the form lives in an editor tab: the alert comes from the tab and the form stays open instead of navigating. */
export type EmbeddedAlert = { alertId: string; onSaved: (alert: Alert) => void; onClose: () => void };

function FormSkeleton() {
  return (
    <div role="status" aria-label="Loading" className="p-4">
      <div className="mb-6 flex items-center gap-3"><Skeleton className="size-10 rounded-[10px]" /><Skeleton className="h-6 w-72" /><Skeleton className="ml-auto h-8 w-60" /></div>
      <div className="grid gap-4 @4xl:grid-cols-[minmax(0,1fr)_380px]">
        <div className="flex flex-col gap-4">
          <div className="rounded-xl border border-[var(--line)] bg-[var(--panel)] p-4"><SkeletonText lines={5} /></div>
          <div className="rounded-xl border border-[var(--line)] bg-[var(--panel)] p-4"><SkeletonText lines={3} /></div>
        </div>
        <div className="flex flex-col gap-4">
          {[0, 1, 2].map((i) => <div key={i} className="rounded-xl border border-[var(--line)] bg-[var(--panel)] p-4"><Skeleton className="h-4 w-1/3" /></div>)}
        </div>
      </div>
    </div>
  );
}

/** Loads what the editor needs, then mounts it with initial values (no state syncing effects). */
export default function AlertForm({ embedded }: { embedded?: EmbeddedAlert }) {
  const params = useSearchParams();
  const id = embedded?.alertId ?? params.get("id");
  const presetQuery = params.get("query");
  const folder = params.get("folder");
  const [ctx, setCtx] = useState<{ alert: Alert | null; queries: ListedQuery[]; workspace: WorkspaceDestination[] } | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      api<QueryListing>("/api/queries?sort=name&direction=asc"),
      id ? api<Alert>(`/api/alerts/${id}`) : Promise.resolve(null),
      api<WorkspaceDestination[]>("/api/settings/notification-destinations").catch(() => [] as WorkspaceDestination[]),
    ])
      .then(([q, alert, workspace]) => { if (!cancelled) setCtx({ alert, queries: q.items, workspace }); })
      .catch((e: Error) => { if (!cancelled) setError(e.message); });
    return () => { cancelled = true; };
  }, [id]);

  if (error) return <div className="p-4"><EmptyState art="search" title={/not found/i.test(error) ? "Alert not found" : "Could not load the editor"} description={error} action={<Button href="/alerts">Back to alerts</Button>} /></div>;
  if (!ctx) return <div className="@container"><FormSkeleton /></div>;
  return <Editor alert={ctx.alert} queries={ctx.queries} workspace={ctx.workspace} presetQuery={presetQuery} folder={folder} embedded={embedded} />;
}

function Editor({ alert, queries, workspace, presetQuery, folder, embedded }: { alert: Alert | null; queries: ListedQuery[]; workspace: WorkspaceDestination[]; presetQuery: string | null; folder: string | null; embedded?: EmbeddedAlert }) {
  const router = useRouter();
  const initialQuery = alert?.query_id ?? queries.find((q) => q.id === presetQuery)?.id ?? "";
  const [name, setName] = useState(alert?.name ?? (initialQuery ? `${queries.find((q) => q.id === initialQuery)?.name} alert` : "New alert"));
  const [queryId, setQueryId] = useState(initialQuery);
  const [column, setColumn] = useState(alert?.column_name ?? "");
  const [aggregation, setAggregation] = useState<AlertAggregation>(alert?.aggregation ?? "first");
  const [operator, setOperator] = useState<AlertOperator>(alert?.operator ?? ">");
  const [threshold, setThreshold] = useState(alert?.threshold ?? "");
  const [thresholdSource, setThresholdSource] = useState<"value" | "column">(alert?.threshold_column ? "column" : "value");
  const [thresholdColumn, setThresholdColumn] = useState(alert?.threshold_column ?? "");
  const [thresholdAggregation, setThresholdAggregation] = useState<AlertAggregation>(alert?.threshold_aggregation ?? "first");
  const [emptyRule, setEmptyRule] = useState<EmptyRule>(alert?.empty_state ?? "UNKNOWN");
  const [scheduleCron, setScheduleCron] = useState<string | null>(alert?.schedule_cron ?? null);
  const [zone, setZone] = useState(alert?.schedule_timezone ?? (Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"));
  const [frequency, setFrequency] = useState<Frequency>(alert?.notify_frequency ?? "once");
  const [retrigger, setRetrigger] = useState<number>(alert?.retrigger_seconds ?? 3600);
  const [notifyOnOk, setNotifyOnOk] = useState(alert?.notify_on_ok ?? false);
  const [subscribers, setSubscribers] = useState((alert?.subscribers ?? []).join(", "));
  const [destinationIds, setDestinationIds] = useState<string[]>(alert?.destination_ids ?? []);
  const [subject, setSubject] = useState(alert?.notify_subject ?? "");
  const [body, setBody] = useState(alert?.notify_body ?? "");
  const [pending, setPending] = useState<PendingUrl[]>([]);
  const [saving, setSaving] = useState(false);
  const [running, setRunning] = useState(false);
  const [last, setLast] = useState<Alert | null>(alert);
  const [touched, setTouched] = useState<Set<string>>(new Set());

  const query = queries.find((q) => q.id === queryId) ?? null;
  const needsThreshold = operator !== "is_null" && operator !== "is_not_null";
  const nameMissing = name.trim() === "";
  const thresholdMissing = needsThreshold && (thresholdSource === "value" ? threshold.trim() === "" : thresholdColumn.trim() === "");
  const valid = !nameMissing && queryId !== "" && !thresholdMissing;
  const back = alert ? `/alerts/detail?id=${alert.id}` : "/alerts";
  const touch = (field: string) => setTouched((t) => new Set(t).add(field));

  const fields = () => ({
    name: name.trim(), query_id: queryId, column_name: column.trim() || null, aggregation, operator, threshold: needsThreshold && thresholdSource === "value" ? threshold.trim() : null,
    threshold_column: needsThreshold && thresholdSource === "column" ? thresholdColumn.trim() : null, threshold_aggregation: needsThreshold && thresholdSource === "column" ? thresholdAggregation : "first" as AlertAggregation,
    empty_state: emptyRule, schedule_cron: scheduleCron, schedule_timezone: zone, paused: scheduleCron === null ? false : alert?.paused ?? false,
    notify_frequency: frequency, retrigger_seconds: frequency === "interval" ? retrigger : null, notify_on_ok: notifyOnOk,
    subscribers: subscribers.split(/[\s,;]+/).filter(Boolean), destination_ids: destinationIds, notify_subject: subject.trim() || null, notify_body: body.trim() || null,
  });

  async function save() {
    setSaving(true);
    try {
      if (alert) {
        const updated = await api<Alert>(`/api/alerts/${alert.id}`, { method: "PATCH", body: JSON.stringify(fields()) });
        toast.success("Alert saved");
        if (embedded) { embedded.onSaved(updated); setLast(updated); setSaving(false); } else router.push(back);
      } else {
        const { notify_subject, notify_body, ...rest } = fields();
        const destination_urls = pending.map((p) => ({ url: p.url, label: p.label || null }));
        const created = await api<Alert>("/api/alerts", { method: "POST", body: JSON.stringify({ ...rest, destination_urls, ...(folder ? { parent_id: folder } : {}), ...(notify_subject ? { notify_subject } : {}), ...(notify_body ? { notify_body } : {}) }) });
        toast.success("Alert created");
        router.push(`/alerts/detail?id=${created.id}`);
      }
    } catch (e) {
      toast.error(e);
      setSaving(false);
    }
  }

  async function runAlert() {
    if (!alert) return;
    setRunning(true);
    try {
      const r = await api<{ alert: Alert }>(`/api/alerts/${alert.id}/evaluate`, { method: "POST" });
      setLast(r.alert);
      toast.success("Alert evaluated");
    } catch (e) { toast.error(e); }
    setRunning(false);
  }

  const lines = (query?.statement ?? "").split("\n");
  const leave = () => (embedded ? embedded.onClose() : router.push(back));
  return (
    <div className={cx("@container p-4", embedded && "h-full min-h-0 overflow-auto")}>
      <PageHeader breadcrumb={embedded ? undefined : [{ label: "Alerts", href: "/alerts" }, { label: alert ? alert.name || "Untitled alert" : "New alert" }]}
        icon={<Bell />} iconHue="amber"
        title={<Input value={name} onChange={(e) => setName(e.target.value)} onBlur={() => touch("name")} aria-label="Alert name" maxLength={200} invalid={nameMissing && touched.has("name")} placeholder="Alert name"
          wrapperClassName="w-[420px] max-w-full font-semibold [&_input]:text-[16px]" />}
        description={nameMissing && touched.has("name") ? <span className="text-[var(--err)]">Give the alert a name.</span> : "Runs a saved query and tells you when a value crosses a line."}
        actions={(
          <>
            <ScheduleButton cron={scheduleCron} timezone={zone} paused={alert?.paused} onSave={(s) => { setScheduleCron(s.cron); setZone(s.timezone); }} />
            <Button onClick={leave}>{embedded ? "Close" : "Cancel"}</Button>
            <Button variant="primary" onClick={save} disabled={!valid} loading={saving}>{alert ? "Save" : "Create alert"}</Button>
          </>
        )} />

      <div className="grid items-start gap-4 @4xl:grid-cols-[minmax(0,1fr)_380px]">
        <div className="flex min-w-0 flex-col gap-4">
          <Card icon={<FileCode />} hue="cyan" title="Query" action={query && <Button variant="link" href={`/sql?saved=${query.id}`}>Open in SQL editor</Button>}>
            <Field label="Saved query" required error={queryId === "" && touched.has("query") ? "Choose the query this alert runs." : undefined}
              hint="The alert runs this saved query and checks the first row of the result, or an aggregate of one column over every row. To change the SQL, edit the query.">
              <Select value={queryId} onChange={(v) => { setQueryId(v); touch("query"); }} placeholder="Select a saved query" aria-label="Query" className="w-full max-w-[520px]" invalid={queryId === "" && touched.has("query")}
                options={queries.map((q) => ({ value: q.id, label: q.name }))} />
            </Field>
            {queries.length === 0 && <p className="mt-2 text-[var(--muted)]">There are no saved queries yet. <Link href="/sql?new=1" className="text-[var(--link)] hover:underline">Open the SQL editor</Link> and save one first.</p>}
            <div className="mono mt-3 max-h-[320px] overflow-auto rounded-lg border border-[var(--divider)] bg-[var(--surface-1)] py-2 text-[12px] leading-[18px]" aria-label="Query statement">
              {query ? lines.map((l, i) => (
                <div key={i} className="flex"><span className="w-10 shrink-0 select-none pr-3 text-right text-[var(--faint)]">{i + 1}</span><span className="whitespace-pre-wrap [overflow-wrap:anywhere]">{l || " "}</span></div>
              )) : <div className="px-3 text-[var(--muted)]">Choose a saved query to see its statement.</div>}
            </div>
          </Card>

          <Card icon={<Activity />} hue="emerald" title="Latest result"
            action={alert && (
              <>
                <Button href={`/alerts/detail?id=${alert.id}`}>View alert</Button>
                <Button icon={<Play />} onClick={runAlert} loading={running}>Run alert</Button>
              </>
            )}>
            {last && last.last_evaluated_at ? (
              <div>
                <div className="flex flex-wrap items-center gap-2"><StateBadge state={last.state} /><span className="text-[var(--muted)]">Last evaluated {fullDate(last.last_evaluated_at)}</span></div>
                {last.last_value !== null && <p className="mt-3 text-[var(--muted)]">Value checked <span className="mono ml-1 text-[13px] text-[var(--text)]">{last.last_value}</span>{last.threshold_column && last.last_threshold !== null && <> against <span className="mono ml-1 text-[13px] text-[var(--text)]">{last.last_threshold}</span></>}</p>}
                {last.last_error && <pre className="mono mt-3 whitespace-pre-wrap rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] p-2 text-[12px] text-[var(--err)] [overflow-wrap:anywhere]">{last.last_error}</pre>}
              </div>
            ) : <EmptyState art="chart" compact title="No results yet" description={alert ? "Choose Run alert to evaluate the saved alert and see the value it checks." : "Create the alert, then run it to see the value it checks."} />}
          </Card>
        </div>

        <aside aria-label="Alert settings" className="flex flex-col gap-4">
          <Panel icon={<Sigma />} hue="violet" title="Condition" defaultOpen>
            <div className="flex flex-col gap-3">
              <Field label="Column" hint="Leave empty to check the first column."><Input value={column} onChange={(e) => setColumn(e.target.value)} placeholder="First column" wrapperClassName="w-full" /></Field>
              <Field label="Aggregation" hint="None checks the first row of the result."><Select value={aggregation} onChange={setAggregation} options={AGGREGATIONS} className="w-full" aria-label="Aggregation" /></Field>
              <Field label="Trigger when the value"><Select value={operator} onChange={setOperator} options={OPERATORS} className="w-full" aria-label="Operator" /></Field>
              {needsThreshold && (
                <>
                  <Field label="Compare with"><Select value={thresholdSource} onChange={setThresholdSource} options={THRESHOLD_SOURCES} className="w-full" aria-label="Compare with" /></Field>
                  {thresholdSource === "value" ? (
                    <Field label="Value" required error={thresholdMissing && touched.has("threshold") ? "Enter the value to compare with." : undefined}>
                      <Input value={threshold} onChange={(e) => setThreshold(e.target.value)} onBlur={() => touch("threshold")} placeholder="For example 100" wrapperClassName="w-full" invalid={thresholdMissing && touched.has("threshold")} />
                    </Field>
                  ) : (
                    <>
                      <Field label="Threshold column" required error={thresholdMissing && touched.has("threshold") ? "Enter the name of the column to compare with." : undefined}
                        hint="A column of the query result, read again at every run. It must hold a number for greater than and less than.">
                        <Input value={thresholdColumn} onChange={(e) => setThresholdColumn(e.target.value)} onBlur={() => touch("threshold")} placeholder="For example daily_limit" wrapperClassName="w-full" invalid={thresholdMissing && touched.has("threshold")} />
                      </Field>
                      <Field label="Threshold aggregation" hint="None uses the first row of that column."><Select value={thresholdAggregation} onChange={setThresholdAggregation} options={AGGREGATIONS} className="w-full" aria-label="Threshold aggregation" /></Field>
                    </>
                  )}
                </>
              )}
              <Field label="If the query returns no rows"><Select value={emptyRule} onChange={setEmptyRule} options={EMPTY_RULES} className="w-full" aria-label="Empty result" /></Field>
            </div>
          </Panel>
          <Panel icon={<Send />} hue="amber" title="Notifications" defaultOpen>
            <div className="flex flex-col gap-4">
              <Field label="When the alert is triggered, notify"><Select value={frequency} onChange={setFrequency} options={FREQUENCIES} className="w-full" aria-label="Notification frequency" /></Field>
              {frequency === "interval" && (
                <Field label="At most every"><Select<string> value={String(retrigger)} onChange={(v) => setRetrigger(Number(v))} className="w-full" aria-label="Notify again after"
                  options={(RETRIGGERS.includes(retrigger) ? RETRIGGERS : [retrigger, ...RETRIGGERS]).map((s) => ({ value: String(s), label: retriggerLabel(s) }))} /></Field>
              )}
              <label className="flex cursor-pointer items-center gap-2"><input type="checkbox" checked={notifyOnOk} onChange={(e) => setNotifyOnOk(e.target.checked)} className={CHECK} />Also notify when the alert returns to OK</label>
              <Field label="Email addresses" hint="Told through the workspace mail server (Settings, Notifications). Separate several with commas. Only scheduled runs notify.">
                <Input value={subscribers} onChange={(e) => setSubscribers(e.target.value)} placeholder="name@example.com" wrapperClassName="w-full" aria-label="Email addresses" />
              </Field>
              <div>
                <div className="mb-1 font-medium">Workspace destinations</div>
                <MultiSelect variant="field" label="Destinations" placeholder="Select destinations" value={destinationIds} onChange={setDestinationIds}
                  options={workspace.map((w) => ({ value: w.id, label: w.name }))} emptyText="No destinations yet" />
                <Link href="/settings/workspace/notifications/notification-destinations" className="mt-1.5 inline-block text-[var(--link)] hover:underline">Manage notification destinations</Link>
              </div>
              <div>
                <div className="mb-1 font-medium">Destination URLs for this alert</div>
                <AlertDestinations alertId={alert?.id} pending={pending} onPending={setPending} />
              </div>
            </div>
          </Panel>
          <Panel icon={<SlidersHorizontal />} hue="cyan" title="Advanced">
            <MessageTemplate subject={subject} body={body} onSubject={setSubject} onBody={setBody} />
          </Panel>
        </aside>
      </div>
    </div>
  );
}
