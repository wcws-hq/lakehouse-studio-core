// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ClipboardCheck, Download, Trash2 } from "lucide-react";
import { useMemo, useState } from "react";
import { Badge, Button, Chip, EmptyState, Input, Table, toast, type BadgeTone, type Column } from "@/components/shell";
import { IDENTITY_TRAIL } from "@/components/admin/PrincipalsPage";
import { Page, Toolbar } from "@/components/admin/SettingsShell";
import { Check, ConfirmDialog, ErrorBanner, Search, Select, fmtTime, useFetch } from "@/components/admin/ui";
import { KindIcon } from "./PrincipalPicker";
import { RiskBadge } from "./RiskBadge";
import { SourceBadge } from "./AssignmentsPage";
import type { Review, ReviewFlag, ReviewItem } from "./types";
import { relativeTime, scopeLabel } from "./time";
import { rbacApi, useCanManageIdentity, useRegistry } from "./useRbac";

const FLAGS: { id: ReviewFlag; label: string; tone: BadgeTone }[] = [
  { id: "admin", label: "Administrator", tone: "warn" },
  { id: "stale", label: "Stale", tone: "warn" },
  { id: "never_used", label: "Never used", tone: "warn" },
  { id: "expires_soon", label: "Expires soon", tone: "info" },
  { id: "expired", label: "Expired", tone: "err" },
  { id: "inactive", label: "Inactive", tone: "neutral" },
];
const rowId = (r: ReviewItem) => `${r.assignment_id ?? ""}|${r.principal_id}|${r.role}|${r.scope_id}|${r.via.join(",")}`;

export default function ReviewsPage() {
  const registry = useRegistry();
  const canManage = useCanManageIdentity();
  const [workspace, setWorkspace] = useState<string | null>(null);
  const [stale, setStale] = useState("90");
  const [flags, setFlags] = useState<ReviewFlag[]>([]);
  const [q, setQ] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  const [revoking, setRevoking] = useState(false);
  const [exporting, setExporting] = useState(false);

  const ws = workspace ?? registry.data?.active_workspace ?? "";
  const days = Number(stale);
  const validDays = Number.isInteger(days) && days >= 1 && days <= 3650;
  const report = useFetch<Review>(ws && validDays ? `/api/rbac/reviews?workspace=${encodeURIComponent(ws)}&stale_days=${days}` : null);

  const rows = useMemo(() => (report.data?.items ?? []).filter((r) => (flags.length === 0 || flags.some((f) => r.flags.includes(f)))
    && `${r.username} ${r.display_name} ${r.role}`.toLowerCase().includes(q.toLowerCase())), [report.data, flags, q]);
  const selectable = rows.filter((r) => r.assignment_id);
  const chosen = selectable.filter((r) => picked.includes(rowId(r)));
  const allChosen = selectable.length > 0 && chosen.length === selectable.length;

  const columns: Column<ReviewItem>[] = [
    { key: "pick", header: <Check checked={allChosen} disabled={selectable.length === 0 || !canManage} onChange={(v) => setPicked(v ? selectable.map(rowId) : [])}><span className="sr-only">Select all</span></Check>, width: "44px",
      cell: (r) => (r.assignment_id ? <Check checked={picked.includes(rowId(r))} disabled={!canManage} onChange={(v) => setPicked(v ? [...picked, rowId(r)] : picked.filter((p) => p !== rowId(r)))}><span className="sr-only">Select {r.username} {r.role}</span></Check> : null) },
    { key: "who", header: "Principal", width: "20%", cell: (r) => <span className="inline-flex max-w-full items-center gap-2"><KindIcon kind={r.kind} /><span className="truncate" title={r.username}>{r.display_name || r.username}</span></span> },
    { key: "role", header: "Role or level", width: "17%", cell: (r) => <span className="inline-flex items-center gap-1.5"><span className="truncate">{r.role}</span>{r.scope_type !== "object" && <RiskBadge risk={r.risk} short />}{r.effect === "deny" && <Badge tone="err">Deny</Badge>}</span> },
    { key: "scope", header: "Scope", width: "13%", cell: (r) => scopeLabel(r.scope_type, r.scope_id, registry.data?.workspaces) },
    { key: "via", header: "Via", width: "11%", cell: (r) => (r.via.length ? <span title={r.via.join(" > ")}>{r.via.join(" > ")}</span> : <span className="text-[var(--muted)]">Direct</span>) },
    { key: "src", header: "Source", width: "84px", cell: (r) => <SourceBadge source={r.source} /> },
    { key: "last", header: "Last used", width: "110px", cell: (r) => (r.last_used ? <time dateTime={r.last_used} title={fmtTime(r.last_used)}>{relativeTime(r.last_used)}</time> : <span className="text-[var(--muted)]">Never</span>) },
    { key: "exp", header: "Expires", width: "100px", cell: (r) => (r.expires_at ? relativeTime(r.expires_at) : <span className="text-[var(--muted)]">Never</span>) },
    { key: "flags", header: "Flags", className: "whitespace-normal!", cell: (r) => <span className="flex flex-wrap gap-1">{r.flags.map((f) => { const d = FLAGS.find((x) => x.id === f); return <Badge key={f} tone={d?.tone}>{d?.label ?? f}</Badge>; })}</span> },
  ];

  async function revoke() {
    const ids = chosen.map((r) => r.assignment_id!);
    const results = await Promise.allSettled([...new Set(ids)].map((id) => rbacApi.removeAssignment(id)));
    const failed = results.filter((r) => r.status === "rejected").length;
    if (failed) toast.warning(`Revoked ${results.length - failed} of ${results.length}. ${failed} could not be removed.`);
    else toast.success(`Revoked ${results.length} ${results.length === 1 ? "assignment" : "assignments"}`);
    setPicked([]);
    report.reload();
  }

  return (
    <Page trail={IDENTITY_TRAIL} title="Access reviews" icon={<ClipboardCheck />} iconHue="rose"
      description="Review who has access to a workspace, how they got it and when they last used it. Role assignments can be revoked here. Rows with the source object are entries on an object's access list (a job, secret or document project, for example): change those in the object's Access dialog."
      right={<Button icon={<Download />} loading={exporting} onClick={() => { setExporting(true); rbacApi.downloadReviewsCsv(ws).catch((e: Error) => toast.error(e)).finally(() => setExporting(false)); }}>Export CSV</Button>}>
      {report.error && <ErrorBanner onRetry={report.reload}>{report.error}</ErrorBanner>}
      <Toolbar right={<Button variant="danger" icon={<Trash2 />} disabled={chosen.length === 0 || !canManage} onClick={() => setRevoking(true)}>Revoke selected{chosen.length ? ` (${chosen.length})` : ""}</Button>}>
        <Select label="Workspace" className="w-[200px]" value={ws} onChange={setWorkspace} options={(registry.data?.workspaces ?? []).map((w) => ({ value: w.slug, label: w.name }))} />
        <label className="inline-flex items-center gap-2">Stale after<Input aria-label="Stale days" type="number" min={1} max={3650} value={stale} invalid={!validDays} wrapperClassName="w-20" onChange={(e) => setStale(e.target.value)} />days</label>
        <Search value={q} onChange={setQ} placeholder="Search people and roles" className="w-[230px]" />
      </Toolbar>
      <div role="group" aria-label="Flags" className="mb-4 flex flex-wrap items-center gap-2">
        {FLAGS.map((f) => <Chip key={f.id} selected={flags.includes(f.id)} onClick={() => setFlags(flags.includes(f.id) ? flags.filter((x) => x !== f.id) : [...flags, f.id])}>{f.label}</Chip>)}
        {report.data && <span className="ml-2 text-[var(--muted)]">{rows.length} of {report.data.count} rows, {report.data.flagged} flagged</span>}
      </div>
      <Table columns={columns} rows={rows} rowKey={rowId} density="dense" minWidth={1100} loading={!report.data && !report.error && !!ws && validDays}
        empty={report.error ? null : <EmptyState art="search" title="Nothing to review" description="No assignment matches these filters." />} />
      {revoking && (
        <ConfirmDialog title="Revoke access" confirmLabel={`Revoke ${chosen.length}`} danger onClose={() => setRevoking(false)} onConfirm={revoke}
          body={<>Remove {chosen.length} {chosen.length === 1 ? "assignment" : "assignments"}? People lose the permissions they grant unless another assignment does. Access given through a group is removed for everyone in that group.</>} />
      )}
    </Page>
  );
}
