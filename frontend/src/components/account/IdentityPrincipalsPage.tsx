// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Bot, MailPlus, Plus, UserPlus, Users } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/app/lib";
import { Avatar, Page, Toolbar } from "@/components/admin/SettingsShell";
import type { Role } from "@/components/admin/types";
import { ErrorBanner, Pager, PickList, Search, useFetch } from "@/components/admin/ui";
import { Badge, Button, Dialog, EmptyState, Field, Input, Table, Tabs, toast, type Column } from "@/components/shell";
import InvitationsPanel from "./InvitationsPanel";
import InviteDialog from "./InviteDialog";
import { accountHref, KIND_COPY, useDebounced, useIdentityOptions, type AccountPrincipal, type PrincipalKind } from "./IdentityTypes";

function AddDialog({ kind, roles, onClose }: { kind: PrincipalKind; roles: Role[]; onClose: () => void }) {
  const c = KIND_COPY[kind];
  const router = useRouter();
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [roleIds, setRoleIds] = useState(roles.filter((r) => r.name === "Viewer").map((r) => r.id));
  const [busy, setBusy] = useState(false);

  async function add() {
    if (busy || !username.trim()) return;
    setBusy(true);
    try {
      const created = await api<AccountPrincipal>(`/api/account/${c.path}`, {
        method: "POST",
        body: JSON.stringify({ username, display_name: displayName, roles: roleIds, groups: [], password: kind === "user" && password ? password : null }),
      });
      toast.success(`${c.noun[0].toUpperCase()}${c.noun.slice(1)} ${created.username} created`);
      onClose(); // the list page stays mounted behind the new route (cacheComponents), so a dialog left open would be back on its spinner after Back
      router.push(accountHref(kind, created.id));
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Dialog title={c.add} onClose={onClose} width={520} dismissOnBackdrop={!busy}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={!username.trim()} onClick={() => void add()}>{c.add}</Button></>}>
      <form className="flex flex-col gap-4 text-[13px]" onSubmit={(e) => { e.preventDefault(); void add(); }}>
        <Field label={c.idLabel} required hint={c.idHint}><Input value={username} onChange={(e) => setUsername(e.target.value)} wrapperClassName="w-full" disabled={busy} /></Field>
        <Field label="Display name"><Input value={displayName} onChange={(e) => setDisplayName(e.target.value)} wrapperClassName="w-full" disabled={busy} /></Field>
        {kind === "user" && (
          <Field label="Initial password" hint="Optional. With a password the person can sign in right away; without one they need single sign-on or a password set later. It must meet the password rules in account settings.">
            <Input type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} wrapperClassName="w-full" disabled={busy} />
          </Field>
        )}
        <div className="flex flex-col gap-1">
          <span className="font-medium">Default roles</span>
          <PickList placeholder="Filter roles" items={roles.map((r) => ({ id: r.id, label: r.name, sub: r.description }))} selected={roleIds} onChange={setRoleIds} />
          <span className="text-[12px] text-[var(--muted)]">Apply in every workspace that does not give this person a role of its own. Choose workspace roles on the next page.</span>
        </div>
        <button type="submit" hidden />
      </form>
    </Dialog>
  );
}

/** Users or service principals of the whole account, with the workspaces each can reach. */
export default function IdentityPrincipalsPage({ kind }: { kind: PrincipalKind }) {
  const c = KIND_COPY[kind];
  const isUser = kind === "user";
  const [q, setQ] = useState("");
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(20);
  const [adding, setAdding] = useState(false);
  const [inviting, setInviting] = useState(false);
  const [tab, setTab] = useState<"people" | "invitations">("people");
  const [inviteBatch, setInviteBatch] = useState(0);
  const term = useDebounced(q.trim());
  const list = useFetch<AccountPrincipal[]>(`/api/account/${c.path}${term ? `?q=${encodeURIComponent(term)}` : ""}`);
  const options = useIdentityOptions();
  const rows = list.data ?? [];
  const shown = rows.slice(page * pageSize, page * pageSize + pageSize);

  const none = <span className="text-[var(--muted)]">None</span>;
  const columns: Column<AccountPrincipal>[] = [
    { key: "status", header: "Status", width: "100px", cell: (p) => <Badge tone={p.active ? "ok" : "neutral"} dot>{p.active ? "Active" : "Inactive"}</Badge> },
    { key: "name", header: isUser ? "Name" : "Service principal", cell: (p) => (
      <span className="flex min-w-0 items-center gap-2">
        <Link className="inline-flex min-w-0 items-center gap-2 font-medium text-[var(--accent-text)] hover:underline" href={accountHref(kind, p.id)}>
          {isUser ? <Avatar name={p.display_name || p.username} />
            : <span aria-hidden className="flex size-7 shrink-0 items-center justify-center rounded-full bg-[var(--accent-3-bg)] text-[var(--accent-3)]"><Bot size={14} /></span>}
          <span className="truncate">{isUser ? p.display_name || p.username : p.username}</span>
        </Link>
        {p.is_owner && <Badge tone="warn">Owner</Badge>}
        {p.account_admin && !p.is_owner && <Badge tone="info">Account admin</Badge>}
      </span>
    ) },
    { key: "id", header: isUser ? "Email" : "Application ID", cell: (p) => (isUser ? <span title={p.username}>{p.username}</span> : <span className="mono text-[12px] text-[var(--muted)]">{p.id}</span>) },
    { key: "roles", header: "Default roles", width: "148px", cell: (p) => (p.roles.length ? <span className="flex gap-1">{p.roles.map((r) => <Badge key={r.id} tone="info">{r.name}</Badge>)}</span> : none) },
    { key: "groups", header: "Groups", width: "148px", cell: (p) => (p.groups.length ? <span className="flex gap-1">{p.groups.map((g) => <Badge key={g.id} tone="violet">{g.name}</Badge>)}</span> : none) },
    { key: "workspaces", header: "Workspaces", cell: (p) => (p.workspaces.length === 0 ? none
      : <span className="flex gap-1" title={p.workspaces.map((w) => `${w.name}: ${w.roles.join(", ")}`).join("\n")}>{p.workspaces.map((w) => <Badge key={w.slug}>{w.name}: {w.roles.join(", ")}</Badge>)}</span>) },
  ];

  return (
    <Page title={c.title} icon={isUser ? <Users /> : <Bot />} iconHue={isUser ? "blue" : "amber"}
      description={isUser ? "People who can sign in to this account, and the workspaces they belong to."
        : "Identities for automated tools, jobs and applications. Issue a token on the detail page to authenticate as one."}>
      {isUser && <Tabs<"people" | "invitations"> className="mb-4" value={tab} onChange={setTab} tabs={[{ value: "people", label: "Users" }, { value: "invitations", label: "Invitations" }]} />}
      {isUser && tab === "invitations" && (
        <>
          <div className="mb-3 flex justify-end"><Button variant="primary" icon={<MailPlus />} onClick={() => setInviting(true)}>Invite users</Button></div>
          <InvitationsPanel key={inviteBatch} />
        </>
      )}
      {(list.error || options.error) && <ErrorBanner onRetry={() => { if (list.error) list.reload(); if (options.error) options.reload(); }}>{list.error ?? options.error}</ErrorBanner>}
      {(!isUser || tab === "people") && <>
      <Toolbar right={<>
        {isUser && <Button icon={<MailPlus />} onClick={() => setInviting(true)}>Invite users</Button>}
        <Button variant="primary" icon={<Plus />} disabled={!options.data} onClick={() => setAdding(true)}>{c.add}</Button></>}>
        <Search className="w-[298px]" value={q} onChange={(v) => { setQ(v); setPage(0); }} placeholder={c.search} />
        {list.data && <Badge>{rows.length} {term ? "found" : "total"}</Badge>}
      </Toolbar>
      <Table<AccountPrincipal> className="@container @max-[820px]:[&_:is(th,td,col):nth-child(n+5)]:hidden @max-[620px]:[&_:is(th,td,col):nth-child(4)]:hidden" columns={columns} rows={shown} rowKey={(p) => p.id} loading={!list.data && !list.error}
        empty={list.error ? null : <EmptyState art={term ? "search" : "list"} title={term ? `No ${c.noun} matches your search` : `No ${c.noun} found`}
          description={term ? "Try a different name or clear the search." : `Add the first ${c.noun} to get started.`}
          action={!term && options.data ? <Button variant="primary" icon={<UserPlus />} onClick={() => setAdding(true)}>{c.add}</Button> : undefined} />} />
      {rows.length > 0 && <Pager page={page} pages={Math.ceil(rows.length / pageSize)} onPage={setPage} total={rows.length} label={c.title.toLowerCase()} pageSize={pageSize} onPageSize={(n) => { setPageSize(n); setPage(0); }} />}
      </>}
      {inviting && <InviteDialog onClose={() => setInviting(false)} onDone={() => setInviteBatch((n) => n + 1)} />}
      {adding && options.data && <AddDialog kind={kind} roles={options.data.roles} onClose={() => setAdding(false)} />}
    </Page>
  );
}
