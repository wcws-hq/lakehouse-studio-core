// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState } from "react";
import { Check, ChevronDown, Info, Search, X } from "lucide-react";
import { DirectoryPicker } from "@/components/directory/DirectoryPicker";
import type { DirectoryEntry } from "@/components/directory/directory";
import { Badge, Button, Dialog, EmptyState, Input, Menu, Popover, SearchInput, Table, cx, toast, type Column, type MenuEntry } from "@/components/shell";
import { cat, enc, send } from "./api";
import { ConfirmDialog } from "./DropDialog";
import { TableCard } from "./kit";
import { ErrorBox, Loading, useAsync, useSubmit } from "./ui";

type Privilege = { name: string; description: string; beta: boolean };
type Grant = { principal: string; privilege: string; object: string; inherited: boolean; granted_at: string };
type Grants = { owner: string; kind: string; privileges: Privilege[]; grants: Grant[]; own_only?: boolean; can_manage: boolean; shared_metastore: string | null; table_access_mode: "open" | "grants" };

/** `account users` is every signed-in person; say so instead of showing the bare group name. */
const grantee = (name: string) => (name === "account users" ? "Account users (everyone)" : name);
/** Kinds the table access mode decides (catalogs, schemas, tables and views). */
const DATA_KINDS = new Set(["catalog", "schema", "table", "view"]);

/** Everyone who is signed in: a fixed choice, not a directory entry. */
const ACCOUNT_USERS: DirectoryEntry = { kind: "group", id: "account users", name: "account users" };

/** Chips plus a type-ahead over the workspace's users, service principals and groups (2 or more characters, at most 10 matches, never the whole list). A grant is made by name: a person's username or a group's name. */
function PrincipalPicker({ value, onChange }: { value: string[]; onChange: (v: string[]) => void }) {
  const add = (e: DirectoryEntry) => {
    const name = e.kind === "group" ? e.name : e.username ?? e.name;
    if (!value.includes(name)) onChange([...value, name]);
  };
  return (
    <div className="flex flex-col gap-2">
      <DirectoryPicker kinds={["user", "service_principal", "group"]} label="Principals" placeholder="Type to find users, service principals and groups" extra={[ACCOUNT_USERS]} onPick={add} autoFocus />
      {value.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          {value.map((p) => (
            <Badge key={p}>{grantee(p)}<button type="button" aria-label={`Remove ${grantee(p)}`} onClick={() => onChange(value.filter((x) => x !== p))}><X size={12} /></button></Badge>
          ))}
        </div>
      )}
    </div>
  );
}

function PrivilegeRow({ p, checked, onToggle }: { p: Privilege; checked: boolean; onToggle: () => void }) {
  return (
    <label className="flex cursor-pointer items-center gap-2 py-[3px]">
      <input type="checkbox" checked={checked} onChange={onToggle} className="size-4 accent-[var(--accent)]" />
      <code className="rounded bg-[var(--tag-bg)] px-1.5 py-px text-[13px]">{p.name}</code>
      <span className="text-[var(--muted)]">{p.description}</span>
      {p.beta && <Badge tone="info">Beta</Badge>}
    </label>
  );
}

const GENERAL = new Set(["ALL PRIVILEGES", "MANAGE", "READ METADATA"]);

function GrantDialog({ fqn, privileges, onClose, onDone }: { fqn: string; privileges: Privilege[]; onClose: () => void; onDone: () => void }) {
  const [principals, setPrincipals] = useState<string[]>([]);
  const [picked, setPicked] = useState<string[]>([]);
  const toggle = (n: string) => setPicked((x) => (x.includes(n) ? x.filter((y) => y !== n) : [...x, n]));

  const { busy, submit } = useSubmit(async () => {
    await send("POST", "/grants", { fqn, principals, privileges: picked });
    toast.success(`Granted ${picked.length === 1 ? picked[0] : `${picked.length} privileges`} to ${principals.length === 1 ? grantee(principals[0]) : `${principals.length} principals`}`);
    onDone();
  });
  return (
    <Dialog title={`Grant on ${fqn}`} width={880} onClose={onClose} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={principals.length === 0 || picked.length === 0} onClick={submit}>Confirm</Button>
    </>}>
      <div className="flex flex-col gap-5 pb-2">
        <div>
          <div className="mb-1 font-semibold">Principals<span className="text-[var(--err)]">*</span></div>
          <PrincipalPicker value={principals} onChange={setPrincipals} />
        </div>
        <div>
          <div className="mb-2 font-semibold">Privileges<span className="text-[var(--err)]">*</span></div>
          {privileges.filter((p) => !GENERAL.has(p.name)).map((p) => <PrivilegeRow key={p.name} p={p} checked={picked.includes(p.name)} onToggle={() => toggle(p.name)} />)}
          <div className="my-3 h-px bg-[var(--divider)]" />
          {privileges.filter((p) => GENERAL.has(p.name)).map((p) => <PrivilegeRow key={p.name} p={p} checked={picked.includes(p.name)} onToggle={() => toggle(p.name)} />)}
        </div>
      </div>
    </Dialog>
  );
}

/** Searchable multi-select of the privileges that appear in the table. */
function PrivilegeFilter({ present, value, onChange }: { present: string[]; value: string[]; onChange: (v: string[]) => void }) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const anchor = useRef<HTMLDivElement>(null);
  const shown = present.filter((p) => p.toLowerCase().includes(search.toLowerCase()));
  return (
    <>
      <div ref={anchor}>
        <Button iconRight={<ChevronDown />} className={cx(value.length > 0 && "border-[var(--accent)]")} onClick={() => setOpen((o) => !o)}>Privileges{value.length > 0 && ` (${value.length})`}</Button>
      </div>
      <Popover anchorRef={anchor} open={open} onClose={() => setOpen(false)} align="end" className="w-[260px] p-2">
        <Input aria-label="Search privileges" autoFocus placeholder="Search" value={search} leading={<Search />} wrapperClassName="w-full" onChange={(e) => setSearch(e.target.value)} />
        {shown.length === 0 ? <div className="px-1 pb-1 pt-3 text-center text-[var(--muted)]">No results found</div> : (
          <div className="mt-1">
            {shown.map((p) => (
              <label key={p} className="flex h-8 cursor-pointer items-center gap-2 px-1 hover:bg-[var(--hover)]">
                <input type="checkbox" checked={value.includes(p)} className="size-4 accent-[var(--accent)]" onChange={() => onChange(value.includes(p) ? value.filter((x) => x !== p) : [...value, p])} />{p}
              </label>
            ))}
          </div>
        )}
      </Popover>
    </>
  );
}

const SOURCES = ["catalog", "schema", "this"] as const;
const SOURCE_LABEL = { catalog: "Inherited from catalog", schema: "Inherited from schema", this: "Only this object" } as const;

function menuCheck(on: boolean) {
  return on ? <Check /> : <span className="size-4 rounded-sm border border-[var(--border)]" />;
}

/** Permissions tab shared by every object kind: grant, revoke, filter by privilege, origin and principal. */
export default function PermissionsPanel({ fqn }: { fqn: string }) {
  const q = useAsync(() => cat<Grants>(`/grants?fqn=${enc(fqn)}`), fqn);
  const [dialog, setDialog] = useState(false);
  const [revoking, setRevoking] = useState(false);
  const [filter, setFilter] = useState("");
  const [privs, setPrivs] = useState<string[]>([]);
  const [sources, setSources] = useState<string[]>([]);
  const [selected, setSelected] = useState<string[]>([]);

  const id = (g: Grant) => `${g.object}|${g.principal}|${g.privilege}`;
  const depth = fqn.split(".").length;
  const sourceOf = (g: Grant) => (!g.inherited ? "this" : g.object.split(".").length === 1 ? "catalog" : "schema");
  const rows = useMemo(() => {
    const f = filter.trim().toLowerCase();
    return (q.data?.grants ?? []).filter((g) => (!f || g.principal.toLowerCase().includes(f) || g.object.toLowerCase().includes(f))
      && (privs.length === 0 || privs.includes(g.privilege)) && (sources.length === 0 || sources.includes(sourceOf(g))));
  }, [q.data, filter, privs, sources]);
  const present = useMemo(() => [...new Set((q.data?.grants ?? []).map((g) => g.privilege))].sort(), [q.data]);
  const revocable = rows.filter((g) => !g.inherited);
  const chosen = revocable.filter((g) => selected.includes(id(g)));

  async function revoke() {
    await send("POST", "/grants/revoke", { fqn, grants: chosen.map((g) => ({ principal: g.principal, privilege: g.privilege })) });
    toast.success(`Revoked ${chosen.length} privilege${chosen.length === 1 ? "" : "s"}`);
  }

  if (q.error) return <ErrorBox message={q.error} />;
  if (!q.data) return <Loading />;

  const notice = !DATA_KINDS.has(q.data.kind) ? null
    : q.data.table_access_mode === "grants" ? "Table access is set to grants: tables are closed until someone grants access. To read a table a person needs SELECT on it (or on its schema or catalog) and also USE SCHEMA on its schema and USE CATALOG on its catalog. Owners and workspace admins always have access."
    : q.data.grants.length > 0 ? "This object has grants, so it is closed to everyone not named. Without grants it is open to every member who can read the catalog."
    : null;
  const sourceItems: MenuEntry[] = SOURCES.filter((s) => s !== "catalog" || depth > 1).filter((s) => s !== "schema" || depth > 2)
    .map((s) => ({ label: SOURCE_LABEL[s], icon: menuCheck(sources.includes(s)), onSelect: () => setSources((x) => (x.includes(s) ? x.filter((y) => y !== s) : [...x, s])) }));

  const columns: Column<Grant>[] = [
    { key: "pick", width: "44px", header: (
      <input type="checkbox" aria-label="Select all" checked={revocable.length > 0 && chosen.length === revocable.length} disabled={revocable.length === 0}
        onChange={(e) => setSelected(e.target.checked ? revocable.map(id) : [])} className="size-4 accent-[var(--accent)]" />
    ), cell: (g) => !g.inherited && (
      <input type="checkbox" aria-label={`Select ${g.privilege} for ${g.principal}`} checked={selected.includes(id(g))}
        onChange={() => setSelected((s) => (s.includes(id(g)) ? s.filter((x) => x !== id(g)) : [...s, id(g)]))} className="size-4 accent-[var(--accent)]" />
    ) },
    { key: "principal", header: "Principal", width: "34%", cell: (g) => <span title={g.principal}>{grantee(g.principal)}</span> },
    { key: "privilege", header: "Privilege", width: "26%", cell: (g) => <Badge tone="info">{g.privilege}</Badge> },
    { key: "object", header: "Object", cell: (g) => <span className="text-[var(--muted)]" title={g.object}>{g.inherited ? `Inherited from ${g.object}` : "This object"}</span> },
  ];

  return (
    <div>
      {q.data.shared_metastore && (
        <p className="mb-3 text-[13px] text-[var(--muted)]">
          These permissions belong to the shared metastore <strong>{q.data.shared_metastore}</strong>. They apply in every workspace attached to it and are enforced on queries and changes.
          Workspace admins can use every object; owners and holders of MANAGE can change permissions.
        </p>
      )}
      {notice && (
        <div role="note" className="mb-3 flex items-start gap-2.5 rounded-lg border border-[var(--accent-line)] bg-[var(--info-bg)] px-3 py-2 text-[12px] leading-5">
          <Info size={16} aria-hidden className="mt-0.5 shrink-0 text-[var(--accent-text)]" />
          <div className="min-w-0 flex-1">{notice}</div>
        </div>
      )}
      {q.data.own_only && <p className="mb-3 text-[13px] text-[var(--muted)]">You see only your own privileges on this object. Owners, holders of MANAGE or READ METADATA and workspace admins see everyone&apos;s.</p>}
      {!q.data.own_only && !q.data.can_manage && <p className="mb-3 text-[13px] text-[var(--muted)]">You can see everyone&apos;s privileges on this object, but only the owner, holders of MANAGE and workspace admins can change them.</p>}
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Button variant="primary" disabled={!q.data.can_manage} title={!q.data.can_manage ? "Only the owner, holders of MANAGE and workspace admins can grant" : undefined} onClick={() => setDialog(true)}>Grant</Button>
        <Button disabled={chosen.length === 0 || !q.data.can_manage} onClick={() => setRevoking(true)}>Revoke</Button>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <PrivilegeFilter present={present} value={privs} onChange={setPrivs} />
          <Menu align="end" trigger={<Button iconRight={<ChevronDown />} className={cx(sources.length > 0 && "border-[var(--accent)]")}>Inherited{sources.length > 0 && ` (${sources.length})`}</Button>} items={sourceItems} />
          <SearchInput aria-label="Filter by principal or object" placeholder="Filter by principal or object" value={filter} onValueChange={setFilter} wrapperClassName="w-[260px]" />
        </div>
      </div>
      <TableCard>
        <Table columns={columns} rows={rows} rowKey={id}
          empty={<EmptyState compact art={q.data.grants.length === 0 ? "folder" : "search"} title={q.data.grants.length === 0 ? "No permissions granted yet" : "No permissions match the filters"}
            description={q.data.grants.length === 0 ? `Only the owner (${q.data.owner}) has access. Use Grant to give a user or group access.` : undefined} />} />
      </TableCard>
      {dialog && <GrantDialog fqn={fqn} privileges={q.data.privileges} onClose={() => setDialog(false)} onDone={() => { setDialog(false); q.reload(); }} />}
      {revoking && (
        <ConfirmDialog title="Revoke privileges" confirmLabel="Revoke" onClose={() => setRevoking(false)} run={revoke}
          onDone={() => { setSelected([]); setRevoking(false); q.reload(); }}
          message={<>
            Revoke {chosen.length} privilege{chosen.length === 1 ? "" : "s"} on <span className="mono">{fqn}</span>?
            <span className="mt-2 block text-[var(--muted)]">{chosen.map((g) => <span key={id(g)} className="block">{g.privilege} from {grantee(g.principal)}</span>)}</span>
          </>} />
      )}
    </div>
  );
}
