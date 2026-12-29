// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Bot, Lock, Plus, Trash2, User, UsersRound, X } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/app/lib";
import { DirectoryPicker } from "@/components/directory/DirectoryPicker";
import { directoryKey, type DirectoryEntry } from "@/components/directory/directory";
import { Badge, Button, EmptyState, Table, Tabs, toast, type Column } from "@/components/shell";
import { RolePicker } from "@/components/rbac/RolePicker";
import type { GroupTree } from "@/components/rbac/types";
import { rbacApi, useCanManageIdentity } from "@/components/rbac/useRbac";
import { IDENTITY_TRAIL } from "./PrincipalsPage";
import { EntitlementsSection } from "./EntitlementsSection";
import { EditableValue, Page, Section, SectionSkeleton, SettingRow, Toolbar } from "./SettingsShell";
import type { Group, Principal } from "./types";
import { ConfirmDialog, ErrorBanner, Modal, NoDirectoryAccess, Pager, PickList, Search, useCanReadDirectory, useFetch } from "./ui";

type Tab = "info" | "members" | "nested" | "roles" | "entitlements";
type Member = Group["members"][number];
type Child = Group["child_groups"][number];
const HREF = "/settings/workspace/identity-and-access";

const SourceBadge = ({ source }: { source: string }) => <Badge tone={source === "sso" ? "info" : "neutral"} icon={source === "sso" ? <Lock aria-hidden /> : undefined}>{source === "sso" ? "Managed by SSO" : "Manual"}</Badge>;

function PickDialog({ title, intro, placeholder, items, confirm, onConfirm, onClose }: {
  title: string; intro: string; placeholder: string; items: { id: string; label: string; sub?: string }[]; confirm: string; onConfirm: (ids: string[]) => Promise<void>; onClose: () => void;
}) {
  const [picked, setPicked] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  async function go() {
    setBusy(true);
    try { await onConfirm(picked); onClose(); } catch { setBusy(false); }
  }
  return (
    <Modal title={title} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={picked.length === 0} onClick={() => void go()}>{confirm}</Button></>}>
      <div>{intro}</div>
      <PickList placeholder={placeholder} selected={picked} onChange={setPicked} items={items} />
    </Modal>
  );
}

/** Adds people or service principals found by searching: 2 or more characters at a time, never the whole directory, so group owners without identity.read can use it. */
function MemberSearchDialog({ title, intro, taken, confirm, onConfirm, onClose }: {
  title: string; intro: string; taken: Set<string>; confirm: string; onConfirm: (ids: string[]) => Promise<void>; onClose: () => void;
}) {
  const [picked, setPicked] = useState<DirectoryEntry[]>([]);
  const [busy, setBusy] = useState(false);
  async function go() {
    setBusy(true);
    try { await onConfirm(picked.map((p) => p.id)); onClose(); } catch { setBusy(false); }
  }
  return (
    <Modal title={title} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={picked.length === 0} onClick={() => void go()}>{confirm}</Button></>}>
      <div>{intro}</div>
      <DirectoryPicker kinds={["user", "service_principal"]} label="Find people to add" placeholder="Type to find users and service principals" autoFocus
        exclude={new Set([...taken, ...picked.map(directoryKey)])} onPick={(e) => setPicked((p) => [...p, e])} />
      <ul aria-label="To be added" className="mt-3 flex flex-wrap gap-1.5">
        {picked.length === 0 && <li className="text-[var(--muted)]">Nobody chosen yet.</li>}
        {picked.map((p) => (
          <li key={directoryKey(p)}><Badge>{p.username ?? p.name}<button type="button" aria-label={`Remove ${p.username ?? p.name}`} onClick={() => setPicked((all) => all.filter((x) => x.id !== p.id))}><X size={12} /></button></Badge></li>
        ))}
      </ul>
    </Modal>
  );
}

function RolesEditor({ group, disabled, onSaved }: { group: Group; disabled: boolean; onSaved: () => void }) {
  const initial = group.roles.map((r) => r.id);
  const [roles, setRoles] = useState(initial);
  const [busy, setBusy] = useState(false);
  const dirty = roles.length !== initial.length || roles.some((r) => !initial.includes(r));
  async function save() {
    setBusy(true);
    try {
      await api(`/api/settings/groups/${group.id}`, { method: "PATCH", body: JSON.stringify({ roles }) });
      toast.success("Roles updated");
      onSaved();
    } catch { /* toasted by the api helper */ } finally { setBusy(false); }
  }
  return (
    <Section title="Roles at account scope" description="Everyone in this group, including members of nested groups, holds these roles in every workspace.">
      <div className="space-y-3 py-4">
        <RolePicker multiple value={roles} onChange={setRoles} scope="account" disabled={disabled} />
        {!disabled && <div className="flex justify-end gap-2"><Button disabled={!dirty} onClick={() => setRoles(initial)}>Discard</Button><Button variant="primary" loading={busy} disabled={!dirty} onClick={() => void save()}>Save roles</Button></div>}
        <p className="text-[12px] text-[var(--muted)]">To give a role in one workspace only, or to deny it, use <Link className="text-[var(--accent-text)] hover:underline" href={`${HREF}/assignments?principal=${group.id}`}>Assignments</Link>.</p>
      </div>
    </Section>
  );
}

export default function GroupDetail() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [tab, setTab] = useState<Tab>("members");
  const [q, setQ] = useState("");
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(20);
  const [dialog, setDialog] = useState<"members" | "child" | "owners" | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [removing, setRemoving] = useState<Member | null>(null);
  const [removingChild, setRemovingChild] = useState<Child | null>(null);
  const isAdmin = useCanManageIdentity() ?? false;
  const group = useFetch<Group>(`/api/settings/groups/${id}`);
  const tree = useFetch<GroupTree>("/api/rbac/groups/tree");
  const canRead = useCanReadDirectory();
  const users = useFetch<Principal[]>(canRead ? "/api/settings/users" : null);
  const groups = useFetch<Group[]>(canRead ? "/api/settings/groups" : null);
  const g = group.data;

  const find = (nodes: GroupTree["roots"]): GroupTree["roots"][number] | undefined => { for (const n of nodes) { if (n.id === id) return n; const f = find(n.children); if (f) return f; } return undefined; };
  const canMembers = isAdmin || !!find(tree.data?.roots ?? [])?.can_manage_members;
  const ownerOnly = !isAdmin && canMembers;
  const reloadAll = () => { group.reload(); tree.reload(); };

  async function patch(body: Record<string, unknown>, message: string) {
    await api(`/api/settings/groups/${id}`, { method: "PATCH", body: JSON.stringify(body) });
    toast.success(message);
    group.reload();
  }

  const members = (g?.members ?? []).filter((m) => `${m.username} ${m.display_name}`.toLowerCase().includes(q.toLowerCase()));
  const pages = Math.ceil(members.length / pageSize);
  const shown = members.slice(page * pageSize, page * pageSize + pageSize);
  const err = group.error ?? tree.error ?? users.error ?? groups.error;

  const columns: Column<Member>[] = [
    { key: "name", header: "Name", width: "34%", cell: (m) => (
      <Link className="inline-flex max-w-full items-center gap-2 text-[var(--accent-text)] hover:underline" href={`${HREF}/${m.kind === "user" ? "users" : "service-principals"}/${m.id}`}>
        {m.kind === "user" ? <User size={14} className="shrink-0 text-[var(--muted)]" aria-hidden /> : <Bot size={14} className="shrink-0 text-[var(--muted)]" aria-hidden />}
        <span className="truncate">{m.username}</span>
      </Link>
    ) },
    { key: "ident", header: "Name or ID", cell: (m) => (m.kind === "user" ? m.display_name : <span className="mono text-[12px] text-[var(--muted)]">{m.id}</span>) },
    { key: "src", header: "Membership", width: "190px", cell: (m) => <SourceBadge source={m.source} /> },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "100px", align: "right", cell: (m) => (m.source === "sso"
      ? <span className="text-[12px] text-[var(--muted)]" title="Managed by the sign-in provider. Change it there.">Locked</span>
      : canMembers ? <Button variant="ghost" size="sm" aria-label={`Remove ${m.username}`} onClick={() => setRemoving(m)}>Remove</Button> : null) },
  ];
  const childColumns: Column<Child>[] = [
    { key: "name", header: "Group", cell: (c) => <Link className="text-[var(--accent-text)] hover:underline" href={`${HREF}/groups/${c.id}`}>{c.name}</Link> },
    { key: "src", header: "Nesting", width: "190px", cell: (c) => <SourceBadge source={c.source} /> },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "100px", align: "right", cell: (c) => (isAdmin && c.source !== "sso" ? <Button variant="ghost" size="sm" aria-label={`Remove ${c.name}`} onClick={() => setRemovingChild(c)}>Remove</Button> : null) },
  ];

  const tabs = [
    { value: "info" as const, label: "Group information" },
    { value: "members" as const, label: "Members", count: g?.members.length },
    { value: "nested" as const, label: "Nested groups", count: g ? g.child_groups.length + g.parents.length : undefined },
    { value: "roles" as const, label: "Roles", count: g?.roles.length },
    { value: "entitlements" as const, label: "Entitlements", count: g?.entitlements.length },
  ];

  return (
    <Page narrow={tab !== "members"} trail={[...IDENTITY_TRAIL, { label: "Groups", href: `${HREF}/groups` }]} title={g ? g.name : "Group details"} icon={<UsersRound />} iconHue="violet"
      description={g ? (g.description || "Group details") : "Group details"}>
      {err && (canRead === false && group.error ? <NoDirectoryAccess what="groups" /> : <ErrorBanner>{err}</ErrorBanner>)}
      {!g && !err && <SectionSkeleton rows={3} />}
      {g && (
        <>
          {ownerOnly && <div role="note" className="mb-4 rounded-lg border border-[var(--accent-line)] bg-[var(--info-bg)] px-3 py-2 text-[var(--accent-text)]">You own this group. You can add and remove members. Everything else is managed by an administrator.</div>}
          <Tabs className="mb-5" value={tab} onChange={setTab} tabs={tabs} />

          {tab === "info" && (
            <>
              <Section>
                <SettingRow title="Name"><EditableValue label="group name" readOnly={!isAdmin || g.source === "sso"} value={g.name} empty="Unnamed" onSave={(v) => patch({ name: v }, "Group renamed")} /></SettingRow>
                <SettingRow title="Description"><EditableValue label="description" readOnly={!isAdmin} value={g.description} empty="No description" onSave={(v) => patch({ description: v }, "Description saved")} /></SettingRow>
                <SettingRow title="External ID" description="The identifier the sign-in provider or SCIM client uses for this group."><span className="mono text-[12px]">{g.external_id || "Not set"}</span></SettingRow>
                <SettingRow title="Source" description="Where this group comes from."><Badge tone={g.source === "manual" ? "neutral" : "info"}>{g.source === "manual" ? "Manual" : g.source}</Badge></SettingRow>
                <SettingRow title="Owners" description="Owners can add and remove members of this group and nothing else.">
                  <span className="flex flex-wrap justify-end gap-1.5">
                    {g.owners.length === 0 && <span className="text-[var(--muted)]">None</span>}
                    {g.owners.map((o) => <Badge key={o.id} tone="violet">{o.display_name || o.username}</Badge>)}
                  </span>
                  {isAdmin && <Button size="sm" onClick={() => setDialog("owners")}>Edit owners</Button>}
                </SettingRow>
              </Section>
              {isAdmin && <Section title="Danger zone">
                <SettingRow title="Delete group" description="Members keep their own roles but lose what the group granted.">
                  <Button variant="danger" icon={<Trash2 />} onClick={() => setConfirmDelete(true)}>Delete group</Button>
                </SettingRow>
              </Section>}
            </>
          )}

          {tab === "members" && (
            <>
              <Toolbar right={<Button variant="primary" icon={<Plus />} disabled={!canMembers} onClick={() => setDialog("members")}>Add members</Button>}>
                <Search className="w-[374px]" value={q} onChange={(v) => { setQ(v); setPage(0); }} placeholder="Filter group members" />
              </Toolbar>
              <Table columns={columns} rows={shown} rowKey={(m) => m.id} density="dense" minWidth={720}
                empty={<EmptyState art={q ? "search" : "list"} title={q ? "No members match your filter" : "This group has no members"}
                  description={q ? "Try a different name or clear the filter." : "Add users or service principals so they inherit the roles of this group."} />} />
              {members.length > 0 && <Pager page={page} pages={pages} onPage={setPage} total={members.length} label="members" pageSize={pageSize} onPageSize={(n) => { setPageSize(n); setPage(0); }} />}
            </>
          )}

          {tab === "nested" && (
            <>
              <Section title="Groups inside this group" description="Their members inherit everything this group holds." bare actions={isAdmin && <Button variant="primary" icon={<Plus />} disabled={!groups.data} onClick={() => setDialog("child")}>Add child group</Button>}>
                <Table columns={childColumns} rows={g.child_groups} rowKey={(c) => c.id} density="dense"
                  empty={<EmptyState art="list" title="No child groups" description="Nest a group to give its members this group's roles." />} />
              </Section>
              <Section title="Parent groups" description="This group is nested in these groups. Change nesting from the parent.">
                <div className="flex flex-wrap gap-1.5 py-4">
                  {g.parents.length === 0 && <span className="text-[var(--muted)]">Not nested in any group</span>}
                  {g.parents.map((p) => <Link key={p.id} href={`${HREF}/groups/${p.id}`}><Badge tone="violet">{p.name}</Badge></Link>)}
                </div>
              </Section>
            </>
          )}

          {tab === "roles" && <RolesEditor key={g.roles.map((r) => r.id).join(",")} group={g} disabled={!isAdmin} onSaved={reloadAll} />}
          {tab === "entitlements" && <EntitlementsSection path="groups" id={g.id} held={g.entitlements} canEdit={isAdmin} onSaved={reloadAll} subject={g.name} />}

          {dialog === "members" && (
            <MemberSearchDialog title="Add members" intro="Users and service principals added here inherit the roles of this group." confirm="Add members" onClose={() => setDialog(null)}
              taken={new Set(g.members.map((m) => `${m.kind}:${m.id}`))}
              onConfirm={async (ids) => { await rbacApi.changeGroupMembers(g.id, { add: ids }); toast.success(ids.length === 1 ? "Member added" : `${ids.length} members added`); reloadAll(); }} />
          )}
          {dialog === "child" && groups.data && (
            <PickDialog title="Add child groups" intro="Members of the chosen groups inherit this group's roles. A group cannot contain itself or one of its own parents." placeholder="Filter groups" confirm="Add groups" onClose={() => setDialog(null)}
              items={groups.data.filter((x) => x.id !== g.id && !g.child_groups.some((c) => c.id === x.id) && !g.parents.some((p) => p.id === x.id)).map((x) => ({ id: x.id, label: x.name }))}
              onConfirm={async (ids) => { await rbacApi.setGroupChildren(g.id, [...g.child_groups.map((c) => c.id), ...ids]); toast.success("Nesting updated"); reloadAll(); }} />
          )}
          {dialog === "owners" && users.data && (
            <OwnersDialog group={g} users={users.data} onClose={() => setDialog(null)} onSaved={reloadAll} />
          )}
          {removing && (
            <ConfirmDialog title="Remove member" confirmLabel="Remove" danger onClose={() => setRemoving(null)}
              body={<>Remove <b>{removing.username}</b> from <b>{g.name}</b>? They keep their own roles but lose what the group granted.</>}
              onConfirm={async () => { await rbacApi.changeGroupMembers(g.id, { remove: [removing.id] }); toast.success(`Removed ${removing.username} from ${g.name}`); reloadAll(); }} />
          )}
          {removingChild && (
            <ConfirmDialog title="Remove child group" confirmLabel="Remove" danger onClose={() => setRemovingChild(null)}
              body={<>Take <b>{removingChild.name}</b> out of <b>{g.name}</b>? Its members lose what {g.name} granted.</>}
              onConfirm={async () => { await rbacApi.setGroupChildren(g.id, g.child_groups.filter((c) => c.id !== removingChild.id).map((c) => c.id)); toast.success("Nesting updated"); reloadAll(); }} />
          )}
          {confirmDelete && (
            <ConfirmDialog title="Delete group" confirmLabel="Delete" danger onClose={() => setConfirmDelete(false)}
              body={<>Delete <b>{g.name}</b>? Members keep their own roles but lose what the group granted.</>}
              onConfirm={async () => { await api(`/api/settings/groups/${id}`, { method: "DELETE" }); toast.success(`Group ${g.name} deleted`); router.push(`${HREF}/groups`); }} />
          )}
        </>
      )}
    </Page>
  );
}

function OwnersDialog({ group, users, onClose, onSaved }: { group: Group; users: Principal[]; onClose: () => void; onSaved: () => void }) {
  const [owners, setOwners] = useState(group.owners.map((o) => o.id));
  const [busy, setBusy] = useState(false);
  async function save() {
    setBusy(true);
    try { await rbacApi.setGroupOwners(group.id, owners); toast.success("Owners updated"); onSaved(); onClose(); } catch { setBusy(false); }
  }
  return (
    <Modal title="Edit owners" onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} onClick={() => void save()}>Save owners</Button></>}>
      <div>Owners can add and remove members of {group.name}. They cannot change roles, nesting or the group itself.</div>
      <PickList placeholder="Filter users" selected={owners} onChange={setOwners} items={users.map((u) => ({ id: u.id, label: u.username, sub: u.display_name }))} />
    </Modal>
  );
}
