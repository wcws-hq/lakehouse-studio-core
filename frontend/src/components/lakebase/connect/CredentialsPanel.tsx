// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { KeyRound, Network, Plus, RotateCw, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, IconButton, Select, Table, toast, type BadgeTone, type Column } from "@/components/shell";
import FetchNotice from "../FetchNotice";
import ConfirmDialog from "@/components/compute/ConfirmDialog";
import { Panel, Person } from "@/components/compute/ui";
import { Pager, Search } from "@/components/admin/ui";
import { useInstance } from "../context";
import type { ConnectState, Credential, CredentialPage, CredentialState, Issued } from "./types";
import { AllowListDialog, CreateCredentialDialog, RevealDialog } from "./CredentialDialogs";
import { formatLifetime, formatWhen } from "./format";

const STATE_TONE: Record<CredentialState, { tone: BadgeTone; label: string }> = {
  active: { tone: "ok", label: "Active" }, expired: { tone: "warn", label: "Expired" }, revoked: { tone: "neutral", label: "Revoked" }, pending: { tone: "info", label: "Not finished" },
};
const STATE_FILTERS = [{ value: "", label: "All credentials" }, { value: "active", label: "Active" }, { value: "expired", label: "Expired" }, { value: "revoked", label: "Revoked" }];
const SHOWN_ADDRESSES = 2;

export type CredentialQuery = { page: number; state: string; q: string };

type Props = {
  state: ConnectState;
  data: CredentialPage | null;
  error: string | null;
  query: CredentialQuery;
  onQuery: (q: CredentialQuery) => void;
  reload: () => void;
};

export default function CredentialsPanel({ state, data, error, query, onQuery, reload }: Props) {
  const lb = useInstance();
  const [creating, setCreating] = useState(false);
  const [reveal, setReveal] = useState<{ issued: Issued; title: string } | null>(null);
  const [rotating, setRotating] = useState<Credential | null>(null);
  const [revoking, setRevoking] = useState<Credential | null>(null);
  const [editing, setEditing] = useState<Credential | null>(null);
  const policy = state.policy;
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
  const filtered = query.q !== "" || query.state !== "";
  const mine = data?.counts.active ?? 0;

  const columns: Column<Credential>[] = [
    { key: "name", header: "Credential", width: "14%", cell: (c) => <div className="min-w-0"><div className="truncate font-medium">{c.name}</div><div className="mono truncate text-[12px] text-[var(--muted)]">{c.role}</div></div> },
    ...(state.manager ? [{ key: "owner", header: "Owner", width: "10%", cell: (c: Credential) => <Person name={c.owner} /> }] : []),
    { key: "access", header: "Access", width: "16%", cell: (c) => (
      <div className="min-w-0"><Badge tone={c.profile === "read_write" ? "warn" : "neutral"}>{c.profile === "read_write" ? "Read and write" : "Read only"}</Badge>
        <div className="mono mt-0.5 truncate text-[12px] text-[var(--muted)]" title={`${c.database}: ${c.schemas.join(", ")}`}>{c.database}: {c.schemas.join(", ")}</div></div>) },
    { key: "expires", header: "Expires", width: "184px", cell: (c) => (
      <div><div>{c.expires_at ? formatWhen(c.expires_at) : "Never"}</div><div className="text-[12px] text-[var(--muted)]">{c.kind === "token" ? `Token, ${formatLifetime(c.lifetime_minutes ?? 0)}` : "Password"}</div></div>) },
    { key: "from", header: "Allowed from", width: "12%", cell: (c) => c.allowed_addresses.length === 0
      ? <span className="text-[var(--muted)]">Any address</span>
      : <span className="mono text-[12px]" title={c.allowed_addresses.join(", ")}>{c.allowed_addresses.slice(0, SHOWN_ADDRESSES).join(", ")}{c.allowed_addresses.length > SHOWN_ADDRESSES ? ` +${c.allowed_addresses.length - SHOWN_ADDRESSES}` : ""}</span> },
    { key: "state", header: "Status", width: "128px", cell: (c) => <Badge tone={STATE_TONE[c.state].tone} dot>{STATE_TONE[c.state].label}</Badge> },
    { key: "used", header: "Last used", width: "184px", cell: (c) => <span className="text-[var(--muted)]">{c.last_used_at ? formatWhen(c.last_used_at) : "Never"}</span> },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "96px", align: "right", cell: (c) => c.state === "revoked" ? null : (
      <div className="flex justify-end gap-0.5">
        <IconButton label={`Rotate password of ${c.name}`} icon={<RotateCw />} size="sm" onClick={() => setRotating(c)} />
        <IconButton label={`Edit allowed addresses of ${c.name}`} icon={<Network />} size="sm" onClick={() => setEditing(c)} />
        <IconButton label={`Revoke ${c.name}`} icon={<Trash2 />} size="sm" onClick={() => setRevoking(c)} />
      </div>) },
  ];

  const issuedNow = (issued: Issued, title: string) => { reload(); if (issued.secret) setReveal({ issued, title }); };

  return (
    <Panel title="Database credentials"
      description={state.manager ? "Every credential of this instance. Each is a PostgreSQL login limited to one database and the schemas you choose." : "Your credentials. Each is a PostgreSQL login limited to one database and the schemas you choose."}
      actions={<Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)} disabled={mine >= policy.max_active_per_user && !state.manager}>New credential</Button>}>
      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <Search value={query.q} onChange={(q) => onQuery({ ...query, q, page: 0 })} placeholder="Search credentials" />
          <Select aria-label="Status" value={query.state} onChange={(s) => onQuery({ ...query, state: s, page: 0 })} options={STATE_FILTERS} className="w-[170px]" />
          <span className="ml-auto text-[12px] text-[var(--muted)]">You may hold {policy.max_active_per_user} active credentials. Passwords are at least {policy.min_password_length} characters; generated ones are random.</span>
        </div>
        <FetchNotice error={error} stale={data != null} what="the credentials" onRetry={reload} />
        {data && data.total === 0 && !filtered
          ? <EmptyState icon={<KeyRound size={40} className="text-[var(--muted)]" />} title="No credentials yet" compact
              description="Create a credential to connect an application or a person to this instance without sharing the administrator password."
              action={<Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>New credential</Button>} />
          : <Table columns={columns} rows={data?.credentials ?? []} rowKey={(c) => c.name} loading={!data && !error} minWidth={1200}
              empty={<span className="text-[var(--muted)]">No credential matches this search.</span>} />}
        {data && data.total > 0 && <Pager page={query.page} pages={pages} onPage={(page) => onQuery({ ...query, page })} total={data.total} label="in total" />}
      </div>

      {creating && <CreateCredentialDialog state={state} onClose={() => setCreating(false)} onIssued={(i) => issuedNow(i, "Credential created")} />}
      {reveal && <RevealDialog issued={reveal.issued} state={state} title={reveal.title} onClose={() => setReveal(null)} />}
      {editing && <AllowListDialog credential={editing} state={state} onClose={() => setEditing(null)} onSaved={reload} />}
      {rotating && (
        <ConfirmDialog title={`Rotate the password of ${rotating.name}`} confirmLabel="Rotate password" danger onClose={() => setRotating(null)}
          onConfirm={async () => {
            const issued = await api<Issued>(`/api/lakebase/${lb.ref}/connect/credentials/${encodeURIComponent(rotating.name)}/rotate`, { method: "POST" });
            issuedNow(issued, "New password");
          }}>
          A new password replaces the old one. The old password stops working at once and every open session of this credential is ended.
          {rotating.expires_at ? " The expiry starts again from now." : ""}
        </ConfirmDialog>
      )}
      {revoking && (
        <ConfirmDialog title={`Revoke ${revoking.name}`} confirmLabel="Revoke credential" danger onClose={() => setRevoking(null)}
          onConfirm={async () => {
            const out = await api<{ revoked: boolean }>(`/api/lakebase/${lb.ref}/connect/credentials/${encodeURIComponent(revoking.name)}`, { method: "DELETE" });
            if (out.revoked) toast.success(`${revoking.name} was revoked.`); else toast.info(`${revoking.name} was already revoked. Nothing was changed.`);
            reload();
          }}>
          The database login <span className="mono">{revoking.role}</span> is removed and its open sessions are ended. This cannot be undone; the name can be used again for a new credential.
        </ConfirmDialog>
      )}
    </Panel>
  );
}
