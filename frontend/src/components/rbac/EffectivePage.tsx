// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Eye, Crown } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useState } from "react";
import { Badge, Button, EmptyState, Select, Skeleton, Table, Tabs, type Column } from "@/components/shell";
import { IDENTITY_TRAIL } from "@/components/admin/PrincipalsPage";
import { Page } from "@/components/admin/SettingsShell";
import { ErrorBanner, Field } from "@/components/admin/ui";
import { viaText } from "@/components/admin/EntitlementsSection";
import { ExplainPanel } from "./ExplainPanel";
import { KindIcon, KIND_TEXT, PrincipalPicker } from "./PrincipalPicker";
import { ObjectPicker } from "./ObjectPicker";
import { RoleBadge } from "./RoleBadge";
import { RiskBadge } from "./RiskBadge";
import type { EffectivePrincipal, ObjectHolder, RbacPermission } from "./types";
import { relativeTime, scopeLabel } from "./time";
import { rbacApi, useAsync, useRegistry } from "./useRbac";

type Tab = "person" | "object";

const BASE = "/settings/workspace/identity-and-access/effective";

/** Link target for a person's effective access (used from the user and service principal pages). */
export const effectiveHref = (principalId: string, workspace?: string) =>
  `${BASE}?${new URLSearchParams({ principal: principalId, ...(workspace ? { workspace } : {}) })}`;

function PersonResult({ data, permissions, workspaces, onWhy }: { data: EffectivePrincipal; permissions: RbacPermission[]; workspaces: { slug: string; name: string }[]; onWhy: (perm: string) => void }) {
  const byKey = new Map(permissions.map((p) => [p.key, p]));
  const rows = [...data.permissions].sort();
  const columns: Column<string>[] = [
    { key: "perm", header: "Permission", width: "32%", cell: (k) => <span title={byKey.get(k)?.description}><span className="font-medium">{byKey.get(k)?.label ?? k}</span> <span className="mono text-[12px] text-[var(--muted)]">{k}</span></span> },
    { key: "risk", header: "Risk", width: "120px", cell: (k) => (byKey.get(k) ? <RiskBadge risk={byKey.get(k)!.risk} short /> : null) },
    { key: "from", header: "Comes from", className: "whitespace-normal!", cell: (k) => (data.owner
      ? <Badge tone="warn" icon={<Crown aria-hidden />}>Workspace owner</Badge>
      : <span className="flex flex-wrap gap-1">{(data.sources[k] ?? []).map((s, i) => (
          <Badge key={i} tone="info">{s.role}, {s.scope_type === "account" ? "account" : s.scope_id}{s.via.length ? `, via ${s.via.join(" > ")}` : ""}{s.expires_at ? `, expires ${relativeTime(s.expires_at)}` : ""}</Badge>
        ))}</span>) },
    { key: "why", header: <span className="sr-only">Why</span>, width: "100px", align: "right", cell: (k) => <Button size="sm" variant="ghost" aria-label={`Why ${k}`} onClick={() => onWhy(k)}>Why?</Button> },
  ];
  const assignColumns: Column<EffectivePrincipal["assignments"][number]>[] = [
    { key: "role", header: "Role", width: "26%", cell: (a) => <span className="inline-flex gap-1.5"><RoleBadge linked role={{ id: a.role_id, name: a.role }} />{a.effect === "deny" && <Badge tone="err">Deny</Badge>}</span> },
    { key: "holder", header: "Held by", width: "24%", cell: (a) => (a.via.length ? `Through ${a.via.join(" > ")}` : "Directly") },
    { key: "scope", header: "Scope", cell: (a) => scopeLabel(a.scope_type, a.scope_id, workspaces) },
    { key: "exp", header: "Expires", width: "140px", cell: (a) => (a.expires_at ? relativeTime(a.expires_at) : <span className="text-[var(--muted)]">Never</span>) },
  ];
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-2">
        <KindIcon kind={data.principal.kind} size={16} />
        <span className="text-[15px] font-semibold">{data.principal.display_name || data.principal.username}</span>
        <Badge>{KIND_TEXT[data.principal.kind]}</Badge>
        {data.owner && <Badge tone="warn" icon={<Crown aria-hidden />}>Workspace owner: full access, cannot be denied</Badge>}
        {!data.active && <Badge tone="err">Inactive</Badge>}
        <RiskBadge risk={data.risk} />
        <Link className="ml-auto text-[var(--accent-text)] hover:underline" href={`/settings/workspace/identity-and-access/${data.principal.kind === "user" ? "users" : "service-principals"}/${data.principal.id}`}>Open profile</Link>
      </div>
      <section aria-label="Roles, entitlements and groups" className="grid gap-4 md:grid-cols-3">
        <div className="rounded-lg border border-[var(--line)] bg-[var(--panel)] p-3">
          <h3 className="mb-2 font-semibold">Roles here</h3>
          <div className="flex flex-wrap gap-1.5">{data.roles.length === 0 ? <span className="text-[var(--muted)]">No roles in this workspace</span> : data.roles.map((r) => <RoleBadge key={r.id} linked role={r} />)}</div>
        </div>
        <div className="rounded-lg border border-[var(--line)] bg-[var(--panel)] p-3">
          <h3 className="mb-2 font-semibold">Entitlements here</h3>
          <div className="flex flex-col gap-2">{data.entitlements.length === 0 ? <span className="text-[var(--muted)]">No entitlements</span> : data.entitlements.map((e) => (
            <div key={e.name} className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
              <Badge tone="info">{e.label}</Badge>
              <span className="text-[12px] text-[var(--muted)]">{e.inherited ? `Through ${viaText(e)}${e.direct ? " and granted directly" : ""}` : "Granted directly"}</span>
            </div>
          ))}</div>
        </div>
        <div className="rounded-lg border border-[var(--line)] bg-[var(--panel)] p-3">
          <h3 className="mb-2 font-semibold">Groups</h3>
          <div className="flex flex-wrap gap-1.5">{data.groups.length === 0 ? <span className="text-[var(--muted)]">Not in any group</span> : data.groups.map((g) => (
            <Link key={g.id} href={`/settings/workspace/identity-and-access/groups/${g.id}`}><Badge tone="violet">{g.name}{g.via.length > 1 ? ` (via ${g.via.slice(0, -1).join(" > ")})` : ""}</Badge></Link>
          ))}</div>
        </div>
      </section>
      {data.denied.length > 0 && (
        <section aria-label="Denied permissions" className="rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] p-3">
          <h3 className="mb-2 font-semibold text-[var(--err)]">Denied here</h3>
          <div className="flex flex-wrap gap-1.5">{data.denied.map((k) => <Badge key={k} tone="err">{byKey.get(k)?.label ?? k}</Badge>)}</div>
        </section>
      )}
      <section aria-label="Permissions">
        <h3 className="mb-2 font-semibold">Permissions <span className="tnum font-normal text-[var(--muted)]">{rows.length}</span></h3>
        <Table columns={columns} rows={rows} rowKey={(k) => k} density="dense" minWidth={760}
          empty={<EmptyState art="list" title="No permissions" description="This person holds no role that grants permissions in this workspace." />} />
      </section>
      <section aria-label="Assignments">
        <h3 className="mb-2 font-semibold">Assignments that apply</h3>
        <Table columns={assignColumns} rows={data.assignments} rowKey={(a) => a.id} density="dense" minWidth={700}
          empty={<EmptyState art="list" title="No assignments" description="Nothing is assigned directly or through a group." />} />
      </section>
    </div>
  );
}

function PersonTab({ principal, workspace, onPrincipal, onWorkspace }: { principal: string; workspace: string; onPrincipal: (id: string) => void; onWorkspace: (slug: string) => void }) {
  const registry = useRegistry();
  const ws = workspace || registry.data?.active_workspace || "";
  const [why, setWhy] = useState<string | undefined>();
  const result = useAsync(principal && ws ? `${principal}@${ws}` : null, () => rbacApi.effectivePrincipal(principal, ws));
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end gap-3">
        <Field label="Person" className="w-[320px]"><PrincipalPicker kinds={["user", "service_principal"]} label="Person" placeholder="Select a person or service principal" value={principal ? [principal] : []} onChange={(ids) => { onPrincipal(ids[0]); setWhy(undefined); }} /></Field>
        <Field label="Workspace" className="w-[220px]">
          <Select aria-label="Workspace" value={ws || null} onChange={onWorkspace} placeholder="Select a workspace" options={(registry.data?.workspaces ?? []).map((w) => ({ value: w.slug, label: w.name }))} />
        </Field>
      </div>
      {!principal && <EmptyState art="search" title="Choose a person" description="See every permission they hold in a workspace, where each comes from, and why." />}
      {result.error && <ErrorBanner onRetry={result.reload}>{result.error}</ErrorBanner>}
      {result.loading && <div role="status" aria-label="Loading" className="space-y-2"><Skeleton className="h-6 w-1/3" /><Skeleton className="h-32 w-full" /></div>}
      {result.data && registry.data && (
        <>
          <PersonResult data={result.data} permissions={registry.data.permissions} workspaces={registry.data.workspaces} onWhy={setWhy} />
          <ExplainPanel key={why ?? "none"} principalId={principal} workspace={ws} initialPermission={why} />
        </>
      )}
    </div>
  );
}

function ObjectTab({ workspace, onWorkspace }: { workspace: string; onWorkspace: (slug: string) => void }) {
  const registry = useRegistry();
  const ws = workspace || registry.data?.active_workspace || "";
  const [kind, setKind] = useState("");
  const [object, setObject] = useState("");
  const [level, setLevel] = useState("");
  const [asked, setAsked] = useState<{ kind: string; object: string; level: string; ws: string } | null>(null);
  const levels = registry.data?.object_kinds.find((k) => k.kind === kind)?.levels ?? [];
  const result = useAsync(asked ? `${asked.kind}|${asked.object}|${asked.level}|${asked.ws}` : null, () => rbacApi.effectiveObject(asked!.kind, asked!.object, asked!.level || undefined, asked!.ws));
  const columns: Column<ObjectHolder>[] = [
    { key: "who", header: "Who", width: "30%", cell: (p) => <span className="inline-flex items-center gap-2"><KindIcon kind={p.kind} /><span className="truncate" title={p.username}>{p.display_name || p.username}</span></span> },
    { key: "kind", header: "Type", width: "140px", cell: (p) => <Badge>{KIND_TEXT[p.kind]}</Badge> },
    { key: "reason", header: "Reason", className: "whitespace-normal!", cell: (p) => <>{p.reason}{p.evidence && <span className="block text-[var(--muted)]">{p.evidence}</span>}</> },
  ];
  return (
    <div className="space-y-6">
      <form className="flex flex-wrap items-end gap-3" onSubmit={(e) => { e.preventDefault(); if (kind && object.trim()) setAsked({ kind, object: object.trim(), level: level || levels[0], ws }); }}>
        <ObjectPicker kind={kind} onKind={(k) => { setKind(k); setLevel(""); }} object={object} onObject={setObject} level={level} onLevel={setLevel} levels={levels} />
        <Field label="Workspace" className="w-[200px]">
          <Select aria-label="Workspace" value={ws || null} onChange={onWorkspace} placeholder="Workspace" options={(registry.data?.workspaces ?? []).map((w) => ({ value: w.slug, label: w.name }))} />
        </Field>
        <Button type="submit" variant="primary" disabled={!kind || !object.trim()}>Show access</Button>
      </form>
      {!asked && <EmptyState art="search" title="Choose an object" description="Pick a kind and an object to see who can reach it, and why." />}
      {result.error && <ErrorBanner onRetry={result.reload}>{result.error}</ErrorBanner>}
      {result.loading && <div role="status" aria-label="Loading" className="space-y-2"><Skeleton className="h-6 w-1/3" /><Skeleton className="h-32 w-full" /></div>}
      {result.data && (
        <>
          <p className="text-[var(--muted)]">Container chain: <span className="text-[var(--text)]">{result.data.chain.map((c) => `${c.kind} ${c.id}`).join(" > ")}</span>{result.data.needed ? <> · needs <b>{result.data.needed}</b> or higher</> : null}</p>
          <Table columns={columns} rows={result.data.principals} rowKey={(p) => p.id} density="dense" minWidth={700}
            empty={<EmptyState art="list" title="Nobody has access" description="No person or service principal reaches this object at this level." />} />
        </>
      )}
    </div>
  );
}

export default function EffectivePage() {
  const params = useSearchParams();
  const router = useRouter();
  const path = usePathname();
  const [tab, setTab] = useState<Tab>(params.get("tab") === "object" ? "object" : "person");
  const principal = params.get("principal") ?? "";
  const workspace = params.get("workspace") ?? "";
  const set = useCallback((key: string, value: string) => {
    const next = new URLSearchParams(params.toString());
    if (value) next.set(key, value); else next.delete(key);
    router.replace(`${path}?${next}`, { scroll: false });
  }, [params, router, path]);

  return (
    <Page trail={IDENTITY_TRAIL} title="Effective access" icon={<Eye />} iconHue="cyan"
      description="What a person can really do, and who can reach an object. Combines roles from account scope and the workspace, group membership (nested groups included), denies, expiry and token caps. Workspace administrators bypass object access lists, and a deny rule beats every grant for everyone else.">
      <Tabs className="mb-5" value={tab} onChange={(t) => { setTab(t); set("tab", t === "object" ? "object" : ""); }} tabs={[{ value: "person", label: "By person" }, { value: "object", label: "By object" }]} />
      {tab === "person"
        ? <PersonTab principal={principal} workspace={workspace} onPrincipal={(id) => set("principal", id)} onWorkspace={(w) => set("workspace", w)} />
        : <ObjectTab workspace={workspace} onWorkspace={(w) => set("workspace", w)} />}
    </Page>
  );
}
