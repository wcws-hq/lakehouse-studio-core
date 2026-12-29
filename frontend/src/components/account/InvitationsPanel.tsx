// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Mail, RotateCw } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { api } from "@/app/lib";
import { ConfirmDialog, ErrorBanner, useFetch } from "@/components/admin/ui";
import { relativeTime } from "@/components/notify/format";
import { Badge, Button, Chip, Dialog, EmptyState, Table, toast, type Column } from "@/components/shell";
import CopyLink from "./CopyLink";
import { NO_MAIL_COPY } from "./InviteDialog";
import { INVITE_STATUS, fmtDate, fmtDay, whenMs, type Invite, type InviteList, type InviteStatus, type ResendResponse } from "./InviteTypes";

const FILTERS: { value: InviteStatus | "all"; label: string }[] = [
  { value: "all", label: "All" }, { value: "pending", label: "Pending" }, { value: "accepted", label: "Accepted" }, { value: "expired", label: "Expired" }, { value: "revoked", label: "Revoked" },
];

export const SETTINGS_EMAIL_HREF = "/account/settings#email";

/** Invitations of the account with status filter, resend and revoke. The parent remounts it (key) when a new batch was sent. */
export default function InvitationsPanel() {
  const [filter, setFilter] = useState<InviteStatus | "all">("all");
  const list = useFetch<InviteList>(filter === "all" ? "/api/auth/invites" : `/api/auth/invites?status=${filter}`);
  const [revoking, setRevoking] = useState<Invite | null>(null);
  const [resending, setResending] = useState<string | null>(null);
  const [link, setLink] = useState<{ invite: Invite; res: ResendResponse } | null>(null);
  const rows = list.data?.items ?? [];

  async function resend(invite: Invite) {
    setResending(invite.id);
    try {
      const res = await api<ResendResponse>(`/api/auth/invites/${encodeURIComponent(invite.id)}/resend`, { method: "POST" });
      if (res.email_sent) toast.success(`Invitation sent again to ${invite.email}`); else setLink({ invite, res });
      list.reload();
    } catch { /* api() already showed the failure */ } finally { setResending(null); }
  }

  const columns: Column<Invite>[] = [
    { key: "email", header: "Email", cell: (i) => <span className="truncate font-medium" title={i.email}>{i.email}</span> },
    { key: "status", header: "Status", width: "104px", cell: (i) => <Badge tone={INVITE_STATUS[i.status].tone} dot>{INVITE_STATUS[i.status].label}</Badge> },
    { key: "access", header: "Access", cell: (i) => {
      const all = [...i.roles.map((r) => ({ k: `r${r.id}`, n: r.name, t: "info" as const })), ...i.groups.map((g) => ({ k: `g${g.id}`, n: g.name, t: "violet" as const }))];
      return all.length === 0 && i.workspaces.length === 0 ? <span className="text-[var(--muted)]">None</span>
        : <span className="flex flex-wrap gap-1" title={i.workspaces.length ? `Workspaces: ${i.workspaces.join(", ")}` : undefined}>{all.map((x) => <Badge key={x.k} tone={x.t}>{x.n}</Badge>)}{i.workspaces.length > 0 && <Badge>{i.workspaces.length} {i.workspaces.length === 1 ? "workspace" : "workspaces"}</Badge>}</span>;
    } },
    { key: "by", header: "Invited by", width: "140px", cell: (i) => <span className="truncate" title={i.created_by}>{i.created_by}</span> },
    { key: "sent", header: "Sent", width: "110px", cell: (i) => { const ms = whenMs(i.last_sent_at ?? i.created_at); return <span title={fmtDate(i.last_sent_at ?? i.created_at)}>{ms ? relativeTime(ms) : "-"}</span>; } },
    { key: "exp", header: "Expires", width: "120px", cell: (i) => { const ms = whenMs(i.expires_at); return <span title={fmtDate(i.expires_at)}>{ms ? fmtDay(ms) : "-"}</span>; } },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "170px", align: "right", cell: (i) => (i.status === "accepted" ? null : (
      <span className="flex justify-end gap-1.5">
        {i.status !== "revoked" && <Button size="sm" icon={<RotateCw />} loading={resending === i.id} onClick={() => void resend(i)} aria-label={`Resend invitation to ${i.email}`}>Resend</Button>}
        {i.status === "pending" && <Button size="sm" variant="danger" onClick={() => setRevoking(i)} aria-label={`Revoke invitation to ${i.email}`}>Revoke</Button>}
      </span>
    )) },
  ];

  return (
    <div className="flex flex-col gap-3">
      {list.error && <ErrorBanner onRetry={list.reload}>{list.error}</ErrorBanner>}
      {list.data && !list.data.mail_configured && (
        <div role="status" className="flex items-start gap-2.5 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2.5 text-[13px]">
          <Mail size={16} className="mt-0.5 shrink-0 text-[var(--warn)]" aria-hidden />
          <div>No email server is set up, so invitations are not emailed. You get a link to share yourself. <Link href={SETTINGS_EMAIL_HREF} className="text-[var(--link)] hover:underline">Set up email in account settings</Link>.</div>
        </div>
      )}
      <div className="flex flex-wrap gap-2" role="group" aria-label="Filter by status">
        {FILTERS.map((f) => <Chip key={f.value} selected={filter === f.value} onClick={() => setFilter(f.value)}>{f.label}</Chip>)}
      </div>
      <Table<Invite> columns={columns} rows={rows} rowKey={(i) => i.id} loading={!list.data && !list.error} minWidth={860}
        empty={list.error ? null : <EmptyState art="list" title={filter === "all" ? "No invitations yet" : `No ${filter} invitations`} description={filter === "all" ? "Invite people from the Invite users button." : "Choose another status to see more."} />} />
      {revoking && (
        <ConfirmDialog title="Revoke invitation" confirmLabel="Revoke" danger onClose={() => setRevoking(null)}
          body={<>Revoke the invitation to <b>{revoking.email}</b>? Its link stops working.</>}
          onConfirm={async () => { await api(`/api/auth/invites/${encodeURIComponent(revoking.id)}`, { method: "DELETE" }); toast.success("Invitation revoked"); list.reload(); }} />
      )}
      {link && (() => {
        const fresh = rows.find((i) => i.id === link.invite.id) ?? link.invite;
        return (
        <Dialog title="Invitation link" width={560} onClose={() => setLink(null)} footer={<Button variant="primary" onClick={() => setLink(null)}>Done</Button>}>
          <div className="flex flex-col gap-3 text-[13px]">
            <p className="text-[var(--muted)]">{NO_MAIL_COPY(whenMs(fresh.expires_at) === null ? "the date shown in the list" : fmtDay(whenMs(fresh.expires_at) as number))}</p>
            {link.res.email_error && <p className="text-[12px] text-[var(--muted)]">Email problem: {link.res.email_error}</p>}
            <CopyLink link={link.res.link} label="Invite link" name={link.invite.email} />
          </div>
        </Dialog>
        );
      })()}
    </div>
  );
}
