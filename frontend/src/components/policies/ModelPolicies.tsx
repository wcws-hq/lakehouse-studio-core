// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { Plus, Trash2, User, Users } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, Field, IconButton, Select, Table, TextArea, toast, type BadgeTone, type Column, type SelectOption } from "@/components/shell";
import { useSubmit } from "@/components/catalog/ui";
import { ConfirmDialog, ErrorBox, useFetch } from "@/components/ml/ui";

type PrincipalKind = "user" | "group";
type PrincipalOption = { id: string; name: string; detail?: string };
type Meta = { levels: Record<string, string[]>; principals: { users: PrincipalOption[]; groups: PrincipalOption[] } };
type Rule = {
  id: string; kind: string; object: string; principal_kind: PrincipalKind; principal_id: string; principal_name: string;
  level: string; effect: "allow" | "deny"; note: string; created_by: string; created_at: string;
};
type AclList = { entries: unknown[]; restricted: boolean };
type Verdict = { allowed: boolean; via: string; detail: string };

const ALL = "*";
const VIA_LABEL: Record<string, string> = {
  admin: "Workspace admin", acl: "Permission list", allow_rule: "Allow rule", deny_rule: "Deny rule", open: "Open object", none: "No grant",
};
const levelLabel = (l: string) => { const s = l.toLowerCase().replace(/_/g, " "); return s.charAt(0).toUpperCase() + s.slice(1); };
const when = (iso: string) => { const d = new Date(iso); return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" }); };
const principalValue = (k: PrincipalKind, id: string) => `${k}:${id}`;
const parsePrincipal = (v: string): { kind: PrincipalKind; id: string } | null => {
  const i = v.indexOf(":");
  return i < 0 ? null : { kind: v.slice(0, i) as PrincipalKind, id: v.slice(i + 1) };
};

function PrincipalLabel({ kind, name }: { kind: string; name: string }) {
  const Icon = kind === "group" ? Users : User;
  return <span className="inline-flex min-w-0 items-center gap-1.5"><Icon size={14} className="shrink-0 text-[var(--muted)]" /><span className="truncate" title={name}>{name}</span></span>;
}

function usePrincipalOptions(meta: Meta | null): SelectOption[] {
  return useMemo(() => {
    if (!meta) return [];
    return [
      ...meta.principals.users.map((u) => ({ value: principalValue("user", u.id), label: <PrincipalLabel kind="user" name={u.detail && u.detail !== u.name ? `${u.name} (${u.detail})` : u.name} /> })),
      ...meta.principals.groups.map((g) => ({ value: principalValue("group", g.id), label: <PrincipalLabel kind="group" name={g.name} /> })),
    ];
  }, [meta]);
}

function AddRuleDialog({ kind, object, meta, onClose, onAdded }: { kind: string; object: string; meta: Meta; onClose: () => void; onAdded: () => void }) {
  const levels = meta.levels[kind] ?? [];
  const options = usePrincipalOptions(meta);
  const [effect, setEffect] = useState<"allow" | "deny">("deny");
  const [principal, setPrincipal] = useState("");
  const [level, setLevel] = useState(levels[0] ?? "");
  const [scope, setScope] = useState<"this" | "all">("this");
  const [note, setNote] = useState("");

  const { busy, submit } = useSubmit(async () => {
    const ref = parsePrincipal(principal);
    if (!ref) throw new Error("Pick a user or group.");
    await api("/api/policies/models/rules", {
      method: "POST",
      body: JSON.stringify({ kind, object: scope === "all" ? ALL : object, principal: ref, level, effect, note }),
    });
    toast.success("Access rule added");
    onAdded();
  });

  return (
    <Dialog title="Add access rule" onClose={() => { if (!busy) onClose(); }} width={520}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" onClick={submit} loading={busy} disabled={!principal || !level}>Add rule</Button></>}>
      <div className="space-y-4">
        <Field label="Effect" hint={effect === "allow"
          ? "Allow grants the level, and the levels below it, like an entry in the permission list."
          : "Deny removes the level and everything stronger, even if a permission list entry or a group grants it. Workspace admins are never affected."}>
          <Select aria-label="Effect" value={effect} onChange={setEffect} options={[{ value: "allow", label: "Allow" }, { value: "deny", label: "Deny" }]} />
        </Field>
        <Field label="User or group" hint="Rules apply to users and groups, not to roles.">
          <Select aria-label="User or group" value={principal} onChange={setPrincipal} options={options} placeholder="Select a user or group" />
        </Field>
        <Field label="Level">
          <Select aria-label="Level" value={level} onChange={setLevel} options={levels.map((l) => ({ value: l, label: levelLabel(l) }))} />
        </Field>
        <Field label="Scope">
          <Select aria-label="Scope" value={scope} onChange={setScope}
            options={[{ value: "this", label: "This object only" }, { value: "all", label: "All objects of this kind" }]} />
        </Field>
        <Field label="Note (optional)">
          <TextArea aria-label="Note" value={note} onChange={(e) => setNote(e.target.value)} rows={2} placeholder="Why this rule exists" />
        </Field>
      </div>
    </Dialog>
  );
}

function CheckAccess({ kind, object, meta, ruleVersion }: { kind: string; object: string; meta: Meta; ruleVersion: number }) {
  const levels = meta.levels[kind] ?? [];
  const options = usePrincipalOptions(meta);
  const [principal, setPrincipal] = useState("");
  const [level, setLevel] = useState(levels[0] ?? "");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ key: string; level: string; verdicts: Record<string, Verdict | string> } | null>(null);
  const key = `${principal}|${level}|${ruleVersion}`;
  const current = result && result.key === key ? result : null;

  const run = async () => {
    const ref = parsePrincipal(principal);
    if (!ref) return;
    setBusy(true);
    const ask = (l: string) => api<Verdict>("/api/policies/models/check", {
      method: "POST", body: JSON.stringify({ kind, object, principal: ref, level: l }), quiet: true,
    });
    const settled = await Promise.allSettled(levels.map(ask));
    const verdicts: Record<string, Verdict | string> = {};
    levels.forEach((l, i) => { const s = settled[i]; verdicts[l] = s.status === "fulfilled" ? s.value : (s.reason as Error).message; });
    if (typeof verdicts[level] === "string") toast.error(verdicts[level] as string);
    setResult({ key, level, verdicts });
    setBusy(false);
  };

  const headline = current ? current.verdicts[current.level] : null;
  const tone = (v: Verdict): BadgeTone => (v.allowed ? "ok" : "err");

  return (
    <section aria-labelledby="check-access-title" className="rounded-lg border border-[var(--divider)] p-4">
      <h3 id="check-access-title" className="text-[14px] font-semibold">Check access</h3>
      <p className="mt-1 text-[var(--muted)]">See what a user or group gets on this object, and which entry or rule decides it.</p>
      <div className="mt-3 flex flex-wrap items-end gap-3">
        <Field label="User or group" className="w-[280px]">
          <Select aria-label="User or group to check" value={principal} onChange={setPrincipal} options={options} placeholder="Select a user or group" />
        </Field>
        <Field label="Level" className="w-[240px]">
          <Select aria-label="Level to check" value={level} onChange={setLevel} options={levels.map((l) => ({ value: l, label: levelLabel(l) }))} />
        </Field>
        <Button variant="primary" onClick={run} loading={busy} disabled={!principal || !level}>Check access</Button>
      </div>
      {current && headline && typeof headline !== "string" && (
        <div className="mt-4 space-y-3" aria-live="polite">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone={tone(headline)}>{headline.allowed ? "Allowed" : "Denied"}</Badge>
            <Badge>{VIA_LABEL[headline.via] ?? headline.via}</Badge>
            <span>{headline.detail}</span>
          </div>
          <div>
            <div className="mb-1 text-[12px] font-semibold uppercase text-[var(--muted)]">All levels</div>
            <table className="w-full max-w-[760px] table-fixed border-collapse text-[13px]">
              <thead>
                <tr>
                  <th scope="col" className="h-[32px] border-b border-[var(--divider)] p-2 text-left font-bold">Level</th>
                  <th scope="col" className="h-[32px] w-[110px] border-b border-[var(--divider)] p-2 text-left font-bold">Verdict</th>
                  <th scope="col" className="h-[32px] w-[160px] border-b border-[var(--divider)] p-2 text-left font-bold">Decided by</th>
                </tr>
              </thead>
              <tbody>
                {levels.map((l) => {
                  const v = current.verdicts[l];
                  return (
                    <tr key={l} className="border-b border-[var(--divider)]" title={typeof v === "string" ? v : v.detail}>
                      <td className="p-2">{levelLabel(l)}</td>
                      {typeof v === "string"
                        ? <td className="p-2 text-[var(--err)]" colSpan={2}>{v}</td>
                        : <>
                          <td className="p-2"><Badge tone={tone(v)}>{v.allowed ? "Allowed" : "Denied"}</Badge></td>
                          <td className="p-2">{VIA_LABEL[v.via] ?? v.via}</td>
                        </>}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </section>
  );
}

/**
 * How access to a model or endpoint is decided: the permission list (ACL) plus allow and deny rules.
 * Rules for `*` apply to every object of the same kind.
 */
export function ModelPolicies({ kind = "registered-model", object }: { kind?: string; object: string }) {
  const router = useRouter();
  const pathname = usePathname();
  const rulesPath = `/api/policies/models/rules?kind=${encodeURIComponent(kind)}&object=${encodeURIComponent(object)}`;
  const rules = useFetch<{ rules: Rule[] }>(rulesPath);
  const acl = useFetch<AclList>(`/api/ml-permissions/${kind}/${encodeURIComponent(object)}`);
  const meta = useFetch<Meta>("/api/policies/models/meta");
  const [adding, setAdding] = useState(false);
  const [deleting, setDeleting] = useState<Rule | null>(null);
  const [version, setVersion] = useState(0);

  const changed = () => { rules.reload(); setVersion((v) => v + 1); };
  const rows = rules.data?.rules ?? null;
  const aclCount = acl.data?.entries.length ?? null;
  const allowCount = rows?.filter((r) => r.effect === "allow").length ?? 0;
  const ready = rows !== null && aclCount !== null;
  const open = ready && aclCount === 0 && allowCount === 0;
  const openPermissions = () => router.replace(`${pathname}?tab=permissions`);

  const columns: Column<Rule>[] = [
    { key: "principal", header: "Principal", width: "18%", cell: (r) => <PrincipalLabel kind={r.principal_kind} name={r.principal_name} /> },
    { key: "effect", header: "Effect", width: "90px", cell: (r) => <Badge tone={r.effect === "deny" ? "err" : "ok"}>{r.effect === "deny" ? "Deny" : "Allow"}</Badge> },
    { key: "level", header: "Level", width: "17%", cell: (r) => levelLabel(r.level) },
    { key: "scope", header: "Applies to", width: "22%", cell: (r) => r.object === ALL ? <Badge tone="info">All objects of this kind</Badge> : "This object" },
    { key: "note", header: "Note", cell: (r) => <span title={r.note} className="text-[var(--muted)]">{r.note || "-"}</span> },
    { key: "created", header: "Created", width: "20%", cell: (r) => <span className="block leading-4" title={`${r.created_by}, ${when(r.created_at)}`}><span className="block truncate">{when(r.created_at)}</span><span className="block truncate text-[12px] text-[var(--muted)]">by {r.created_by}</span></span> },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "48px", align: "right", cell: (r) => (
      <IconButton label={`Delete rule for ${r.principal_name}`} icon={<Trash2 />} onClick={() => setDeleting(r)} />
    ) },
  ];

  return (
    <div className="mt-4 max-w-[1100px] space-y-5">
      <p className="text-[var(--muted)]">
        Access starts from the permission list. Rules add to it: an allow rule grants a level, and a deny rule removes it even when the list or a group grants it. Workspace admins are never affected.
      </p>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border border-[var(--divider)] px-4 py-3" aria-label="Access summary">
        {acl.error || rules.error ? <ErrorBox>{acl.error ?? rules.error}</ErrorBox> : !ready ? <span className="text-[var(--muted)]">Loading access summary...</span> : <>
          <Badge tone={open ? "warn" : "ok"} dot>{open ? "Open" : "Restricted"}</Badge>
          <span>{open ? "Any signed-in user can use this object." : "Only listed users and groups, and users with an allow rule, can use this object."}</span>
          <span className="text-[var(--muted)]">{aclCount} permission list {aclCount === 1 ? "entry" : "entries"}, {rows.length} {rows.length === 1 ? "rule" : "rules"}</span>
          <Button size="sm" className="ml-auto" onClick={openPermissions}>Edit permission list</Button>
        </>}
      </div>

      <section aria-labelledby="rules-title">
        <div className="mb-2 flex items-center justify-between">
          <h3 id="rules-title" className="text-[14px] font-semibold">Rules</h3>
          <Button variant="primary" icon={<Plus />} onClick={() => setAdding(true)} disabled={!meta.data}>Add rule</Button>
        </div>
        {meta.error && <div className="mb-2"><ErrorBox>{meta.error}</ErrorBox></div>}
        <Table columns={columns} rows={rows ?? []} rowKey={(r) => r.id} loading={rows === null && !rules.error} error={rules.error}
          empty={<div className="px-2 py-8 text-center text-[var(--muted)]">No rules yet. Access follows the permission list.</div>} />
      </section>

      {meta.data && <CheckAccess kind={kind} object={object} meta={meta.data} ruleVersion={version} />}

      {adding && meta.data && <AddRuleDialog kind={kind} object={object} meta={meta.data} onClose={() => setAdding(false)} onAdded={() => { setAdding(false); changed(); }} />}
      {deleting && (
        <ConfirmDialog title="Delete rule?" confirmLabel="Delete" onCancel={() => setDeleting(null)}
          message={`This removes the ${deleting.effect} rule for ${deleting.principal_name} at ${levelLabel(deleting.level)}${deleting.object === ALL ? ` on all objects of this kind` : ""}. Access is decided without it from now on.`}
          onConfirm={async () => { await api(`/api/policies/models/rules/${deleting.id}`, { method: "DELETE" }); toast.success("Access rule deleted"); setDeleting(null); changed(); }} />
      )}
    </div>
  );
}
