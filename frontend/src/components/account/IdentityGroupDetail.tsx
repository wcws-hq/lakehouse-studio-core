// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Bot, Info, ShieldEllipsis, Trash2, UserMinus, UserPlus, Users, UsersRound } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/app/lib";
import { DefaultRolesEditor } from "./DefaultRolesEditor";
import { Avatar, EditableValue, Page, Section, SectionSkeleton, SettingRow, Toolbar } from "@/components/admin/SettingsShell";
import type { Group } from "@/components/admin/types";
import { ConfirmDialog, ErrorBanner, Modal, Pager, PickList, Search, useFetch } from "@/components/admin/ui";
import { Badge, Button, EmptyState, Table, toast, type Column } from "@/components/shell";
import { accountHref, type AccountPrincipal } from "./IdentityTypes";

type Member = Group["members"][number];

const TRAIL = [{ label: "Groups", href: "/account/groups" }];

function AddMembersDialog({ group, people, onClose, onSaved }: { group: Group; people: AccountPrincipal[]; onClose: () => void; onSaved: () => void }) {
  const [picked, setPicked] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const candidates = people.filter((p) => !group.members.some((m) => m.id === p.id));

  async function add() {
    setBusy(true);
    try {
      await api(`/api/account/groups/${group.id}`, { method: "PATCH", body: JSON.stringify({ members: [...group.members.map((m) => m.id), ...picked] }) });
      toast.success(picked.length === 1 ? "Member added" : `${picked.length} members added`);
      onSaved();
      onClose();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Modal title="Add members" onClose={onClose}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={picked.length === 0} onClick={() => void add()}>Add members</Button></>}>
      <div>Users and service principals added here inherit the roles of this group.</div>
      <PickList placeholder="Filter users and service principals" selected={picked} onChange={setPicked}
        items={candidates.map((p) => ({ id: p.id, label: p.username, sub: p.kind === "user" ? undefined : "service principal" }))} />
    </Modal>
  );
}

/** One group: its name and description, members, and the roles it grants. */
export default function IdentityGroupDetail() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [q, setQ] = useState("");
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(20);
  const [adding, setAdding] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [removing, setRemoving] = useState<Member | null>(null);
  const group = useFetch<Group>(`/api/account/groups/${id}`);
  const users = useFetch<AccountPrincipal[]>("/api/account/users");
  const sps = useFetch<AccountPrincipal[]>("/api/account/service-principals");
  const g = group.data;

  async function patch(body: Record<string, unknown>, message: string) {
    await api(`/api/account/groups/${id}`, { method: "PATCH", body: JSON.stringify(body) });
    toast.success(message);
    group.reload();
  }

  const members = (g?.members ?? []).filter((m) => `${m.username} ${m.display_name}`.toLowerCase().includes(q.toLowerCase()));
  const shown = members.slice(page * pageSize, page * pageSize + pageSize);
  const err = group.error ?? users.error ?? sps.error;

  const columns: Column<Member>[] = [
    { key: "name", header: "Name", cell: (m) => (
      <Link className="inline-flex min-w-0 items-center gap-2 font-medium text-[var(--accent-text)] hover:underline" href={accountHref(m.kind, m.id)}>
        {m.kind === "user" ? <Avatar name={m.display_name || m.username} />
          : <span aria-hidden className="flex size-7 shrink-0 items-center justify-center rounded-full bg-[var(--accent-3-bg)] text-[var(--accent-3)]"><Bot size={14} /></span>}
        <span className="truncate">{m.username}</span>
      </Link>
    ) },
    { key: "kind", header: "Type", width: "150px", cell: (m) => <Badge tone={m.kind === "user" ? "neutral" : "cyan"}>{m.kind === "user" ? "User" : "Service principal"}</Badge> },
    { key: "id", header: "Email/ID", cell: (m) => (m.kind === "user" ? <span title={m.username}>{m.username}</span> : <span className="mono text-[12px] text-[var(--muted)]">{m.id}</span>) },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "110px", align: "right", cell: (m) => <Button variant="ghost" size="sm" icon={<UserMinus />} onClick={() => setRemoving(m)}>Remove</Button> },
  ];

  return (
    <Page narrow trail={TRAIL} title={g?.name ?? "Group"} icon={<UsersRound />} iconHue="violet"
      description={g ? <span className="line-clamp-2 break-all">{g.description || `${g.members.length} ${g.members.length === 1 ? "member" : "members"}`}</span> : undefined}>
      {err && <ErrorBanner onRetry={() => { if (group.error) group.reload(); if (users.error) users.reload(); if (sps.error) sps.reload(); }}>{err}</ErrorBanner>}
      {!g && !err && <SectionSkeleton rows={3} />}
      {g && (
        <>
          <Section title="Group information" icon={<Info />} hue="blue">
            <SettingRow title="Name"><EditableValue label="group name" value={g.name} empty="Unnamed" onSave={(v) => patch({ name: v }, "Group renamed")} /></SettingRow>
            <SettingRow title="Description"><EditableValue label="description" value={g.description} empty="No description" onSave={(v) => patch({ description: v }, "Description saved")} /></SettingRow>
          </Section>

          <Section title="Members" icon={<Users />} hue="violet" bare>
            <Toolbar right={<Button variant="primary" icon={<UserPlus />} disabled={!users.data || !sps.data} onClick={() => setAdding(true)}>Add members</Button>}>
              <Search className="w-[320px]" value={q} onChange={(v) => { setQ(v); setPage(0); }} placeholder="Filter group members" />
            </Toolbar>
            <Table<Member> className="@container @max-[640px]:[&_:is(th,td,col):nth-child(3)]:hidden" columns={columns} rows={shown} rowKey={(m) => m.id}
              empty={<EmptyState compact art={q ? "search" : "list"} title={q ? "No members match your filter" : "This group has no members"}
                description={q ? "Try a different name or clear the filter." : "Add users or service principals so they inherit this group's roles."} />} />
            {members.length > 0 && <Pager page={page} pages={Math.ceil(members.length / pageSize)} onPage={setPage} total={members.length} label="members" pageSize={pageSize} onPageSize={(n) => { setPageSize(n); setPage(0); }} />}
          </Section>

          <Section title="Roles" icon={<ShieldEllipsis />} hue="amber" description="Choose the roles every member of this group holds in every workspace.">
            <DefaultRolesEditor selected={g.roles.map((r) => r.id)} onSave={(ids) => patch({ roles: ids }, "Roles updated")} />
          </Section>

          <Section title="Danger zone" icon={<Trash2 />} hue="rose">
            <SettingRow title="Delete this group" description="Members keep their own roles but lose what the group granted.">
              <Button variant="danger" icon={<Trash2 />} onClick={() => setConfirmDelete(true)}>Delete group</Button>
            </SettingRow>
          </Section>

          {adding && users.data && sps.data && <AddMembersDialog group={g} people={[...users.data, ...sps.data]} onClose={() => setAdding(false)} onSaved={group.reload} />}
          {removing && (
            <ConfirmDialog title="Remove member" confirmLabel="Remove" danger onClose={() => setRemoving(null)}
              body={<>Remove <b>{removing.username}</b> from <b>{g.name}</b>? They keep their own roles but lose what the group granted.</>}
              onConfirm={async () => { await patch({ members: g.members.filter((m) => m.id !== removing.id).map((m) => m.id) }, `Removed ${removing.username} from ${g.name}`); }} />
          )}
          {confirmDelete && (
            <ConfirmDialog title="Delete group" confirmLabel="Delete" danger onClose={() => setConfirmDelete(false)}
              body={<>Delete <b>{g.name}</b>? Members keep their own roles but lose what the group granted.</>}
              onConfirm={async () => { await api(`/api/account/groups/${id}`, { method: "DELETE" }); toast.success(`Group ${g.name} deleted`); router.push("/account/groups"); }} />
          )}
        </>
      )}
    </Page>
  );
}
