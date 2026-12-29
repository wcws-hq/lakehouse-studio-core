// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState, type ReactNode } from "react";
import { Globe, Link2, ShieldCheck, ShieldOff, X } from "lucide-react";
import { api } from "@/app/lib";
import { ErrorBanner, useFetch, useIsAdmin } from "@/components/admin/ui";
import { Badge, Button, Dialog, IconButton, Input, Select, Skeleton, copyText, toast } from "@/components/shell";
import { levelInfo, levelLabel } from "./accessLevels";
import { AclPrincipalPicker, PrincipalName, principalKey, type AclPrincipal } from "./AclPrincipalPicker";
import { WhoHasAccess } from "./WhoHasAccess";
import { useAsync, useRegistry } from "./useRbac";

type Entry = AclPrincipal & { level: string };
type InheritedEntry = Entry & { kind: string; object: string };
type Perms = { levels: string[]; entries: Entry[]; inherited?: InheritedEntry[]; restricted?: boolean; owner?: string };
type Rule = { id: string; kind: string; object: string; principal_kind: string; principal_id: string; principal_name: string; level: string; effect: "allow" | "deny"; note: string; created_by: string };
type Container = { kind: string; id: string; entries: Entry[] };

export type ObjectAccessDialogProps = {
  /** An object kind of the registry (serving-endpoint, notebook, table, secret, ...). */
  kind: string;
  /** The id the object's access list is stored under. */
  objectId: string;
  /** What the dialog is about, usually the object's name. */
  title: string;
  open: boolean;
  onClose: () => void;
  /** Called after the access list or a deny rule changed. */
  onChanged?: () => void;
  /** False when the caller already knows the person cannot manage access: the lists are shown read-only. */
  canEdit?: boolean;
  /** A link to the object, offered as a Copy link button. */
  link?: string;
  /** Extra content shown under the access list (an embed snippet, for instance), and extra footer buttons. */
  extra?: ReactNode;
  footerExtra?: ReactNode;
};

const enc = encodeURIComponent;
/** Workspace items with their own access list; the list may also name every signed-in person. */
const ITEM_KINDS = ["folder", "notebook", "file", "query", "dashboard", "alert"];
const EVERYONE = { id: "account users", name: "Account users", detail: "every signed-in person" };
/** SQL warehouses keep their own route; every other kind lives under /api/ml-permissions. */
const aclPath = (kind: string, id: string) => (kind === "warehouse" ? `/api/warehouses/${enc(id)}/permissions` : `/api/ml-permissions/${kind}/${enc(id)}`);
const shape = (rows: Entry[]) => JSON.stringify(rows.map((r) => [r.principal_kind, r.principal_id, r.level]).sort());

function Heading({ children, hint }: { children: ReactNode; hint?: ReactNode }) {
  return <div><h3 className="font-semibold">{children}</h3>{hint && <p className="mt-0.5 text-[var(--muted)]">{hint}</p>}</div>;
}

/** The one place to see and change who may do what with an object: access entries, access inherited from containers, deny rules, and who ends up with access and why. */
export function ObjectAccessDialog(props: ObjectAccessDialogProps) {
  if (!props.open) return null;
  return <Body {...props} />;
}

/** A button that opens the dialog, for tabs and settings pages that show access inline. */
export function ObjectAccessButton({ label = "Manage access", ...rest }: Omit<ObjectAccessDialogProps, "open" | "onClose"> & { label?: string }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button icon={<ShieldCheck />} onClick={() => setOpen(true)}>{label}</Button>
      <ObjectAccessDialog {...rest} open={open} onClose={() => setOpen(false)} />
    </>
  );
}

function Body({ kind, objectId, title, onClose, onChanged, canEdit = true, link, extra, footerExtra }: ObjectAccessDialogProps) {
  const registry = useRegistry();
  const perms = useFetch<Perms>(aclPath(kind, objectId));
  const rules = useFetch<{ rules: Rule[] }>(`/api/policies/models/rules?kind=${kind}&object=${enc(objectId)}`);
  const isAdmin = useIsAdmin();
  const [edits, setEdits] = useState<Entry[] | null>(null);
  const [version, setVersion] = useState(0);
  const [saving, setSaving] = useState(false);
  const inflight = useRef(false); // a fast double click must not save twice

  const info = registry.data?.object_kinds.find((k) => k.kind === kind);
  const levels = info?.levels ?? perms.data?.levels ?? [];
  const label = info ? info.label.split(" ").map((w) => (w.length > 1 && w === w.toUpperCase() ? w : w.toLowerCase())).join(" ") : "object";
  const draft = edits ?? perms.data?.entries ?? null;
  const dirty = draft !== null && perms.data !== null && shape(draft) !== shape(perms.data.entries);
  const [pickLevel, setPickLevel] = useState("");
  const addLevel = levels.includes(pickLevel) ? pickLevel : levels[0] ?? "";
  const isItem = ITEM_KINDS.includes(kind);
  const governed = info?.follows_setting ?? false; // the workspace setting decides what an unshared object means
  const visibility = useFetch<{ mode: "private" | "open" }>(governed ? "/api/workspace/visibility" : null);
  const privateMode = visibility.data ? visibility.data.mode === "private" : null;
  const shareAll = draft?.some((d) => d.principal_kind === "all") ?? false;
  const folderNote = kind === "folder" ? " A folder's list reaches everything inside it." : "";
  const sharedLevel = info?.shared ? levelLabel(info.shared).toLowerCase() : "";
  const itemNote = (privateMode
    ? shareAll ? `Everyone in the workspace can open this ${label}.` : `This ${isItem ? "item" : label} is private. Only you, admins and the people below can use it.`
    : isItem ? `Everyone whose role allows it can open this ${label} until someone is listed; listing anyone restricts it to the people below and admins.`
    : `Until someone is listed, everyone whose role allows it holds "${levelLabel(info?.shared ?? "", kind)}" on this ${label} and no more; listing anyone restricts it to the people below and admins.`) + folderNote;

  const containers = useMemo(() => {
    const byKey = new Map<string, Container>();
    for (const e of perms.data?.inherited ?? []) {
      const c = byKey.get(`${e.kind}:${e.object}`) ?? { kind: e.kind, id: e.object, entries: [] };
      c.entries.push(e);
      byKey.set(`${e.kind}:${e.object}`, c);
    }
    return [...byKey.values()];
  }, [perms.data]);
  const sharedNote = kind === "folder" && objectId === "shared" ? "Everyone in the workspace has full permission on the Shared folder and on everything filed in it."
    : containers.some((c) => c.kind === "folder" && c.id === "shared") ? `Everyone in the workspace already has full permission on this ${label} through the Shared folder.` : null;
  const folderIds = containers.filter((c) => c.kind === "folder").map((c) => c.id);
  // Folders are filed under an opaque id: look up the path people know them by (the id is shown when it cannot be read).
  const folderPaths = useAsync(folderIds.length ? folderIds.join("|") : null, async () =>
    Object.fromEntries(await Promise.all(folderIds.map(async (id) => [id, await api<{ path: string }>(`/api/workspace/items/folder/${enc(id)}`, { quiet: true }).then((f) => f.path, () => id)] as const))));

  async function save() {
    if (inflight.current || draft === null) return;
    inflight.current = true;
    setSaving(true);
    try {
      await api(aclPath(kind, objectId), { method: "PUT", body: JSON.stringify({ entries: draft.map(({ principal_kind, principal_id, level }) => ({ principal_kind, principal_id, level })) }) });
      toast.success("Access saved", { description: title });
      setEdits(null);
      perms.reload();
      setVersion((v) => v + 1);
      onChanged?.();
    } catch (e) {
      toast.error(e);
    } finally {
      inflight.current = false;
      setSaving(false);
    }
  }

  const footer = (
    <>
      {link && <Button className="mr-auto" icon={<Link2 />} onClick={() => void copyText(link, "Link")}>Copy link</Button>}
      {footerExtra}
      {dirty && canEdit
        ? <><Button onClick={() => setEdits(null)} disabled={saving}>Discard changes</Button><Button variant="primary" loading={saving} onClick={() => void save()}>Save access</Button></>
        : <Button variant={link ? "default" : "primary"} onClick={onClose}>Done</Button>}
    </>
  );

  return (
    <Dialog title={`Access: ${title}`} width={780} onClose={onClose} dismissOnBackdrop={!dirty} footer={footer}
      description={<>Choose who can use this {label}. Roles decide what a person can do in the workspace; the levels below decide which {label}s they can do it on.{governed ? "" : info && !info.shared
        ? " It is closed: only the people added below and administrators can use it."
        : ` With nobody listed it is open to everyone whose role allows it, up to ${sharedLevel || "the strongest level"}; more needs a grant. Listing anyone restricts it to the people listed and administrators.`}</>}>
      <div className="flex flex-col gap-6 text-[13px]">
        {(perms.error || registry.error) && <ErrorBanner onRetry={() => { perms.reload(); registry.reload(); }}>{perms.error ?? registry.error}</ErrorBanner>}
        {info && !info.shared && (
          <div role="note" className="flex items-start gap-2.5 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2.5 text-[var(--warn)]">
            <ShieldOff size={16} className="mt-0.5 shrink-0" aria-hidden />
            <span>This kind is closed by default: until someone is added below, only its owner and workspace administrators can use it.</span>
          </div>
        )}
        {governed && privateMode !== null && (
          <div role="note" className="flex items-start gap-2.5 rounded-lg border border-[var(--accent-line)] bg-[var(--info-bg)] px-3 py-2.5 text-[var(--accent-text)]">
            <ShieldCheck size={16} className="mt-0.5 shrink-0" aria-hidden />
            <span>{sharedNote ?? itemNote}</span>
          </div>
        )}
        {!governed && info?.shared && perms.data?.restricted && (
          <div role="note" className="flex items-start gap-2.5 rounded-lg border border-[var(--accent-line)] bg-[var(--info-bg)] px-3 py-2.5 text-[var(--accent-text)]">
            <ShieldCheck size={16} className="mt-0.5 shrink-0" aria-hidden />
            <span>This {label} is restricted: only the people and groups listed here or inherited below, and workspace administrators, can use it.</span>
          </div>
        )}

        <section aria-label="People and groups with access" className="flex flex-col gap-3">
          <Heading>People and groups</Heading>
          {!perms.data || draft === null ? (
            !perms.error && <div role="status" aria-label="Loading access" className="flex flex-col gap-2"><Skeleton className="h-8 w-full" /><Skeleton className="h-8 w-full" /></div>
          ) : (
            <>
              {canEdit && (
                <div className="flex flex-col gap-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <div className="min-w-[200px] flex-1">
                      <AclPrincipalPicker label="Add users or groups" placeholder="Type to add users or groups"
                        exclude={new Set(draft.map(principalKey))} onPick={(p) => setEdits([...draft, { ...p, level: addLevel }])} />
                    </div>
                    <Select aria-label="Level for new people" className="w-[210px] max-w-full" value={addLevel} onChange={setPickLevel} options={levels.map((l) => ({ value: l, label: levelLabel(l, kind), description: levelInfo(l, kind) }))} />
                    {isItem && !draft.some((d) => d.principal_kind === "all") && (
                      <Button icon={<Globe />} onClick={() => setEdits([...draft, { principal_kind: "all", principal_id: EVERYONE.id, name: EVERYONE.name, detail: EVERYONE.detail, level: addLevel }])}>Everyone in the workspace</Button>
                    )}
                  </div>
                  <p className="text-[var(--muted)]">{levelLabel(addLevel, kind)}: {levelInfo(addLevel, kind)} Each level includes the ones before it.</p>
                </div>
              )}
              <ul className="flex flex-col gap-2.5">
                {perms.data.owner && (
                  <li className="flex items-center justify-between gap-3">
                    <PrincipalName name={perms.data.owner} /><Badge tone="info">{kind === "job" ? "Is owner" : "Owner"}</Badge>
                  </li>
                )}
                {draft.map((e) => (
                  <li key={principalKey(e)} className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5">
                    <span className="min-w-0 max-w-full"><PrincipalName name={e.principal_kind === "all" ? EVERYONE.name : e.name} group={e.principal_kind === "group"} everyone={e.principal_kind === "all"} />{e.principal_kind === "all" && <span className="block text-[var(--muted)]">{EVERYONE.detail}</span>}</span>
                    <span className="flex items-center gap-1">
                      <Select aria-label={`Level for ${e.name}`} className="w-[210px]" value={e.level} disabled={!canEdit} options={levels.map((l) => ({ value: l, label: levelLabel(l, kind), description: levelInfo(l, kind) }))}
                        onChange={(level) => setEdits(draft.map((d) => (d === e ? { ...d, level } : d)))} />
                      {canEdit && <IconButton label={`Remove ${e.name}`} icon={<X />} onClick={() => setEdits(draft.filter((d) => d !== e))} />}
                    </span>
                  </li>
                ))}
                <li className="flex items-center justify-between gap-3 text-[var(--muted)]">
                  <span>Workspace administrators</span><Badge>Always full access</Badge>
                </li>
              </ul>
              {draft.length === 0 && (
                <p className="text-[var(--muted)]">
                  {governed && privateMode
                    ? `Nobody has been given access, so only the creator and administrators can open this ${label}.`
                    : info && !info.shared
                    ? `Nobody has been given access, so only the owner and administrators can use this ${label}.`
                    : containers.length > 0
                      ? `Nobody is listed here, but the access inherited below restricts this ${label} to the people it lists and administrators.`
                      : `Nobody has been given access, so every signed-in person whose role allows it ${isItem ? "can use" : `holds "${levelLabel(info?.shared ?? "", kind)}" on`} this ${label}${isItem ? "" : ", and no more"}. Adding someone restricts it to the people listed here.`}
                </p>
              )}
            </>
          )}
          {extra}
        </section>

        <Inheritance containers={containers} names={folderPaths.data ?? {}} label={label} />

        <DenyRules kind={kind} objectId={objectId} levels={levels} label={label} rules={rules} isAdmin={isAdmin === true}
          onChanged={() => { rules.reload(); setVersion((v) => v + 1); onChanged?.(); }} />

        {levels.length > 0 && <WhoHasAccess kind={kind} objectId={objectId} levels={levels} version={version} />}
      </div>
    </Dialog>
  );
}

function Inheritance({ containers, names, label }: { containers: Container[]; names: Record<string, string>; label: string }) {
  if (containers.length === 0) return null;
  return (
    <section aria-label="Inherited access" className="flex flex-col gap-3">
      <Heading hint={`This ${label} sits inside the containers below. Whatever they grant also applies here; change it on the container.`}>Inherited access</Heading>
      {containers.map((c) => (
        <div key={`${c.kind}:${c.id}`} className="rounded-lg border border-[var(--line)]">
          <div className="border-b border-[var(--divider)] px-3 py-1.5 font-medium">From {c.kind} <span className="mono text-[12px] text-[var(--muted)]">{names[c.id] ?? c.id}</span></div>
          <ul className="divide-y divide-[var(--divider)]">{c.entries.map((e) => (
            <li key={principalKey(e)} className="flex items-center justify-between gap-3 px-3 py-1.5">
              <PrincipalName name={e.name} group={e.principal_kind === "group"} /><Badge>{levelLabel(e.level)}</Badge>
            </li>
          ))}</ul>
        </div>
      ))}
    </section>
  );
}

function DenyRules({ kind, objectId, levels, label, rules, isAdmin, onChanged }:
  { kind: string; objectId: string; levels: string[]; label: string; rules: { data: { rules: Rule[] } | null; error: string | null }; isAdmin: boolean; onChanged: () => void }) {
  const [level, setLevel] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const denies = (rules.data?.rules ?? []).filter((r) => r.effect === "deny");
  const floor = levels.includes(level) ? level : levels[0] ?? "";

  async function add(p: AclPrincipal) {
    setBusy(true);
    try {
      await api("/api/policies/models/rules", { method: "POST", body: JSON.stringify({ kind, object: objectId, principal: { kind: p.principal_kind, id: p.principal_id }, level: floor, effect: "deny", note: note.trim() }) });
      toast.success("Deny rule added", { description: p.name });
      setNote("");
      onChanged();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }

  async function remove(r: Rule) {
    setBusy(true);
    try {
      await api(`/api/policies/models/rules/${r.id}`, { method: "DELETE" });
      toast.success("Deny rule removed", { description: r.principal_name });
      onChanged();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-label="Deny rules" className="flex flex-col gap-3">
      <Heading hint="A deny rule beats everything: access entries, inherited access, group membership and roles. Workspace administrators are exempt. Denying a level also denies every stronger level.">Deny rules</Heading>
      {rules.error && <ErrorBanner>{rules.error}</ErrorBanner>}
      {isAdmin && (
        <div className="flex flex-col gap-2">
          <div className="flex items-center gap-2">
            <AclPrincipalPicker label="Deny a user or group" placeholder="Type to deny a user or group" exclude={new Set()} onPick={(p) => void add(p)} />
            <Select aria-label="Deny from level" className="w-[210px]" value={floor} onChange={setLevel} options={levels.map((l) => ({ value: l, label: `From ${levelLabel(l, kind).toLowerCase()}` }))} />
          </div>
          <Input aria-label="Reason for the deny rule" placeholder="Reason (optional)" value={note} onChange={(e) => setNote(e.target.value)} wrapperClassName="w-full" disabled={busy} />
          <p className="text-[var(--muted)]">Picking someone adds the rule immediately.</p>
        </div>
      )}
      {denies.length === 0
        ? <p className="text-[var(--muted)]">No one is denied access to this {label}.</p>
        : (
          <ul className="flex flex-col gap-2">
            {denies.map((r) => (
              <li key={r.id} className="flex items-center justify-between gap-3">
                <span className="flex min-w-0 flex-col">
                  <PrincipalName name={r.principal_name} group={r.principal_kind === "group"} />
                  {(r.note || r.object === "*") && <span className="truncate text-[12px] text-[var(--muted)]">{r.object === "*" ? `Applies to every ${kind}. ` : ""}{r.note}</span>}
                </span>
                <span className="flex items-center gap-1">
                  <Badge tone="err">Denied from {levelLabel(r.level, kind).toLowerCase()}</Badge>
                  {isAdmin && <IconButton label={`Remove deny rule for ${r.principal_name}`} icon={<X />} disabled={busy} onClick={() => void remove(r)} />}
                </span>
              </li>
            ))}
          </ul>
        )}
      {!isAdmin && <p className="text-[var(--muted)]">Only workspace administrators change deny rules.</p>}
    </section>
  );
}
