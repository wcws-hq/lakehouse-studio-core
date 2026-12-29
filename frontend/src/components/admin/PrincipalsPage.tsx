// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Bot, Plus, UserPlus, Users } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, Input, Table, toast, type Column } from "@/components/shell";
import { RoleBadge } from "@/components/rbac/RoleBadge";
import { RolePicker } from "@/components/rbac/RolePicker";
import { useRoles } from "@/components/rbac/useRbac";
import { Avatar, Page, Toolbar } from "./SettingsShell";
import type { Principal } from "./types";
import { ErrorBanner, Field, Modal, NoDirectoryAccess, Pager, Search, useCanReadDirectory, useFetch, useIsAdmin } from "./ui";

export type Kind = "user" | "service_principal";

export const COPY = {
  user: { path: "users", title: "Users", noun: "user", add: "Add user", idLabel: "Email", idHint: "Must look like name@domain.", search: "Search users", idColumn: "Email", detail: "Edit user", removeEffect: "Their API tokens are revoked and group memberships removed." },
  service_principal: { path: "service-principals", title: "Service principals", noun: "service principal", add: "Add service principal", idLabel: "Name", idHint: "A unique name for the automation that will use this identity.", search: "Search service principals", idColumn: "Name", detail: "Edit service principal", removeEffect: "Their API tokens and OAuth secrets are revoked and group memberships removed." },
} as const;

export const IDENTITY_TRAIL = [{ label: "Workspace settings" }, { label: "Identity and access", href: "/settings/workspace/identity-and-access" }];

function AddDialog({ kind, onClose }: { kind: Kind; onClose: () => void }) {
  const c = COPY[kind];
  const router = useRouter();
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const roles = useRoles();
  const [roleIds, setRoleIds] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);

  const defaults = (roles.data ?? []).filter((r) => r.name === "Viewer").map((r) => r.id);

  async function add() {
    setBusy(true);
    try {
      const created = await api<Principal>(`/api/settings/${c.path}`, { method: "POST", body: JSON.stringify({ username, display_name: displayName, roles: roleIds ?? defaults, groups: [] }) });
      toast.success(`${c.noun[0].toUpperCase()}${c.noun.slice(1)} ${created.username} created`);
      onClose(); // the list page stays mounted behind the new route (cacheComponents), so a dialog left open would be back on its spinner after Back
      router.push(`/settings/workspace/identity-and-access/${c.path}/${created.id}`);
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Modal title={`${c.add} to workspace`} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!username.trim()} onClick={add}>{c.add}</Button></>}>
      <Field label={c.idLabel} hint={c.idHint}><Input value={username} onChange={(e) => setUsername(e.target.value)} autoFocus wrapperClassName="w-full" /></Field>
      <Field label="Display name"><Input value={displayName} onChange={(e) => setDisplayName(e.target.value)} wrapperClassName="w-full" /></Field>
      <Field label="Default roles" hint="Held in every workspace."><RolePicker multiple scope="account" value={roleIds ?? defaults} onChange={setRoleIds} /></Field>
    </Modal>
  );
}

export default function PrincipalsPage({ kind }: { kind: Kind }) {
  const c = COPY[kind];
  const [q, setQ] = useState("");
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(20);
  const [adding, setAdding] = useState(false);
  const isAdmin = useIsAdmin();
  const canRead = useCanReadDirectory();
  const list = useFetch<Principal[]>(canRead ? `/api/settings/${c.path}` : null);
  const all = list.data ?? [];
  const rows = all.filter((p) => `${p.username} ${p.display_name}`.toLowerCase().includes(q.toLowerCase()));
  const pages = Math.ceil(rows.length / pageSize);
  const shown = rows.slice(page * pageSize, page * pageSize + pageSize);
  const isUser = kind === "user";
  const detail = (p: Principal) => `/settings/workspace/identity-and-access/${c.path}/${p.id}`;

  const columns: Column<Principal>[] = [
    { key: "status", header: "Status", width: "100px", cell: (p) => <Badge tone={p.active ? "ok" : "neutral"} dot>{p.active ? "Active" : "Inactive"}</Badge> },
    { key: "id", header: c.idColumn, width: "34%", cell: (p) => (
      <Link className="inline-flex max-w-full items-center gap-2 text-[var(--accent-text)] hover:underline" href={detail(p)}>
        {isUser ? <Avatar name={p.display_name || p.username} /> : <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-[var(--accent-3-bg)] text-[var(--accent-3)]"><Bot size={14} aria-hidden /></span>}
        <span className="truncate">{p.username}</span>
      </Link>
    ) },
    { key: "name", header: isUser ? "Name" : "Application ID", width: "20%", cell: (p) => (isUser ? p.display_name : <span className="mono text-[12px] text-[var(--muted)]">{p.id}</span>) },
    { key: "roles", header: "Roles", className: "whitespace-normal!", cell: (p) => (p.roles.length ? <span className="flex flex-wrap gap-1">{p.roles.map((r) => <RoleBadge key={r.id} role={r} />)}</span> : <span className="text-[var(--muted)]">None</span>) },
    { key: "source", header: "Source", width: "90px", cell: () => <Badge>Local</Badge> },
  ];

  const head = { trail: IDENTITY_TRAIL, title: c.title, icon: isUser ? <Users /> : <Bot />, iconHue: isUser ? "blue" : "cyan",
    description: isUser ? "People who can sign in to this workspace." : "Identities for use with automated tools, running jobs, and applications. Generate a token on the detail page to authenticate as one." } as const;
  if (canRead === false) return <Page {...head}><NoDirectoryAccess what={c.title.toLowerCase()} /></Page>;
  return (
    <Page {...head}>
      {list.error && <ErrorBanner onRetry={list.reload}>{list.error}</ErrorBanner>}
      <Toolbar right={<Button variant="primary" icon={<Plus />} disabled={!isAdmin} title={isAdmin === false ? "Only administrators can add people" : undefined} onClick={() => setAdding(true)}>{c.add}</Button>}>
        <Search value={q} onChange={(v) => { setQ(v); setPage(0); }} placeholder={c.search} className="w-[298px]" />
        {list.data && <Badge tone="neutral">{all.length} total</Badge>}
      </Toolbar>
      <Table columns={columns} rows={shown} rowKey={(p) => p.id} loading={!list.data && !list.error}
        empty={list.error ? null : <EmptyState art={q ? "search" : "list"} title={q ? `No ${c.noun} matches your search` : `No ${c.noun} found`}
          description={q ? "Try a different name or clear the search." : `Add the first ${c.noun} to get started.`}
          action={!q && isAdmin ? <Button variant="primary" icon={<UserPlus />} onClick={() => setAdding(true)}>{c.add}</Button> : undefined} />} />
      {rows.length > 0 && <Pager page={page} pages={pages} onPage={setPage} total={rows.length} label={c.title.toLowerCase()} pageSize={pageSize} onPageSize={(n) => { setPageSize(n); setPage(0); }} />}
      {adding && <AddDialog kind={kind} onClose={() => setAdding(false)} />}
    </Page>
  );
}
