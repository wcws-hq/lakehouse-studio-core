// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronDown, ChevronRight, Plus, UsersRound } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, Input, Table, toast, type Column } from "@/components/shell";
import { RoleBadge } from "@/components/rbac/RoleBadge";
import type { GroupNode } from "@/components/rbac/types";
import { useCanManageIdentity } from "@/components/rbac/useRbac";
import { IDENTITY_TRAIL } from "./PrincipalsPage";
import { Page, Toolbar } from "./SettingsShell";
import type { Group } from "./types";
import { ErrorBanner, Field, Modal, NoDirectoryAccess, Search, useCanReadDirectory, useFetch } from "./ui";

const GROUP_HREF = "/settings/workspace/identity-and-access/groups";

function AddGroupDialog({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);

  async function add() {
    setBusy(true);
    try {
      const g = await api<Group>("/api/settings/groups", { method: "POST", body: JSON.stringify({ name, description, members: [], roles: [] }) });
      toast.success(`Group ${g.name} created`);
      onClose(); // the list page stays mounted behind the new route (cacheComponents), so a dialog left open would be back on its spinner after Back
      router.push(`${GROUP_HREF}/${g.id}`);
    } catch {
      setBusy(false);
    }
  }

  return (
    <Modal title="Add group to workspace" onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!name.trim()} onClick={() => void add()}>Add group</Button></>}>
      <Field label="Name"><Input value={name} onChange={(e) => setName(e.target.value)} autoFocus wrapperClassName="w-full" /></Field>
      <Field label="Description"><Input value={description} onChange={(e) => setDescription(e.target.value)} wrapperClassName="w-full" /></Field>
    </Modal>
  );
}

type Row = { node: GroupNode; depth: number; path: string };

/** Walk the forest. A collapsed node hides its children; a search shows every match with its ancestors expanded. */
function flatten(nodes: GroupNode[], open: Set<string>, needle: string): Row[] {
  const out: Row[] = [];
  const matches = (n: GroupNode): boolean => n.name.toLowerCase().includes(needle) || n.children.some(matches);
  const walk = (list: GroupNode[], depth: number, prefix: string) => {
    for (const node of list) {
      if (needle && !matches(node)) continue;
      const path = `${prefix}/${node.id}`;
      out.push({ node, depth, path });
      if ((needle || open.has(path)) && depth < 12) walk(node.children, depth + 1, path);
    }
  };
  walk(nodes, 0, "");
  return out;
}

export default function GroupsPage() {
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [adding, setAdding] = useState(false);
  const canManage = useCanManageIdentity();
  const canRead = useCanReadDirectory();
  const tree = useFetch<{ roots: GroupNode[]; owned: string[] }>("/api/rbac/groups/tree");
  const rows = useMemo(() => flatten(tree.data?.roots ?? [], open, q.trim().toLowerCase()), [tree.data, open, q]);
  const total = useMemo(() => {
    const ids = new Set<string>();
    const walk = (list: GroupNode[], depth: number) => list.forEach((n) => { ids.add(n.id); if (depth < 12) walk(n.children, depth + 1); });
    walk(tree.data?.roots ?? [], 0);
    return ids.size;
  }, [tree.data]);
  const toggle = (path: string) => setOpen((o) => { const n = new Set(o); if (n.has(path)) n.delete(path); else n.add(path); return n; });

  const columns: Column<Row>[] = [
    { key: "name", header: "Name", width: "32%", cell: ({ node, depth, path }) => (
      <span className="flex min-w-0 items-center gap-1" style={{ paddingLeft: depth * 20 }}>
        {node.children.length > 0 ? (
          <button type="button" aria-expanded={open.has(path) || !!q} aria-label={`${open.has(path) ? "Collapse" : "Expand"} ${node.name}`} onClick={() => toggle(path)}
            className="flex size-5 shrink-0 cursor-pointer items-center justify-center rounded text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]">
            {open.has(path) || q ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />}
          </button>
        ) : <span className="size-5 shrink-0" />}
        <Link className="inline-flex min-w-0 items-center gap-2 text-[var(--accent-text)] hover:underline" href={`${GROUP_HREF}/${node.id}`}>
          <span className="flex size-6 shrink-0 items-center justify-center rounded-full bg-[var(--accent-2-bg)] text-[var(--accent-2)]"><UsersRound size={13} aria-hidden /></span>
          <span className="truncate">{node.name}</span>
        </Link>
        {node.children.length > 0 && <span className="shrink-0 text-[12px] text-[var(--muted)]">{node.children.length} nested</span>}
      </span>
    ) },
    { key: "source", header: "Source", width: "110px", cell: ({ node }) => <Badge tone={node.source === "manual" ? "neutral" : "info"}>{node.source === "manual" ? "Manual" : "Managed by SSO"}</Badge> },
    { key: "members", header: "Members", width: "90px", align: "right", cell: ({ node }) => <span className="tnum">{node.member_count}</span> },
    { key: "owners", header: "Owners", width: "18%", cell: ({ node }) => (node.owners.length ? <span title={node.owners.map((o) => o.username).join(", ")}>{node.owners.map((o) => o.display_name || o.username).join(", ")}</span> : <span className="text-[var(--muted)]">None</span>) },
    { key: "roles", header: "Roles", className: "whitespace-normal!", cell: ({ node }) => (node.roles.length ? <span className="flex flex-wrap gap-1">{node.roles.map((r) => <RoleBadge key={r.id} role={r} linked />)}</span> : <span className="text-[var(--muted)]">None</span>) },
  ];

  return (
    <Page trail={IDENTITY_TRAIL} title="Groups" icon={<UsersRound />} iconHue="violet" description="Collections of users, service principals and other groups that share roles. Groups can be nested: members of a child group inherit what the parent group holds. Groups and memberships that come from single sign-on are managed: they sync at each sign-in and are read-only here.">
      {tree.error && <ErrorBanner onRetry={tree.reload}>{tree.error}</ErrorBanner>}
      <Toolbar right={<Button variant="primary" icon={<Plus />} disabled={!canManage} title={canManage === false ? "Requires the identity.manage permission" : undefined} onClick={() => setAdding(true)}>Add group</Button>}>
        <Search className="w-[298px]" value={q} onChange={setQ} placeholder="Search groups" />
        {tree.data && <Badge>{total} total</Badge>}
        {tree.data && tree.data.roots.some((r) => r.children.length > 0) && !q && (
          <Button size="sm" variant="ghost" onClick={() => setOpen(open.size ? new Set() : new Set(allPaths(tree.data!.roots)))}>{open.size ? "Collapse all" : "Expand all"}</Button>
        )}
      </Toolbar>
      <Table columns={columns} rows={rows} rowKey={(r) => r.path} density="dense" minWidth={900} loading={!tree.data && !tree.error}
        empty={tree.error ? null : canRead === false && !q ? <NoDirectoryAccess what="groups" /> : <EmptyState art={q ? "search" : "list"} title={q ? "No group matches your search" : "No group found"}
          description={q ? "Try a different name or clear the search." : "Groups let you give the same roles to many people at once."}
          action={!q && canManage ? <Button variant="primary" icon={<Plus />} onClick={() => setAdding(true)}>Add group</Button> : undefined} />} />
      {adding && <AddGroupDialog onClose={() => setAdding(false)} />}
    </Page>
  );
}

function allPaths(nodes: GroupNode[], prefix = "", depth = 0): string[] {
  return nodes.flatMap((n) => {
    const path = `${prefix}/${n.id}`;
    return n.children.length && depth < 12 ? [path, ...allPaths(n.children, path, depth + 1)] : [];
  });
}
