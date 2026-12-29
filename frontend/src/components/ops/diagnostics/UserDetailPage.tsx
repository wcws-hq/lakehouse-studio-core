// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Download, Eye, Footprints, Trash2, TriangleAlert, User } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState, type ReactNode } from "react";
import { Search } from "@/components/admin/ui";
import { Badge, Button, Dialog, EmptyState, Field, Input, Page, PageHeader, Select, Skeleton, SkeletonText, toast, cx } from "@/components/shell";
import { fmtMs } from "@/components/ops/dashboard/ui";
import { DIAG_HREF, MANAGE_HINT, dx, isoAgo, issueHref, qs, useBusy, useDebounced, useDx, type DiagAccess } from "./api";
import { DiagGate } from "./Gate";
import type { EraseResult, Settings, Timeline, TimelineItem, TimelineSession, TimelineType } from "./types";
import { CountChip, GatedButton, LoadError, Section, StatusCode, TraceId, When } from "./ui";

const TYPES: TimelineType[] = ["request", "pageview", "error", "audit", "action", "report"];
const CHUNK = 100;
const WINDOWS = [
  { value: "", label: "Any time", ms: 0 },
  { value: "1h", label: "Last hour", ms: 3_600_000 },
  { value: "24h", label: "Last 24 hours", ms: 86_400_000 },
  { value: "7d", label: "Last 7 days", ms: 7 * 86_400_000 },
  { value: "30d", label: "Last 30 days", ms: 30 * 86_400_000 },
];
const TYPE_TONE = { request: "neutral", pageview: "info", error: "err", audit: "violet", action: "cyan", report: "warn" } as const;

function Row({ item, onSession }: { item: TimelineItem; onSession: (id: string) => void }) {
  return (
    <li className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-[var(--divider)] px-1 py-2 text-[13px] last:border-b-0">
      <When iso={item.ts} className="w-24 shrink-0 text-[var(--muted)]" />
      <Badge tone={TYPE_TONE[item.type]} className="w-[72px] justify-center">{item.type}</Badge>
      <span className="min-w-0 flex-1 basis-60 break-words">
        {item.type === "request" && item.method ? (
          <span className="inline-flex flex-wrap items-baseline gap-x-2"><span className="mono text-[12px]">{item.method}</span><span className="break-all">{item.route}</span><StatusCode status={item.status} />{item.duration_ms !== null && <span className="tnum text-[var(--muted)]">{fmtMs(item.duration_ms)}</span>}</span>
        ) : item.type === "error" && item.issue_id !== null ? (
          <Link href={issueHref(item.issue_id, item.occurrence_id)} className="text-[var(--link)] hover:underline">{item.summary}</Link>
        ) : item.type === "action" ? <span>{item.label ?? item.summary}{item.route && <span className="ml-2 mono text-[12px] text-[var(--muted)]">{item.route}</span>}</span>
        : item.summary}
      </span>
      {item.trace_id && <TraceId id={item.trace_id} />}
      {item.session_id && <button type="button" onClick={() => onSession(item.session_id!)} title={`Show only session ${item.session_id}`} className="mono text-[11px] text-[var(--muted)] hover:text-[var(--text)] hover:underline">{item.session_id.slice(0, 8)}</button>}
    </li>
  );
}

/** One older slice of the timeline, fetched when "Load older" is pressed; it offers the next one in turn. */
function OlderChunk({ base, before, onSession }: { base: string; before: string; onSession: (id: string) => void }) {
  const [more, setMore] = useState(false);
  const chunk = useDx<Timeline>(`${base}${base.includes("?") ? "&" : "?"}before=${encodeURIComponent(before)}`);
  const { data, error } = chunk;
  if (error && !data) return <li className="list-none"><LoadError error={error} onRetry={chunk.refresh} what="older activity" /></li>;
  if (!data) return <li role="status" aria-label="Loading older activity" className="list-none py-2"><Skeleton className="h-8 rounded" /></li>;
  return (
    <>
      {data.items.map((it, i) => <Row key={`${it.ts}-${i}`} item={it} onSession={onSession} />)}
      {data.next_before && (more ? <OlderChunk base={base} before={data.next_before} onSession={onSession} /> : <li className="list-none pt-3 text-center"><Button onClick={() => setMore(true)}>Load older</Button></li>)}
    </>
  );
}

function SessionList({ sessions, active, onPick }: { sessions: TimelineSession[]; active: string; onPick: (id: string) => void }) {
  if (sessions.length === 0) return <p className="text-[var(--muted)]">No sessions in this period.</p>;
  return (
    <ul className="max-h-[300px] space-y-1 overflow-auto">
      {sessions.map((s) => (
        <li key={s.session_id}>
          <button type="button" aria-pressed={active === s.session_id} onClick={() => onPick(active === s.session_id ? "" : s.session_id)}
            className={cx("w-full rounded-md border px-2.5 py-1.5 text-left text-[13px] hover:bg-[var(--hover)]", active === s.session_id ? "border-[var(--accent-line)] bg-[var(--selected)]" : "border-[var(--divider)]")}>
            <span className="flex flex-wrap items-center gap-x-2"><span className="mono text-[12px]">{s.session_id.slice(0, 10)}</span>{s.errors > 0 && <Badge tone="err">{s.errors} {s.errors === 1 ? "error" : "errors"}</Badge>}</span>
            <span className="block text-[12px] text-[var(--muted)]"><When iso={s.first_ts} /> to <When iso={s.last_ts} /> · {s.items} items · {s.routes} routes</span>
          </button>
        </li>
      ))}
    </ul>
  );
}

function EraseDialog({ userId, username, onClose, onErased }: { userId: string; username: string; onClose: () => void; onErased: () => void }) {
  const [typed, setTyped] = useState("");
  const [result, setResult] = useState<EraseResult | null>(null);
  const { busy, run } = useBusy();
  const ok = typed.trim() === username;
  const erase = () => run(async () => {
    const r = await dx.eraseUser(userId);
    setResult(r);
    onErased();
  });
  if (result) {
    const rows = Object.entries(result.erased);
    return (
      <Dialog title="Diagnostics data erased" onClose={onClose} width={440} footer={<Button variant="primary" onClick={onClose}>Done</Button>}>
        <p className="mb-2">Everything diagnostics held about {username} is gone. Their account itself is untouched.</p>
        <ul className="divide-y divide-[var(--divider)] text-[13px]">{rows.map(([k, n]) => <li key={k} className="flex justify-between py-1.5"><span className="text-[var(--muted)]">{k.replace(/_/g, " ")}</span><span className="tnum">{n.toLocaleString()}</span></li>)}</ul>
      </Dialog>
    );
  }
  return (
    <Dialog title={`Erase diagnostics data for ${username}`} onClose={onClose} width={480}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="danger" loading={busy} disabled={!ok} onClick={() => void erase()}>Erase their data</Button></>}>
      <div className="space-y-3">
        <p className="flex items-start gap-2 text-[var(--warn)]"><TriangleAlert size={16} className="mt-0.5 shrink-0" aria-hidden />This removes their request log, UX trail, reports and preferences, and strips their name from recorded errors. Issue user counts are recomputed. It cannot be undone, and the erase itself is audited.</p>
        <Field label={<>Type <span className="mono">{username}</span> to confirm</>}>
          <Input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" spellCheck={false} placeholder={username} invalid={typed !== "" && !ok} />
        </Field>
      </div>
    </Dialog>
  );
}

function UxTrailCard({ userId, username, access }: { userId: string; username: string; access: DiagAccess }) {
  const settings = useDx<Settings>("/settings");
  const [days, setDays] = useState("7");
  const { busy, run } = useBusy();
  const n = Number(days);
  const valid = Number.isInteger(n) && n >= 1 && n <= 30;
  const entry = settings.data?.ux_trail.users.find((u) => u.user_id === userId);
  const on = !!entry;
  const turnOn = () => run(async () => {
    await dx.putUxTrail(userId, n);
    toast.success(`Full UX trail on for ${username} for ${n} ${n === 1 ? "day" : "days"}`);
    settings.refresh();
  });
  const turnOff = () => run(async () => {
    await dx.deleteUxTrail(userId);
    toast.success(`Full UX trail off for ${username}`);
    settings.refresh();
  });
  return (
    <Section title="Full UX trail" note="Also records clicks and field-level actions (names and roles only, never values).">
      {settings.error && !settings.data ? <LoadError error={settings.error} onRetry={settings.refresh} what="the UX trail state" /> : !settings.data ? <Skeleton className="h-8 w-48" /> : (
        <div className="space-y-2">
          <p className="text-[13px]">{on ? <><Badge tone="ok" dot>On</Badge> until {new Date(entry.until).toLocaleString()}</> : <Badge dot>Off</Badge>}</p>
          <div className="flex flex-wrap items-center gap-2">
            <GatedButton allowed={access.manage} hint={MANAGE_HINT}>
              <span className="flex flex-wrap items-center gap-2">
                <Input type="number" min={1} max={30} step={1} value={days} onChange={(e) => setDays(e.target.value)} invalid={!valid} aria-label="Days" wrapperClassName="w-20" disabled={!access.manage || busy} />
                <Button icon={<Footprints />} loading={busy} disabled={!access.manage || !valid} onClick={() => void turnOn()}>{on ? "Extend" : "Turn on"} for {valid ? n : "N"} {n === 1 ? "day" : "days"}</Button>
                {on && <Button variant="ghost" loading={busy} disabled={!access.manage} onClick={() => void turnOff()}>Turn off</Button>}
              </span>
            </GatedButton>
          </div>
          {!valid && <p role="alert" className="text-[12px] text-[var(--err)]">Choose 1 to 30 days.</p>}
        </div>
      )}
    </Section>
  );
}

function Body({ userId, access }: { userId: string; access: DiagAccess }) {
  const [types, setTypes] = useState<TimelineType[]>([]);
  const [windowKey, setWindowKey] = useState("");
  const [since, setSince] = useState("");
  const [route, setRoute] = useState("");
  const [session, setSession] = useState("");
  const [erasing, setErasing] = useState(false);
  const { busy: exporting, run } = useBusy();
  const droute = useDebounced(route).trim();
  const base = `/users/${encodeURIComponent(userId)}/timeline${qs({ types: types.join(","), since, route: droute, session_id: session, limit: CHUNK })}`;
  const timeline = useDx<Timeline>(base);
  const { data, error } = timeline;
  const filtered = types.length > 0 || since || droute || session;
  const crumbs = [{ label: "Operations", href: "/ops" }, { label: "Diagnostics", href: DIAG_HREF }, { label: "Users", href: `${DIAG_HREF}${qs({ tab: "users" })}` }, { label: data?.user.username ?? "Person" }];
  const toggle = (t: TimelineType) => setTypes(types.includes(t) ? types.filter((x) => x !== t) : [...types, t]);

  if (error?.status === 404) {
    return <Page><PageHeader icon={<User />} title="Person not found" breadcrumb={crumbs} /><EmptyState title="Diagnostics has no record of this person" description="They may have been erased, or the link is wrong." action={<Button href={`${DIAG_HREF}${qs({ tab: "users" })}`}>Back to people</Button>} /></Page>;
  }
  if (!data) {
    return (
      <Page>
        <PageHeader icon={<User />} title={error ? "Person" : <Skeleton className="h-6 w-48" />} breadcrumb={crumbs} />
        {error ? <LoadError error={error} onRetry={timeline.refresh} what="this person's activity" /> : <SkeletonText lines={5} />}
      </Page>
    );
  }
  const u = data.user;
  const name = u.display_name || u.username;
  const stat = (label: string, value: ReactNode) => <div><div className="text-[12px] text-[var(--muted)]">{label}</div><div className="text-[13px] font-medium">{value}</div></div>;
  return (
    <Page>
      <PageHeader icon={<User />} iconHue="cyan" title={name} breadcrumb={crumbs}
        description={<span className="flex flex-wrap items-center gap-x-5 gap-y-1">{u.display_name && <span className="mono text-[12px]">{u.username}</span>}{stat("Last active", <When iso={u.last_active} />)}{stat("Requests", <span className="tnum">{u.requests.toLocaleString()}</span>)}{stat("Errors", <span className={cx("tnum", u.errors > 0 && "text-[var(--err)]")}>{u.errors.toLocaleString()}</span>)}</span>}
        actions={(
          <>
            <Button icon={<Download />} loading={exporting} onClick={() => void run(() => dx.exportUser(u.user_id, u.username))}>Download their data</Button>
            <GatedButton allowed={access.manage} hint={MANAGE_HINT}>
              <Button variant="danger" icon={<Trash2 />} disabled={!access.manage} onClick={() => setErasing(true)}>Erase their diagnostics data</Button>
            </GatedButton>
          </>
        )} />
      <p className="mb-4 flex items-center gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2 text-[12px] text-[var(--muted)]"><Eye size={14} className="shrink-0" aria-hidden />Every view of this page is recorded in the audit log as diagnostics.user.read.</p>

      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_340px]">
        <Section title="Timeline" note="Newest first.">
          <div className="mb-3 flex flex-wrap items-center gap-2">
            {TYPES.map((t) => <CountChip key={t} label={t} selected={types.includes(t)} onClick={() => toggle(t)} />)}
            <Select aria-label="Time window" value={windowKey} onChange={(v) => { setWindowKey(v); const w = WINDOWS.find((x) => x.value === v); setSince(w && w.ms > 0 ? isoAgo(w.ms) : ""); }} options={WINDOWS} />
            <Search value={route} onChange={setRoute} placeholder="Route contains" className="w-[180px]" />
            {session && <Badge tone="info">Session {session.slice(0, 8)}</Badge>}
            {filtered && <Button variant="ghost" size="sm" onClick={() => { setTypes([]); setWindowKey(""); setSince(""); setRoute(""); setSession(""); }}>Clear filters</Button>}
          </div>
          <div className={timeline.fetching ? "opacity-70 transition-opacity" : undefined} aria-busy={timeline.fetching}>
            {error && <p role="alert" className="mb-2 text-[13px] text-[var(--warn)]">The last read failed: {error.message}. Showing the previous list.</p>}
            {data.items.length === 0 ? <p className="py-10 text-center text-[var(--muted)]">{filtered ? "Nothing matches these filters." : "No activity recorded for this person."}</p> : (
              <ol className="[&>li:last-child]:border-b-0">
                {data.items.map((it, i) => <Row key={`${it.ts}-${i}`} item={it} onSession={setSession} />)}
                {data.next_before && <OlderMore key={base} base={base} before={data.next_before} onSession={setSession} />}
              </ol>
            )}
          </div>
        </Section>
        <div className="min-w-0 space-y-4">
          <Section title="Sessions" note="Pick one to show only its activity."><SessionList sessions={data.sessions} active={session} onPick={setSession} /></Section>
          <UxTrailCard userId={u.user_id} username={u.username} access={access} />
        </div>
      </div>
      {erasing && <EraseDialog userId={u.user_id} username={u.username} onClose={() => setErasing(false)} onErased={timeline.refresh} />}
    </Page>
  );
}

/** "Load older" under the first slice; the button is a list item so it sits inside the timeline list. */
function OlderMore({ base, before, onSession }: { base: string; before: string; onSession: (id: string) => void }) {
  const [open, setOpen] = useState(false);
  return open ? <OlderChunk base={base} before={before} onSession={onSession} /> : <li className="pt-3 text-center"><Button onClick={() => setOpen(true)}>Load older</Button></li>;
}

export default function UserDetailPage() {
  const { id } = useParams<{ id: string }>();
  let userId = id;
  try { userId = decodeURIComponent(id); } catch { /* keep the raw segment */ }
  return <DiagGate need="users">{(access) => <Body userId={userId} access={access} />}</DiagGate>;
}
