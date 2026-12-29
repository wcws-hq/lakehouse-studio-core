// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronDown, ChevronRight, Download, RefreshCw, ScrollText } from "lucide-react";
import { Fragment, useState } from "react";
import { API } from "@/app/lib";
import { Page, Toolbar } from "@/components/admin/SettingsShell";
import { ErrorBanner, Pager, Search, Select, cx, fmtTime, rowCls, td, th, useFetch } from "@/components/admin/ui";
import { Badge, Button, EmptyState, IconButton, Input, Skeleton, buttonClass, type BadgeTone } from "@/components/shell";

type Entry = {
  id: string; ts: string; source: string; actor: string; action: string; target_type: string | null; target: string;
  outcome: string; details: Record<string, unknown> | null;
};
type AuditData = { items: Entry[]; total: number; unavailable: string[]; facets: { sources: string[]; actors: string[]; actions: string[] } };

const PAGE = 25;
const COLUMNS = 7;

const SOURCE_LABELS: Record<string, string> = { account: "Account", control: "Control plane" };
const SOURCE_TONES: Record<string, BadgeTone> = { account: "info", control: "warn" };

function SourceBadge({ source }: { source: string }) {
  return <Badge tone={SOURCE_TONES[source] ?? "violet"}>{SOURCE_LABELS[source] ?? source}</Badge>;
}

const OUTCOME: Record<string, { tone: BadgeTone; label: string }> = {
  success: { tone: "ok", label: "Success" }, failed: { tone: "err", label: "Failed" }, failure: { tone: "err", label: "Failed" }, denied: { tone: "err", label: "Denied" },
};

function OutcomeBadge({ outcome }: { outcome: string }) {
  const o = OUTCOME[outcome];
  return <Badge tone={o?.tone ?? "neutral"} dot>{o?.label ?? outcome}</Badge>;
}

export default function AuditLogPage() {
  const [q, setQ] = useState("");
  const [source, setSource] = useState("");
  const [actor, setActor] = useState("");
  const [action, setAction] = useState("");
  const [since, setSince] = useState("");
  const [page, setPage] = useState(0);
  const [open, setOpen] = useState<string | null>(null);

  const filters = new URLSearchParams();
  if (q) filters.set("q", q);
  if (source) filters.set("workspace", source);
  if (actor) filters.set("actor", actor);
  if (action) filters.set("action", action);
  if (since) filters.set("since", since);
  const paged = new URLSearchParams(filters);
  paged.set("limit", String(PAGE));
  paged.set("offset", String(page * PAGE));
  const log = useFetch<AuditData>(`/api/account/audit?${paged}`, 15000);
  const data = log.data;
  const facets = data?.facets;
  const change = <T,>(set: (v: T) => void) => (v: T) => { set(v); setPage(0); setOpen(null); };
  const filtered = q !== "" || source !== "" || actor !== "" || action !== "" || since !== "";

  return (
    <Page title="Audit log" icon={<ScrollText />} iconHue="rose"
      description="Changes made in every workspace, in the control plane and at the account level, newest first. Each workspace keeps its own entries for its retention period."
      right={(
        <>
          <a href={`${API}/api/account/audit/export?${filters}`} download className={buttonClass("default", "md", "[&_svg]:size-4")}><Download />Export CSV</a>
          <Button icon={<RefreshCw />} onClick={log.reload}>Refresh</Button>
        </>
      )}>
      {log.error && <ErrorBanner onRetry={log.reload}>{log.error}</ErrorBanner>}
      {data && data.unavailable.length > 0 && <ErrorBanner>These audit logs could not be read: {data.unavailable.join(", ")}.</ErrorBanner>}
      <Toolbar>
        <Search className="w-60" value={q} onChange={change(setQ)} placeholder="Search the audit log" />
        <Select label="Filter by source" className="w-36" value={source} onChange={change(setSource)}
          options={[{ value: "", label: "All sources" }, ...(facets?.sources ?? []).map((s) => ({ value: s, label: SOURCE_LABELS[s] ?? s }))]} />
        <Select label="Filter by actor" className="w-44" value={actor} onChange={change(setActor)}
          options={[{ value: "", label: "All actors" }, ...(facets?.actors ?? []).map((a) => ({ value: a, label: a }))]} />
        <Select label="Filter by action" className="w-48" value={action} onChange={change(setAction)}
          options={[{ value: "", label: "All actions" }, ...(facets?.actions ?? []).map((a) => ({ value: a, label: a }))]} />
        <label className="flex items-center gap-2">
          <span className="text-[var(--muted)]">Since</span>
          <Input type="date" aria-label="Show entries since" wrapperClassName="w-40" value={since} onChange={(e) => change(setSince)(e.target.value)} />
        </label>
      </Toolbar>
      <div className="@container overflow-x-auto">
        <table className="w-full table-fixed border-separate border-spacing-0 text-[13px] @max-[820px]:[&_:is(th,td,col):nth-child(4)]:hidden @max-[820px]:[&_:is(th,td,col):nth-child(6)]:hidden">
          <colgroup><col style={{ width: 40 }} /><col style={{ width: 176 }} /><col style={{ width: 124 }} /><col /><col /><col /><col style={{ width: 104 }} /></colgroup>
          <thead>
            <tr><th className={th} aria-label="Details" /><th className={th}>Time</th><th className={th}>Source</th><th className={th}>Actor</th><th className={th}>Action</th><th className={th}>Target</th><th className={th}>Outcome</th></tr>
          </thead>
          <tbody>
            {!data && !log.error && Array.from({ length: 8 }, (_, i) => (
              <tr key={i}>{Array.from({ length: COLUMNS }, (_, c) => <td key={c} className={td}><Skeleton className="h-3" style={{ width: c === 0 ? 16 : `${48 + ((i + c) % 4) * 12}%` }} /></td>)}</tr>
            ))}
            {(data?.items ?? []).map((e) => {
              const isOpen = open === e.id;
              return (
                <Fragment key={e.id}>
                  <tr className={cx(rowCls, "align-top", isOpen && "bg-[var(--zebra)]")}>
                    <td className={td}>
                      <IconButton size="sm" label={`${isOpen ? "Hide" : "Show"} details of ${e.action}`} aria-expanded={isOpen} icon={isOpen ? <ChevronDown /> : <ChevronRight />} onClick={() => setOpen(isOpen ? null : e.id)} />
                    </td>
                    <td className={cx(td, "whitespace-nowrap")}>{fmtTime(e.ts)}</td>
                    <td className={td}><SourceBadge source={e.source} /></td>
                    <td className={cx(td, "truncate")} title={e.actor}>{e.actor}</td>
                    <td className={cx(td, "mono truncate text-[12px]")} title={e.action}>{e.action}</td>
                    <td className={cx(td, "truncate")} title={e.target}>{e.target || "-"}</td>
                    <td className={td}><OutcomeBadge outcome={e.outcome} /></td>
                  </tr>
                  {isOpen && (
                    <tr className="border-b border-[var(--divider)]">
                      <td colSpan={COLUMNS} className="px-3 pb-3 pl-12">
                        <dl className="grid grid-cols-[120px_1fr] gap-y-1.5 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3">
                          <dt className="text-[var(--muted)]">Entry</dt><dd className="mono break-all text-[12px]">{e.id}</dd>
                          <dt className="text-[var(--muted)]">Time</dt><dd className="mono text-[12px]">{e.ts}</dd>
                          <dt className="text-[var(--muted)]">Actor</dt><dd className="break-all">{e.actor}</dd>
                          <dt className="text-[var(--muted)]">Target</dt><dd className="break-all">{e.target || "-"}</dd>
                          {e.target_type && <><dt className="text-[var(--muted)]">Target type</dt><dd>{e.target_type}</dd></>}
                          <dt className="text-[var(--muted)]">Details</dt>
                          <dd>{e.details ? <pre className="mono max-h-64 overflow-auto whitespace-pre-wrap break-all text-[12px]">{JSON.stringify(e.details, null, 2)}</pre> : <span className="text-[var(--muted)]">None recorded</span>}</dd>
                        </dl>
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
        {data && data.items.length === 0 && (
          <EmptyState art={filtered ? "search" : "list"} title={filtered ? "No audit entries match" : "No audit entries yet"}
            description={filtered ? "Try a wider time range or clear a filter." : "Changes made in any workspace or in the account console are recorded here."} />
        )}
      </div>
      {data && data.total > 0 && <Pager page={page} pages={Math.ceil(data.total / PAGE)} onPage={(p) => { setPage(p); setOpen(null); }} total={data.total} label="entries" />}
    </Page>
  );
}
