// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Check, Eye, Inbox, RefreshCw, Trash2, X } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Page, Toolbar } from "@/components/admin/SettingsShell";
import { ConfirmDialog, ErrorBanner, Pager, Search, useFetch } from "@/components/admin/ui";
import { relativeTime } from "@/components/notify/format";
import { Badge, Button, EmptyState, Table, Tabs, toast, type Column } from "@/components/shell";
import { ApproveLinkDialog, BulkDialog, DecisionDialog, DetailDialog } from "./AccessRequestsDialogs";
import {
  SETTINGS_HREF, STATUS, accessRequestsApi, fmtWhen, notifyAccessRequestsChanged,
  type AccessList, type AccessRequest, type AccessStatus, type ApproveResponse, type BulkAction,
} from "./AccessRequestsApi";
import { useDebounced } from "./IdentityTypes";
import type { AccountSettingsView } from "./SettingsTypes";

type Tab = "pending" | "invited" | "declined" | "all";
const PAGE_SIZE = 20;
/** Requests that can still be decided. An approved row is one whose invitation could not be created yet, so approving it again retries. */
const OPEN: AccessStatus[] = ["pending", "approved"];

/** Public access requests: review, approve (creates an invitation) or decline, one at a time or in bulk. */
export default function AccessRequestsPage() {
  const [tab, setTab] = useState<Tab>("pending");
  const [q, setQ] = useState("");
  const [page, setPage] = useState(0);
  const term = useDebounced(q.trim());
  const [state, setState] = useState<{ key: string; data?: AccessList; error?: string }>({ key: "" });
  const [attempt, setAttempt] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [deciding, setDeciding] = useState<{ action: BulkAction; request: AccessRequest } | null>(null);
  const [bulk, setBulk] = useState<{ action: BulkAction; ids: string[]; labels: Record<string, string> } | null>(null);
  const [detail, setDetail] = useState<string | null>(null);
  const [link, setLink] = useState<ApproveResponse | null>(null);
  const [deleting, setDeleting] = useState<AccessRequest | null>(null);
  const seen = useRef(new Map<string, AccessRequest>());
  const settings = useFetch<AccountSettingsView>("/api/account/settings");

  const key = `${tab}|${term}|${page}|${attempt}`;
  useEffect(() => {
    let alive = true;
    accessRequestsApi.list(tab === "all" ? "" : tab, term, PAGE_SIZE, page * PAGE_SIZE).then(
      (data) => { if (alive) { for (const r of data.items) seen.current.set(r.id, r); setState({ key, data }); } },
      (e: unknown) => { if (alive) setState({ key, error: e instanceof Error ? e.message : String(e) }); });
    return () => { alive = false; };
  }, [tab, term, page, key]);

  const data = state.data;
  const loading = state.key !== key && !data;
  const rows = useMemo(() => data?.items ?? [], [data]);
  const counts = data?.counts;
  const total = counts ? counts.pending + counts.approved + counts.invited + counts.declined : undefined;

  const reload = useCallback(() => { setAttempt((n) => n + 1); notifyAccessRequestsChanged(); }, []);
  const changeTab = (t: Tab) => { setTab(t); setPage(0); setSelected(new Set()); };
  const openRows = rows.filter((r) => OPEN.includes(r.status));
  const allSelected = openRows.length > 0 && openRows.every((r) => selected.has(r.id));
  const toggle = (id: string) => setSelected((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const toggleAll = () => setSelected((s) => { const n = new Set(s); for (const r of openRows) { if (allSelected) n.delete(r.id); else n.add(r.id); } return n; });
  const bulkIds = [...selected].slice(0, 100);
  const openBulk = (action: BulkAction) => setBulk({ action, ids: bulkIds, labels: Object.fromEntries(bulkIds.map((id) => [id, seen.current.get(id)?.email ?? id])) });

  function approved(res: ApproveResponse) {
    reload();
    setSelected((s) => { const n = new Set(s); n.delete(res.request.id); return n; });
    if (res.link) setLink(res);
    else if (res.emailed) toast.success(`Invitation emailed to ${res.request.email}`);
    else toast.success(`${res.request.email} already has an invitation`);
  }

  const columns: Column<AccessRequest>[] = [
    { key: "sel", width: "40px", header: <input type="checkbox" className="size-4 cursor-pointer accent-[var(--accent)]" aria-label="Select all open requests on this page" checked={allSelected} disabled={openRows.length === 0} onChange={toggleAll} />,
      cell: (r) => OPEN.includes(r.status) ? <input type="checkbox" className="size-4 cursor-pointer accent-[var(--accent)]" aria-label={`Select ${r.email}`} checked={selected.has(r.id)} onChange={() => toggle(r.id)} /> : null },
    { key: "name", header: "Name", cell: (r) => (
      <button type="button" onClick={() => setDetail(r.id)} title={`Open details for ${r.name}`} className="max-w-full cursor-pointer truncate rounded text-left font-medium text-[var(--accent-text)] hover:underline">{r.name}</button>
    ) },
    { key: "email", header: "Email", cell: (r) => <span title={r.email}>{r.email}</span> },
    { key: "company", header: "Company", cell: (r) => <span title={r.company}>{r.company || <span className="text-[var(--muted)]">-</span>}</span> },
    { key: "who", header: "Role, team size", width: "150px", cell: (r) => {
      const t = [r.role, r.team_size].filter(Boolean).join(", ");
      return <span title={t}>{t || <span className="text-[var(--muted)]">-</span>}</span>;
    } },
    { key: "at", header: "Requested", width: "110px", cell: (r) => <span title={fmtWhen(r.created_at)}>{relativeTime(r.created_at * 1000)}</span> },
    { key: "status", header: "Status", width: "104px", cell: (r) => <Badge tone={STATUS[r.status].tone} dot>{STATUS[r.status].label}</Badge> },
    { key: "by", header: "Decided by", width: "130px", cell: (r) => r.decided_by ? <span title={r.decided_by.name}>{r.decided_by.name}</span> : <span className="text-[var(--muted)]">-</span> },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "230px", align: "right", cell: (r) => (
      <span className="flex justify-end gap-1.5">
        <Button size="sm" variant="ghost" icon={<Eye />} onClick={() => setDetail(r.id)} aria-label={`View details of ${r.email}`}>Details</Button>
        {OPEN.includes(r.status) && <>
          <Button size="sm" variant="primary" icon={<Check />} onClick={() => setDeciding({ action: "approve", request: r })} aria-label={`Approve ${r.email}`}>Approve</Button>
          <Button size="sm" variant="danger" icon={<X />} onClick={() => setDeciding({ action: "decline", request: r })} aria-label={`Decline ${r.email}`}>Decline</Button>
        </>}
        {r.status === "declined" && <Button size="sm" variant="danger" icon={<Trash2 />} onClick={() => setDeleting(r)} aria-label={`Delete request from ${r.email}`}>Delete</Button>}
      </span>
    ) },
  ];

  const formOn = settings.data?.settings.access_requests_enabled;
  const filtered = term !== "" || tab !== "all";
  const empty = state.error ? null : term
    ? <EmptyState art="search" title="No request matches your search" description="Try a different name, email or company, or clear the search." />
    : <EmptyState art="list" title={filtered ? `No ${tab} requests` : "No access requests yet"}
        description={formOn === undefined ? "Requests from the public form show up here."
          : formOn ? "The public request form is on. When someone asks for access, it shows up here and you get a notification."
            : "The public request form is off, so nobody can ask for access yet. Turn it on in Settings. This only collects requests, it does not open self-signup."}
        action={<Button href={SETTINGS_HREF}>Open access request settings</Button>} />;

  return (
    <Page title="Access requests" icon={<Inbox />} iconHue="violet"
      description={<>People who asked for access through the public form. Approving creates an invitation, so nobody gets in without it. Settings are under <Link href={SETTINGS_HREF} className="text-[var(--link)] hover:underline">Settings, Access requests</Link>.</>}
      right={<Button icon={<RefreshCw />} onClick={reload}>Refresh</Button>}>
      {state.error && (
        <ErrorBanner>
          <span className="flex flex-wrap items-center gap-3">{state.error}<Button size="sm" onClick={reload}>Retry</Button></span>
        </ErrorBanner>
      )}
      <Tabs<Tab> className="mb-4" value={tab} onChange={changeTab} tabs={[
        { value: "pending", label: "Pending", count: counts?.pending },
        { value: "invited", label: "Invited", count: counts?.invited },
        { value: "declined", label: "Declined", count: counts?.declined },
        { value: "all", label: "All", count: total },
      ]} />
      <Toolbar right={selected.size > 0 ? <>
        <span aria-live="polite" className="text-[var(--muted)]">{selected.size} selected</span>
        <Button variant="primary" icon={<Check />} onClick={() => openBulk("approve")}>Approve selected</Button>
        <Button variant="danger" icon={<X />} onClick={() => openBulk("decline")}>Decline selected</Button>
        <Button variant="ghost" onClick={() => setSelected(new Set())}>Clear</Button>
      </> : undefined}>
        <Search className="w-[298px]" value={q} onChange={(v) => { setQ(v); setPage(0); }} placeholder="Search name, email or company" />
        {data && <Badge>{data.total} {term ? "found" : "shown"}</Badge>}
      </Toolbar>
      {selected.size > 100 && <p role="status" className="mb-2 text-[12px] text-[var(--muted)]">A bulk action handles 100 requests at a time. The first 100 selected are used.</p>}
      <Table<AccessRequest> columns={columns} rows={rows} rowKey={(r) => r.id} loading={loading} minWidth={1060} empty={empty}
        error={state.error && !data ? "The list could not be loaded." : undefined} />
      {data && data.total > PAGE_SIZE && <Pager page={page} pages={Math.ceil(data.total / PAGE_SIZE)} onPage={(p) => { setPage(p); setSelected(new Set()); }} total={data.total} label="requests" />}

      {deciding && <DecisionDialog action={deciding.action} request={deciding.request} onClose={() => setDeciding(null)} onApproved={approved}
        onDeclined={() => { reload(); setSelected((s) => { const n = new Set(s); n.delete(deciding.request.id); return n; }); }} />}
      {bulk && <BulkDialog action={bulk.action} ids={bulk.ids} labels={bulk.labels} onClose={() => setBulk(null)} onDone={() => { setSelected(new Set()); reload(); }} />}
      {detail && <DetailDialog id={detail} onClose={() => setDetail(null)} onApprove={(r) => { setDetail(null); setDeciding({ action: "approve", request: r }); }} onDecline={(r) => { setDetail(null); setDeciding({ action: "decline", request: r }); }} />}
      {link && <ApproveLinkDialog result={link} onClose={() => setLink(null)} />}
      {deleting && (
        <ConfirmDialog title="Delete request" confirmLabel="Delete" danger onClose={() => setDeleting(null)}
          body={<>Delete the declined request from <b>{deleting.email}</b>? It is removed from the list for good, and that person can ask again.</>}
          onConfirm={async () => { await accessRequestsApi.remove(deleting.id); toast.success("Request deleted"); reload(); }} />
      )}
    </Page>
  );
}
