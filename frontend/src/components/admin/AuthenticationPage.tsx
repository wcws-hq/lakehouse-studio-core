// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { KeyRound, ShieldCheck, Network, Plug } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, Input, Table, toast, type Column } from "@/components/shell";
import { Page, Section, SectionSkeleton } from "./SettingsShell";
import { Check, CopyBlock, ErrorBanner, Field, Modal, Select, useFetch, useIsAdmin } from "./ui";
import { MappingEditor, fromRows, toRows, type Row } from "./MappingEditor";
import SamlConnections from "./SamlConnections";
import { LearnMore } from "@/components/help/LearnMore";

type Sso = {
  enabled: boolean; name: string; issuer: string; client_id: string; client_secret_set: boolean; scopes: string; groups_claim: string;
  default_role: string; role_mapping: Record<string, string>; group_mapping: Record<string, string>; allowed_domains: string[];
  auto_create: boolean; redirect_uri: string; roles: string[]; groups: string[];
};
type LocalUser = { id: string; username: string; display_name: string; active: boolean; has_password: boolean; mfa_enabled: boolean };
type Discovery = { ok: boolean; issuer: string; authorization_endpoint: string; token_endpoint: string; jwks_uri: string; supports_pkce: boolean };

function SsoForm({ initial, reload }: { initial: Sso; reload: () => void }) {
  const [enabled, setEnabled] = useState(initial.enabled);
  const [name, setName] = useState(initial.name);
  const [issuer, setIssuer] = useState(initial.issuer);
  const [clientId, setClientId] = useState(initial.client_id);
  const [secret, setSecret] = useState("");
  const [scopes, setScopes] = useState(initial.scopes);
  const [groupsClaim, setGroupsClaim] = useState(initial.groups_claim);
  const [defaultRole, setDefaultRole] = useState(initial.default_role);
  const [roleRows, setRoleRows] = useState<Row[]>(toRows(initial.role_mapping));
  const [groupRows, setGroupRows] = useState<Row[]>(toRows(initial.group_mapping));
  const [domains, setDomains] = useState(initial.allowed_domains.join(", "));
  const [autoCreate, setAutoCreate] = useState(initial.auto_create);
  const [busy, setBusy] = useState(false);

  async function save() {
    setBusy(true);
    try {
      await api<Sso>("/api/auth/sso", { method: "PUT", body: JSON.stringify({
        enabled, name: name.trim() || "Single sign-on", issuer: issuer.trim(), client_id: clientId.trim(), client_secret: secret || null, scopes: scopes.trim() || "openid email profile",
        groups_claim: groupsClaim.trim() || "groups", default_role: defaultRole, role_mapping: fromRows(roleRows), group_mapping: fromRows(groupRows),
        allowed_domains: domains.split(/[\s,]+/).filter(Boolean), auto_create: autoCreate,
      }) });
      setSecret("");
      toast.success("Single sign-on settings saved");
      reload();
    } catch (e) { toast.error(e); }
    setBusy(false);
  }

  async function test() {
    setBusy(true);
    try {
      const d = await api<Discovery>(`/api/auth/sso/test?issuer=${encodeURIComponent(issuer.trim())}`, { method: "POST" });
      const description = `Authorization endpoint: ${d.authorization_endpoint}`;
      if (d.supports_pkce) toast.success(`Reached ${d.issuer}`, { description });
      else toast.warning(`Reached ${d.issuer}, but it does not advertise PKCE S256`, { description });
    } catch (e) { toast.error(e); }
    setBusy(false);
  }

  return (
    <div className="space-y-5 py-5">
      <Check checked={enabled} onChange={setEnabled}>Enable single sign-on</Check>
      <Field label="Button label" hint="Shown on the sign-in page as Continue with this name."><Input value={name} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full max-w-md" /></Field>
      <Field label="Issuer URL" hint="Keycloak: https://host/realms/name. Google: https://accounts.google.com. Entra: https://login.microsoftonline.com/TENANT/v2.0. Okta: https://org.okta.com.">
        <Input value={issuer} placeholder="https://keycloak.example.com/realms/main" onChange={(e) => setIssuer(e.target.value)} wrapperClassName="w-full" />
      </Field>
      <div className="grid grid-cols-2 gap-4">
        <Field label="Client ID"><Input value={clientId} autoComplete="off" onChange={(e) => setClientId(e.target.value)} wrapperClassName="w-full" /></Field>
        <Field label="Client secret" hint={initial.client_secret_set ? "A secret is stored on the server. Leave empty to keep it." : "Stored on the server and never shown again."}>
          <Input type="password" value={secret} autoComplete="new-password" placeholder={initial.client_secret_set ? "Stored" : ""} onChange={(e) => setSecret(e.target.value)} wrapperClassName="w-full" />
        </Field>
      </div>
      <div>
        <div className="mb-1 font-medium">Redirect URI</div>
        <div className="mb-2 text-[12px] text-[var(--muted)]">Register this exact address as an allowed redirect URI with your provider.</div>
        <CopyBlock text={initial.redirect_uri} label="Copy redirect URI" />
      </div>
      <div className="grid grid-cols-2 gap-4">
        <Field label="Scopes"><Input value={scopes} onChange={(e) => setScopes(e.target.value)} wrapperClassName="w-full" /></Field>
        <Field label="Groups claim" hint="Claim in the ID token that lists the user's groups."><Input value={groupsClaim} onChange={(e) => setGroupsClaim(e.target.value)} wrapperClassName="w-full" /></Field>
      </div>
      <Field label="Allowed email domains" hint="Comma separated. Empty allows any domain.">
        <Input value={domains} placeholder="example.com" onChange={(e) => setDomains(e.target.value)} wrapperClassName="w-full" />
      </Field>
      <Check checked={autoCreate} onChange={setAutoCreate}>Create a user on first sign-in</Check>
      <Field label="Default role" hint="Given to users who match no role mapping.">
        <Select label="Default role" value={defaultRole} onChange={setDefaultRole} className="w-60" options={initial.roles.map((r) => ({ value: r, label: r }))} />
      </Field>
      <MappingEditor title="Role mapping" hint="Roles named here follow the provider and are updated on every sign-in. Other roles you assign by hand are kept."
        rows={roleRows} onChange={setRoleRows} targets={initial.roles} targetLabel="Role" defaultTarget={defaultRole} emptyHint="No mappings. Everyone gets the default role." />
      <MappingEditor title="Group mapping" hint="Membership of the Lakehouse groups named here follows the provider. Create groups under Settings, Groups first."
        rows={groupRows} onChange={setGroupRows} targets={initial.groups} targetLabel="Group" emptyHint="No mappings." />
      <div className="flex gap-2 border-t border-[var(--divider)] pt-4">
        <Button variant="primary" loading={busy} onClick={save}>Save</Button>
        <Button disabled={busy || !issuer.trim()} onClick={test}>Test connection</Button>
      </div>
    </div>
  );
}

function PasswordDialog({ user, onClose, onDone }: { user: LocalUser; onClose: () => void; onDone: () => void }) {
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  async function save() {
    setBusy(true);
    try {
      await api(`/api/auth/users/${user.id}/password`, { method: "POST", body: JSON.stringify({ password }) });
      toast.success(`Password saved for ${user.username}`);
      onDone();
      onClose();
    } catch (e) { toast.error(e); setBusy(false); }
  }
  return (
    <Modal title={`${user.has_password ? "Reset" : "Set"} password`} onClose={onClose} width={440}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={password.length < 10} onClick={save}>Save password</Button></>}>
      <p className="text-[var(--muted)]">{user.username}{user.has_password ? " will be signed out everywhere." : " can then sign in with this password."}</p>
      <Field label="New password" hint="At least 10 characters."><Input type="password" autoFocus autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} wrapperClassName="w-full" /></Field>
    </Modal>
  );
}

function ResetMfaDialog({ user, onClose, onDone }: { user: LocalUser; onClose: () => void; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  async function reset() {
    setBusy(true);
    try {
      await api(`/api/auth/users/${user.id}/mfa/reset`, { method: "POST" });
      toast.success(`Two-step verification reset for ${user.username}`);
      onDone();
      onClose();
    } catch (e) { toast.error(e); setBusy(false); }
  }
  return (
    <Modal title="Reset two-step verification" onClose={onClose} width={440}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="danger" loading={busy} onClick={reset}>Reset two-step</Button></>}>
      <p className="text-[var(--muted)]">This removes the authenticator app, passkeys and recovery codes of {user.username}. They can sign in with their password alone until they set up two-step verification again.</p>
    </Modal>
  );
}

function LocalUsers() {
  const users = useFetch<LocalUser[]>("/api/auth/users");
  const [target, setTarget] = useState<LocalUser | null>(null);
  const [mfaTarget, setMfaTarget] = useState<LocalUser | null>(null);
  const columns: Column<LocalUser>[] = [
    { key: "user", header: "User", cell: (u) => <span className="inline-flex items-center gap-2">{u.username}{!u.active && <Badge>Inactive</Badge>}</span> },
    { key: "password", header: "Password", width: "120px", cell: (u) => <Badge tone={u.has_password ? "ok" : "neutral"}>{u.has_password ? "Set" : "Not set"}</Badge> },
    { key: "mfa", header: "Two-step", width: "120px", cell: (u) => <Badge tone={u.mfa_enabled ? "ok" : "neutral"}>{u.mfa_enabled ? "On" : "Off"}</Badge> },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "300px", align: "right", cell: (u) => (
      <span className="inline-flex gap-2">
        {u.mfa_enabled && <Button size="sm" variant="danger" onClick={() => setMfaTarget(u)}>Reset two-step</Button>}
        <Button size="sm" onClick={() => setTarget(u)}>{u.has_password ? "Reset password" : "Set password"}</Button>
      </span>
    ) },
  ];
  return (
    <div>
      {users.error && <ErrorBanner>{users.error}</ErrorBanner>}
      <Table columns={columns} rows={users.data ?? []} rowKey={(u) => u.id} loading={!users.data && !users.error}
        empty={<EmptyState compact art="list" title="No local users" description="Users appear here once they are added under Identity and access." />} />
      {target && <PasswordDialog user={target} onClose={() => setTarget(null)} onDone={users.reload} />}
      {mfaTarget && <ResetMfaDialog user={mfaTarget} onClose={() => setMfaTarget(null)} onDone={users.reload} />}
    </div>
  );
}

export default function AuthenticationPage() {
  const isAdmin = useIsAdmin();
  const sso = useFetch<Sso>(isAdmin ? "/api/auth/sso" : null);
  return (
    <Page narrow trail={[{ label: "Workspace settings" }, { label: "Security", href: "/settings/workspace/security" }]} title="Authentication" icon={<ShieldCheck />} iconHue="rose"
      description={<>Users sign in with a local password, with single sign-on through OpenID Connect or SAML 2.0 identity providers, or any mix of them. <LearnMore doc="sso-setup" anchor="before-you-start">SSO setup guide</LearnMore></>}>
      {isAdmin === false && <EmptyState art="folder" title="Only administrators can manage sign-in" description="Single sign-on and local passwords are configured by someone with the admin.manage permission." />}
      {isAdmin && <>
      <Section title="Single sign-on with OpenID Connect" icon={<Plug />} hue="blue">
        {sso.error && <ErrorBanner>{sso.error}</ErrorBanner>}
        {sso.data ? <SsoForm key={JSON.stringify(sso.data)} initial={sso.data} reload={sso.reload} /> : !sso.error && <SectionSkeleton rows={4} inside />}
      </Section>
      <Section title="Single sign-on with SAML 2.0" icon={<Network />} hue="violet" bare>
        <SamlConnections />
      </Section>
      <Section title="Local passwords" icon={<KeyRound />} hue="amber" bare
        description="Set a password for any user so they can sign in without single sign-on. Users created by single sign-on have no password unless you set one here.">
        <LocalUsers />
      </Section>
      </>}
    </Page>
  );
}
