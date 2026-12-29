// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Plus, UserPlus, UsersRound } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/app/lib";
import { Page, Toolbar } from "@/components/admin/SettingsShell";
import type { Group } from "@/components/admin/types";
import { ErrorBanner, Pager, Search, useFetch } from "@/components/admin/ui";
import { Badge, Button, Dialog, EmptyState, Field, IconTile, Input, Table, toast, type Column } from "@/components/shell";
import { useDebounced } from "./IdentityTypes";

function AddGroupDialog({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);

  async function add() {
    if (busy || !name.trim()) return;
    setBusy(true);
    try {
      const g = await api<Group>("/api/account/groups", { method: "POST", body: JSON.stringify({ name, description, members: [], roles: [] }) });
      toast.success(`Group ${g.name} created`);
      onClose(); // the list page stays mounted behind the new route (cacheComponents), so a dialog left open would be back on its spinner after Back
      router.push(`/account/groups/${g.id}`);
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Dialog title="Add group" onClose={onClose} width={480} dismissOnBackdrop={!busy}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={!name.trim()} onClick={() => void add()}>Add group</Button></>}>
      <form className="flex flex-col gap-4 text-[13px]" onSubmit={(e) => { e.preventDefault(); void add(); }}>
        <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" disabled={busy} /></Field>
        <Field label="Description"><Input value={description} onChange={(e) => setDescription(e.target.value)} wrapperClassName="w-full" disabled={busy} /></Field>
        <button type="submit" hidden />
      </form>
    </Dialog>
  );
}

/** Groups of the whole account: members and the roles the group grants. */
export default function IdentityGroupsPage() {
  const [q, setQ] = useState("");
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(20);
  const [adding, setAdding] = useState(false);
  const term = useDebounced(q.trim());
  const groups = useFetch<Group[]>(`/api/account/groups${term ? `?q=${encodeURIComponent(term)}` : ""}`);
  const rows = groups.data ?? [];
  const shown = rows.slice(page * pageSize, page * pageSize + pageSize);

  const columns: Column<Group>[] = [
    { key: "name", header: "Name", width: "26%", cell: (g) => (
      <Link className="inline-flex min-w-0 items-center gap-2 font-medium text-[var(--accent-text)] hover:underline" href={`/account/groups/${g.id}`}>
        <IconTile icon={<UsersRound />} hue="violet" size="sm" /><span className="truncate">{g.name}</span>
      </Link>
    ) },
    { key: "description", header: "Description", width: "32%", cell: (g) => (g.description ? <span title={g.description}>{g.description}</span> : <span className="text-[var(--muted)]">No description</span>) },
    { key: "members", header: "Members", width: "96px", align: "right", cell: (g) => <span className="tabular-nums">{g.members.length}</span> },
    { key: "roles", header: "Roles", cell: (g) => (g.roles.length ? <span className="flex gap-1">{g.roles.map((r) => <Badge key={r.id} tone="info">{r.name}</Badge>)}</span> : <span className="text-[var(--muted)]">None</span>) },
  ];

  return (
    <Page title="Groups" icon={<UsersRound />} iconHue="violet" description="Collections of users, service principals and other groups that share roles. Groups can be nested, and groups and memberships that come from single sign-on are managed: they sync at each sign-in and are read-only.">
      {groups.error && <ErrorBanner onRetry={groups.reload}>{groups.error}</ErrorBanner>}
      <Toolbar right={<Button variant="primary" icon={<Plus />} onClick={() => setAdding(true)}>Add group</Button>}>
        <Search className="w-[298px]" value={q} onChange={(v) => { setQ(v); setPage(0); }} placeholder="Search groups" />
        {groups.data && <Badge>{rows.length} {term ? "found" : "total"}</Badge>}
      </Toolbar>
      <Table<Group> className="@container" columns={columns} rows={shown} rowKey={(g) => g.id} loading={!groups.data && !groups.error}
        empty={groups.error ? null : <EmptyState art={term ? "search" : "list"} title={term ? "No group matches your search" : "No group found"}
          description={term ? "Try a different name or clear the search." : "Create a group to give several people the same roles."}
          action={!term ? <Button variant="primary" icon={<UserPlus />} onClick={() => setAdding(true)}>Add group</Button> : undefined} />} />
      {rows.length > 0 && <Pager page={page} pages={Math.ceil(rows.length / pageSize)} onPage={setPage} total={rows.length} label="groups" pageSize={pageSize} onPageSize={(n) => { setPageSize(n); setPage(0); }} />}
      {adding && <AddGroupDialog onClose={() => setAdding(false)} />}
    </Page>
  );
}
