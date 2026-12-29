// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Bot, Eye, KeyRound, ShieldEllipsis, Trash2, User, Users } from "lucide-react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useMemo, useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, toast } from "@/components/shell";
import { RoleBadge } from "@/components/rbac/RoleBadge";
import { RolePicker } from "@/components/rbac/RolePicker";
import { useAssignments, useCanManageIdentity } from "@/components/rbac/useRbac";
import { effectiveHref } from "@/components/rbac/EffectivePage";
import { COPY, IDENTITY_TRAIL, type Kind } from "./PrincipalsPage";
import { EditableValue, Page, Section, SectionSkeleton, SettingRow } from "./SettingsShell";
import { EntitlementsSection } from "./EntitlementsSection";
import { SecretsSection } from "./SecretsSection";
import { TokenManager } from "./tokens/TokenManager";
import type { Principal } from "./types";
import { Check, ConfirmDialog, ErrorBanner, NoDirectoryAccess, useCanReadDirectory, useFetch, useIsAdmin } from "./ui";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";

/** The roles a person holds in every workspace (account scope, assigned by hand), edited with the role picker. */
function DefaultRoles({ principal, disabled, onSave }: { principal: Principal; disabled: boolean; onSave: (ids: string[]) => Promise<void> }) {
  const held = useAssignments({ principal_id: principal.id, scope_type: "account" });
  const initial = useMemo(() => (held.data ?? []).filter((a) => a.effect === "allow" && (a.source === "manual" || a.source === "migrated")).map((a) => a.role_id), [held.data]);
  const [roles, setRoles] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);
  const value = roles ?? initial;
  const dirty = roles !== null && (roles.length !== initial.length || roles.some((r) => !initial.includes(r)));
  if (held.error) return <div className="py-4 text-[var(--muted)]">Only administrators can see and change default roles.</div>;
  if (!held.data) return <SectionSkeleton rows={1} inside />;
  async function save() {
    setBusy(true);
    try { await onSave(value); setRoles(null); held.reload(); } catch { /* toasted by the api helper */ } finally { setBusy(false); }
  }
  return (
    <div className="space-y-3 py-4">
      <RolePicker multiple scope="account" value={value} onChange={setRoles} disabled={disabled} />
      {!disabled && <div className="flex justify-end gap-2"><Button disabled={!dirty} onClick={() => setRoles(null)}>Discard</Button><Button variant="primary" loading={busy} disabled={!dirty} onClick={() => void save()}>Save roles</Button></div>}
    </div>
  );
}

function TokensSection({ principal }: { principal: Principal }) {
  const me = useFetch<Principal>("/api/settings/whoami");
  return (
    <Section title="Access tokens" icon={<KeyRound />} hue="amber" bare>
      <TokenManager listPath={`/api/settings/tokens?principal_id=${principal.id}`} basePath="/api/settings/tokens" me={me.data} owners={[principal]}
        createBlocked={principal.active ? undefined : "This principal is inactive."}
        intro={<span className="text-[13px] text-[var(--muted)]">Tokens authenticate API requests as this {principal.kind === "user" ? "user" : "service principal"}.</span>} />
    </Section>
  );
}

export default function PrincipalDetail({ kind }: { kind: Kind }) {
  const c = COPY[kind];
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const person = useFetch<Principal>(`/api/settings/${c.path}/${id}`);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const [sharing, setSharing] = useState(false);
  const isAdmin = useIsAdmin() ?? false;
  const canManage = useCanManageIdentity() ?? false;
  const canRead = useCanReadDirectory();
  const p = person.data;

  async function patch(body: Record<string, unknown>, message: string) {
    await api(`/api/settings/${c.path}/${id}`, { method: "PATCH", body: JSON.stringify(body) });
    toast.success(message);
    person.reload();
  }

  const trail = [...IDENTITY_TRAIL, { label: c.title, href: `/settings/workspace/identity-and-access/${c.path}` }];
  return (
    <Page narrow trail={trail} title={p ? p.display_name || p.username : c.detail} icon={kind === "user" ? <User /> : <Bot />} iconHue={kind === "user" ? "blue" : "cyan"}
      description={p ? <span className="inline-flex items-center gap-2">{p.username}<Badge tone={p.active ? "ok" : "neutral"} dot>{p.active ? "Active" : "Inactive"}</Badge></span> : c.detail}>
      {person.error && (canRead === false ? <NoDirectoryAccess what={c.title.toLowerCase()} /> : <ErrorBanner>{person.error}</ErrorBanner>)}
      {!p && !person.error && <SectionSkeleton rows={4} />}
      {p && (
        <>
          <Section title="Details">
            <SettingRow title={c.idColumn}><span className="break-all">{p.username}</span></SettingRow>
            {kind === "service_principal" && <SettingRow title="Principal ID" description="The client ID that OAuth uses is under OAuth secrets."><span className="mono text-[12px]">{p.id}</span></SettingRow>}
            <SettingRow title="Display name">
              <EditableValue label="display name" readOnly={!isAdmin} value={p.display_name} empty="Not set" onSave={(v) => patch({ display_name: v }, "Display name saved")} />
            </SettingRow>
            <SettingRow title="Groups">
              <span className="flex flex-wrap justify-end gap-1.5">
                {p.groups.length === 0 && <span className="text-[var(--muted)]">None</span>}
                {p.groups.map((g) => (
                  <Link key={g.id} href={`/settings/workspace/identity-and-access/groups/${g.id}`} className="rounded-md"><Badge tone="violet" className="hover:brightness-125">{g.name}</Badge></Link>
                ))}
              </span>
            </SettingRow>
            <SettingRow title="Status" description={p.active ? "Can sign in and use the API." : "Cannot sign in or use the API."}>
              <Check checked={p.active} disabled={!isAdmin} onChange={(v) => { patch({ active: v }, `${p.username} ${v ? "activated" : "deactivated"}`).catch((e) => toast.error(e)); }}>Active</Check>
            </SettingRow>
          </Section>
          <Section title="Default roles" icon={<ShieldEllipsis />} hue="amber" description="Held in every workspace. Give a role in one workspace only, or deny one, on the Assignments page.">
            <DefaultRoles principal={p} disabled={!isAdmin} onSave={(ids) => patch({ roles: ids }, "Default roles updated")} />
          </Section>
          <EntitlementsSection path={c.path} id={p.id} held={p.entitlements} canEdit={canManage} onSaved={person.reload} subject={p.display_name || p.username} />
          <Section title="Effective access" description={`What this ${c.noun} can do in the current workspace: roles from account scope, the workspace and groups, minus denies.`}
            actions={<Button icon={<Eye />} href={effectiveHref(p.id)}>View effective access</Button>}>
            <div className="space-y-3 py-4">
              <div className="flex flex-wrap gap-1.5">
                {p.roles.length === 0 && <span className="text-[var(--muted)]">No roles in this workspace</span>}
                {p.roles.map((r) => <RoleBadge key={r.id} linked role={r} />)}
              </div>
              <div className="flex flex-wrap gap-1.5">
                {(p.permissions ?? []).length === 0 && <span className="text-[var(--muted)]">No permissions</span>}
                {(p.permissions ?? []).map((x) => <Badge key={x}>{x}</Badge>)}
              </div>
            </div>
          </Section>
          {kind === "service_principal" && isAdmin && (
            <Section title="Who can run jobs as this" icon={<Users />} hue="cyan">
              <SettingRow title="Run jobs as this service principal" description="People and groups with Can use can choose it as the Run as of a job, so that job's runs execute with this identity. Administrators always can.">
                <Button icon={<Users />} onClick={() => setSharing(true)}>Who can run jobs as this</Button>
              </SettingRow>
            </Section>
          )}
          {kind === "service_principal" && <TokensSection principal={p} />}
          {kind === "service_principal" && isAdmin && <SecretsSection principalId={p.id} active={p.active} />}
          {isAdmin && <Section title="Danger zone">
            <SettingRow title={`Remove ${c.noun}`} description={c.removeEffect}>
              <Button variant="danger" icon={<Trash2 />} onClick={() => setConfirmRemove(true)}>Remove {c.noun}</Button>
            </SettingRow>
          </Section>}
          {sharing && <ObjectAccessDialog open kind="service-principal" objectId={p.id} title={p.display_name || p.username} onClose={() => setSharing(false)} />}
          {confirmRemove && (
            <ConfirmDialog title={`Remove ${c.noun}`} confirmLabel="Remove" danger onClose={() => setConfirmRemove(false)}
              body={<>Remove <b>{p.username}</b>? {c.removeEffect}</>}
              onConfirm={async () => { await api(`/api/settings/${c.path}/${id}`, { method: "DELETE" }); toast.success(`${p.username} removed`); router.push(`/settings/workspace/identity-and-access/${c.path}`); }} />
          )}
        </>
      )}
    </Page>
  );
}
