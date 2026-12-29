// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { API, api } from "@/app/lib";
import { Plus, RotateCw } from "lucide-react";
import { Badge, Button, EmptyState, Input, Table, TextArea, copyText, toast, type Column } from "@/components/shell";
import { SectionSkeleton } from "./SettingsShell";
import { Check, CopyBlock, ConfirmDialog, ErrorBanner, Field, Modal, Select, Toggle, fmtTime, useFetch } from "./ui";
import { MappingEditor, fromRows, toRows } from "./MappingEditor";

type Cert = { pem: string; subject: string; not_after: string; expired: boolean; fingerprint: string };
type Conn = {
  id: string; name: string; provider: string; enabled: boolean;
  idp_entity_id: string; sso_url: string; sso_binding: string; slo_url: string; slo_binding: string; certs: Cert[]; metadata_url: string;
  sp_entity_id: string; name_id_format: string; sign_requests: boolean; idp_initiated: boolean; allow_unsigned: boolean;
  email_attr: string; name_attr: string; groups_attr: string;
  default_role: string; role_mapping: Record<string, string>; group_mapping: Record<string, string>; allowed_domains: string[]; auto_create: boolean; link_existing: boolean;
  created_at: number; updated_at: number;
  sp: { entity_id: string; acs_url: string; slo_url: string; metadata_url: string; login_url: string; name_id_format: string };
};
type Listing = {
  items: Conn[]; providers: string[]; xmlsec_available: boolean; allow_private_hosts: boolean; signing_certificate: Cert; roles: string[]; groups: string[];
};
type Imported = { idp_entity_id: string; sso_url: string; sso_binding: string; slo_url: string; slo_binding: string; certs: Cert[]; metadata_url: string };

const PROVIDER_LABELS: Record<string, string> = {
  okta: "Okta", entra: "Microsoft Entra ID", google: "Google Workspace", onelogin: "OneLogin", ping: "Ping Identity", adfs: "AD FS", keycloak: "Keycloak", generic: "Other SAML 2.0 provider",
};
const PROVIDER_HINTS: Record<string, string> = {
  okta: "Okta: Applications, your SAML app, Sign On tab, Metadata URL.",
  entra: "Entra ID: Enterprise applications, your app, Single sign-on, SAML Certificates, App Federation Metadata Url.",
  google: "Google Workspace: Admin console, Apps, Web and mobile apps, your SAML app, Download metadata.",
  onelogin: "OneLogin: Applications, your app, More Actions, SAML Metadata.",
  ping: "PingFederate or PingOne: Applications, your app, Configuration, Download Metadata.",
  adfs: "AD FS: https://your-adfs-host/FederationMetadata/2007-06/FederationMetadata.xml.",
  keycloak: "Keycloak: https://host/realms/name/protocol/saml/descriptor.",
  generic: "Use the metadata URL or XML file your provider publishes, or enter the values by hand.",
};
const NAMEID_LABELS: Record<string, string> = {
  emailAddress: "Email address", persistent: "Persistent", unspecified: "Unspecified", transient: "Transient (needs an email attribute)",
};
const BINDING_OPTIONS = [{ value: "redirect", label: "HTTP-Redirect" }, { value: "post", label: "HTTP-POST" }];
const textareaCls = "mono h-28 leading-snug";

const providerLabel = (p: string) => PROVIDER_LABELS[p] ?? p;

function CertList({ certs, onRemove }: { certs: Cert[]; onRemove?: (c: Cert) => void }) {
  if (certs.length === 0) return <div className="text-[var(--muted)]">No certificate yet.</div>;
  return (
    <ul className="space-y-1">
      {certs.map((c) => (
        <li key={c.fingerprint} className="flex items-start gap-2 text-[12px]">
          <div className="min-w-0 flex-1">
            <div className="text-[13px]">{c.subject} <span className="text-[var(--muted)]">expires {fmtTime(c.not_after)}</span> {c.expired && <Badge tone="err">Expired</Badge>}</div>
            <div className="mono break-all text-[var(--muted)]">SHA-256 {c.fingerprint}</div>
          </div>
          {onRemove && <Button variant="ghost" aria-label={`Remove certificate ${c.subject}`} onClick={() => onRemove(c)}>Remove</Button>}
        </li>
      ))}
    </ul>
  );
}

function ServiceProviderDetails({ conn, signing }: { conn: Conn; signing: Cert }) {
  const metadata = `${API}${new URL(conn.sp.metadata_url).pathname}`;
  async function copyMetadata() {
    try {
      const res = await fetch(metadata);
      if (!res.ok) throw new Error(`Could not load the metadata (${res.status})`);
      await copyText(await res.text(), "Service provider metadata");
    } catch (e) { toast.error(e); }
  }
  return (
    <div className="space-y-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
      <div>
        <div className="font-medium">Service provider details</div>
        <div className="text-[12px] text-[var(--muted)]">Give these to {providerLabel(conn.provider)} when you create the SAML application, or hand it the metadata file.</div>
      </div>
      <div className="flex gap-2">
        <Button onClick={copyMetadata}>Copy metadata XML</Button>
        <Button href={`${metadata}?download=true`} download>Download metadata XML</Button>
      </div>
      <Field label="Entity ID (audience)"><CopyBlock text={conn.sp.entity_id} label="Copy entity ID" /></Field>
      <Field label="Assertion consumer service URL (ACS, HTTP-POST)"><CopyBlock text={conn.sp.acs_url} label="Copy ACS URL" /></Field>
      <Field label="Single logout URL (SLO)"><CopyBlock text={conn.sp.slo_url} label="Copy SLO URL" /></Field>
      <Field label="NameID format"><CopyBlock text={conn.sp.name_id_format} label="Copy NameID format" /></Field>
      <Field label="Sign-in link" hint="Bookmark or use as the provider's start URL."><CopyBlock text={conn.sp.login_url} label="Copy sign-in link" /></Field>
      <Field label="Signing certificate" hint="Needed at the provider only when you sign authentication requests. Shared by every connection."><CertList certs={[signing]} /></Field>
    </div>
  );
}

function ConnectionDialog({ conn, listing, onClose, onSaved }: { conn: Conn | null; listing: Listing; onClose: () => void; onSaved: () => void }) {
  const [current, setCurrent] = useState<Conn | null>(conn);
  const [name, setName] = useState(conn?.name ?? "");
  const [provider, setProvider] = useState(conn?.provider ?? "okta");
  const [enabled, setEnabled] = useState(conn?.enabled ?? false);
  const [idpEntityId, setIdpEntityId] = useState(conn?.idp_entity_id ?? "");
  const [ssoUrl, setSsoUrl] = useState(conn?.sso_url ?? "");
  const [ssoBinding, setSsoBinding] = useState(conn?.sso_binding ?? "redirect");
  const [sloUrl, setSloUrl] = useState(conn?.slo_url ?? "");
  const [sloBinding, setSloBinding] = useState(conn?.slo_binding ?? "redirect");
  const [certs, setCerts] = useState<Cert[]>(conn?.certs ?? []);
  const [newCert, setNewCert] = useState("");
  const [pendingCerts, setPendingCerts] = useState<string[]>([]);
  const [metadataUrl, setMetadataUrl] = useState(conn?.metadata_url ?? "");
  const [metadataXml, setMetadataXml] = useState("");
  const [spEntityId, setSpEntityId] = useState(conn?.sp_entity_id ?? "");
  const [nameIdFormat, setNameIdFormat] = useState(conn?.name_id_format ?? "emailAddress");
  const [signRequests, setSignRequests] = useState(conn?.sign_requests ?? false);
  const [idpInitiated, setIdpInitiated] = useState(conn?.idp_initiated ?? false);
  const [allowUnsigned, setAllowUnsigned] = useState(conn?.allow_unsigned ?? false);
  const [emailAttr, setEmailAttr] = useState(conn?.email_attr ?? "");
  const [nameAttr, setNameAttr] = useState(conn?.name_attr ?? "");
  const [groupsAttr, setGroupsAttr] = useState(conn?.groups_attr ?? "");
  const [domains, setDomains] = useState((conn?.allowed_domains ?? []).join(", "));
  const [autoCreate, setAutoCreate] = useState(conn?.auto_create ?? true);
  const [linkExisting, setLinkExisting] = useState(conn?.link_existing ?? true);
  const [defaultRole, setDefaultRole] = useState(conn?.default_role ?? (listing.roles.includes("Viewer") ? "Viewer" : listing.roles[0] ?? ""));
  const [roleRows, setRoleRows] = useState(toRows(conn?.role_mapping ?? {}));
  const [groupRows, setGroupRows] = useState(toRows(conn?.group_mapping ?? {}));
  const [busy, setBusy] = useState(false);

  async function importMetadata(source: { url: string } | { xml: string }) {
    setBusy(true);
    try {
      const m = await api<Imported>("/api/auth/saml/metadata/import", { method: "POST", body: JSON.stringify(source) });
      setIdpEntityId(m.idp_entity_id);
      setSsoUrl(m.sso_url); setSsoBinding(m.sso_binding);
      setSloUrl(m.slo_url); setSloBinding(m.slo_binding);
      setCerts(m.certs);
      setPendingCerts([]);
      setMetadataUrl(m.metadata_url);
      setMetadataXml("");
      toast.success("Read the identity provider's metadata", { description: "Review the values below, then save." });
    } catch (e) { toast.error(e); }
    setBusy(false);
  }

  async function save() {
    setBusy(true);
    try {
      const body = {
        name: name.trim(), provider, enabled, idp_entity_id: idpEntityId.trim(), sso_url: ssoUrl.trim(), sso_binding: ssoBinding, slo_url: sloUrl.trim(), slo_binding: sloBinding,
        certs: [...certs.map((c) => c.pem), ...pendingCerts], metadata_url: metadataUrl.trim(), sp_entity_id: spEntityId.trim(), name_id_format: nameIdFormat, sign_requests: signRequests,
        idp_initiated: idpInitiated, allow_unsigned: allowUnsigned, email_attr: emailAttr.trim(), name_attr: nameAttr.trim(), groups_attr: groupsAttr.trim(),
        default_role: defaultRole, role_mapping: fromRows(roleRows), group_mapping: fromRows(groupRows), allowed_domains: domains.split(/[\s,]+/).filter(Boolean), auto_create: autoCreate, link_existing: linkExisting,
      };
      const saved = current
        ? await api<Conn>(`/api/auth/saml/connections/${encodeURIComponent(current.id)}`, { method: "PUT", body: JSON.stringify(body) })
        : await api<Conn>("/api/auth/saml/connections", { method: "POST", body: JSON.stringify(body) });
      toast.success(current ? "Connection saved" : "Connection created", { description: current ? undefined : "Copy the service provider details below into your identity provider." });
      setCurrent(saved);
      setCerts(saved.certs);
      setPendingCerts([]);
      onSaved();
    } catch (e) { toast.error(e); }
    setBusy(false);
  }

  async function refreshFromUrl() {
    if (!current) return;
    setBusy(true);
    try {
      const saved = await api<Conn>(`/api/auth/saml/connections/${encodeURIComponent(current.id)}/refresh`, { method: "POST" });
      setCurrent(saved); setIdpEntityId(saved.idp_entity_id); setSsoUrl(saved.sso_url); setSsoBinding(saved.sso_binding);
      setSloUrl(saved.slo_url); setSloBinding(saved.slo_binding); setCerts(saved.certs);
      toast.success("Metadata refreshed from the URL");
      onSaved();
    } catch (e) { toast.error(e); }
    setBusy(false);
  }

  return (
    <Modal title={current ? `SAML connection: ${current.name}` : "Add SAML connection"} onClose={onClose} width={820}
      footer={<><Button onClick={onClose}>{current ? "Close" : "Cancel"}</Button><Button variant="primary" loading={busy} disabled={!name.trim()} onClick={save}>{current ? "Save" : "Create"}</Button></>}>
      <div className="grid grid-cols-2 gap-4">
        <Field label="Button label" hint="Shown on the sign-in page as Sign in with this name."><Input wrapperClassName="w-full" value={name} maxLength={60} onChange={(e) => setName(e.target.value)} /></Field>
        <Field label="Provider">
          <Select label="Provider" value={provider} onChange={setProvider} options={listing.providers.map((p) => ({ value: p, label: providerLabel(p) }))} />
        </Field>
      </div>

      <div className="space-y-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
        <div>
          <div className="font-medium">Identity provider</div>
          <div className="text-[12px] text-[var(--muted)]">{PROVIDER_HINTS[provider]} Fetch the metadata, paste it, or type the values.</div>
        </div>
        <Field label="Metadata URL" hint={listing.allow_private_hosts ? "Fetched by the server. Private addresses are allowed on this installation." : "Fetched by the server over https. Private, loopback and link-local addresses are refused."}>
          <div className="flex gap-2">
            <Input wrapperClassName="min-w-0 flex-1" value={metadataUrl} placeholder="https://idp.example.com/metadata" onChange={(e) => setMetadataUrl(e.target.value)} />
            <Button disabled={busy || !metadataUrl.trim()} onClick={() => importMetadata({ url: metadataUrl.trim() })}>Fetch</Button>
          </div>
        </Field>
        <Field label="Or paste the metadata XML">
          <TextArea className={textareaCls} value={metadataXml} spellCheck={false} placeholder="<EntityDescriptor ...>" onChange={(e) => setMetadataXml(e.target.value)} />
          <div className="mt-2"><Button disabled={busy || !metadataXml.trim()} onClick={() => importMetadata({ xml: metadataXml })}>Read pasted metadata</Button></div>
        </Field>
        <Field label="IdP entity ID"><Input wrapperClassName="w-full" value={idpEntityId} onChange={(e) => setIdpEntityId(e.target.value)} /></Field>
        <div className="grid grid-cols-[1fr_11rem] gap-4">
          <Field label="Single sign-on URL"><Input wrapperClassName="w-full" value={ssoUrl} onChange={(e) => setSsoUrl(e.target.value)} /></Field>
          <Field label="SSO binding"><Select label="SSO binding" value={ssoBinding} onChange={setSsoBinding} options={BINDING_OPTIONS} /></Field>
        </div>
        <div className="grid grid-cols-[1fr_11rem] gap-4">
          <Field label="Single logout URL (optional)"><Input wrapperClassName="w-full" value={sloUrl} onChange={(e) => setSloUrl(e.target.value)} /></Field>
          <Field label="SLO binding"><Select label="SLO binding" value={sloBinding} onChange={setSloBinding} options={BINDING_OPTIONS} /></Field>
        </div>
        <div>
          <div className="mb-1 font-medium">Signing certificates</div>
          <CertList certs={certs} onRemove={(c) => setCerts(certs.filter((x) => x !== c))} />
          {pendingCerts.map((pem, i) => (
            <div key={pem} className="mt-1 flex items-center gap-2 text-[12px]"><span className="flex-1">New certificate {i + 1}, checked when you save</span>
              <Button variant="ghost" aria-label={`Remove new certificate ${i + 1}`} onClick={() => setPendingCerts(pendingCerts.filter((x) => x !== pem))}>Remove</Button></div>
          ))}
          <TextArea aria-label="Add a signing certificate" className={`${textareaCls} mt-2`} value={newCert} spellCheck={false} placeholder="Paste an X.509 certificate (PEM or base64) to add it" onChange={(e) => setNewCert(e.target.value)} />
          <div className="mt-2"><Button disabled={!newCert.trim()} onClick={() => { setPendingCerts([...pendingCerts, newCert.trim()]); setNewCert(""); }}>Add certificate</Button></div>
        </div>
        {current?.metadata_url && <div><Button disabled={busy} onClick={refreshFromUrl}>Refresh from metadata URL</Button></div>}
      </div>

      {current ? <ServiceProviderDetails conn={current} signing={listing.signing_certificate} />
        : <div className="rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4 text-[var(--muted)]">Create the connection to see the entity ID, ACS URL and metadata to give your identity provider.</div>}

      <div className="space-y-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
        <div className="font-medium">Security</div>
        <Field label="NameID format">
          <Select label="NameID format" value={nameIdFormat} onChange={setNameIdFormat} className="w-72" options={Object.entries(NAMEID_LABELS).map(([value, label]) => ({ value, label }))} />
        </Field>
        <Field label="Service provider entity ID override" hint="Leave empty to use the entity ID shown above. Set it only when the provider requires a specific audience value.">
          <Input wrapperClassName="w-full" value={spEntityId} onChange={(e) => setSpEntityId(e.target.value)} />
        </Field>
        <Check checked={signRequests} onChange={setSignRequests}>Sign authentication and logout requests (give the provider the signing certificate)</Check>
        <Check checked={idpInitiated} onChange={setIdpInitiated}>Allow sign-in started at the identity provider (IdP-initiated). Off is safer: no request is matched to the response.</Check>
        <Check checked={allowUnsigned} onChange={setAllowUnsigned}>Accept unsigned responses and assertions (not recommended)</Check>
        {allowUnsigned && <div className="text-[12px] text-[var(--err)]">Anyone able to reach the sign-in endpoint could forge an assertion. Use this only to troubleshoot.</div>}
      </div>

      <div className="space-y-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
        <div>
          <div className="font-medium">Attribute mapping</div>
          <div className="text-[12px] text-[var(--muted)]">Attribute names as the provider sends them. Leave empty to detect common names (email, mail, displayName, groups and the Microsoft and LDAP equivalents).</div>
        </div>
        <div className="grid grid-cols-3 gap-4">
          <Field label="Email attribute"><Input wrapperClassName="w-full" value={emailAttr} placeholder="email" onChange={(e) => setEmailAttr(e.target.value)} /></Field>
          <Field label="Name attribute"><Input wrapperClassName="w-full" value={nameAttr} placeholder="displayName" onChange={(e) => setNameAttr(e.target.value)} /></Field>
          <Field label="Groups attribute"><Input wrapperClassName="w-full" value={groupsAttr} placeholder="groups" onChange={(e) => setGroupsAttr(e.target.value)} /></Field>
        </div>
      </div>

      <div className="space-y-4 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
        <div className="font-medium">Users and roles</div>
        <Field label="Allowed email domains" hint="Comma separated. Users at these domains are sent to this provider from the sign-in page, and only these domains may be created. Empty allows any domain.">
          <Input wrapperClassName="w-full" value={domains} placeholder="example.com" onChange={(e) => setDomains(e.target.value)} />
        </Field>
        <Check checked={autoCreate} onChange={setAutoCreate}>Create a user on first sign-in</Check>
        <Check checked={linkExisting} onChange={setLinkExisting}>Attach to an existing user with the same email address</Check>
        <Field label="Default role" hint="Given to users who match no role mapping.">
          <Select label="Default role" value={defaultRole} onChange={setDefaultRole} className="w-60" options={listing.roles.map((r) => ({ value: r, label: r }))} />
        </Field>
        <MappingEditor title="Role mapping" hint="Roles named here follow the provider and are updated on every sign-in. Roles per environment (Settings, Environments, Access) still apply on top. The last administrator is never demoted."
          rows={roleRows} onChange={setRoleRows} targets={listing.roles} targetLabel="Role" defaultTarget={defaultRole} emptyHint="No mappings. Everyone gets the default role." />
        <MappingEditor title="Group mapping" hint="Membership of the Lakehouse groups named here follows the provider. Create groups under Settings, Groups first."
          rows={groupRows} onChange={setGroupRows} targets={listing.groups} targetLabel="Group" emptyHint="No mappings." />
      </div>

      <div className="rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
        <Check checked={enabled} onChange={setEnabled}>Enable this connection</Check>
        <div className="mt-1 text-[12px] text-[var(--muted)]">Needs the IdP entity ID, a single sign-on URL and a signing certificate. Enabled connections appear on the sign-in page.</div>
      </div>
    </Modal>
  );
}

export default function SamlConnections() {
  const list = useFetch<Listing>("/api/auth/saml/connections");
  const [editing, setEditing] = useState<Conn | "new" | null>(null);
  const [deleting, setDeleting] = useState<Conn | null>(null);
  const [rotating, setRotating] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const data = list.data;

  async function toggle(c: Conn, on: boolean) {
    setBusyId(c.id);
    try {
      await api(`/api/auth/saml/connections/${encodeURIComponent(c.id)}`, { method: "PUT", body: JSON.stringify({ enabled: on }) });
      toast.success(`${c.name} ${on ? "enabled" : "disabled"}`);
      list.reload();
    } catch (e) { toast.error(e); }
    setBusyId(null);
  }

  const columns: Column<Conn>[] = [
    { key: "name", header: "Name", width: "22%", cell: (c) => <span className="font-medium">{c.name}</span> },
    { key: "provider", header: "Provider", width: "18%", cell: (c) => providerLabel(c.provider) },
    { key: "domains", header: "Domains", width: "16%", cell: (c) => (c.allowed_domains.length ? c.allowed_domains.join(", ") : <span className="text-[var(--muted)]">Any</span>) },
    { key: "cert", header: "Certificate", cell: (c) => {
      const soonest = c.certs.length ? c.certs.reduce((a, b) => (a.not_after < b.not_after ? a : b)) : null;
      return soonest ? (soonest.expired ? <Badge tone="err">Expired</Badge> : <span className="text-[var(--muted)]">Expires {fmtTime(soonest.not_after)}</span>) : <span className="text-[var(--muted)]">None</span>;
    } },
    { key: "enabled", header: "Enabled", width: "100px", cell: (c) => <Toggle checked={c.enabled} disabled={busyId === c.id} label={`Enable ${c.name}`} onChange={(v) => void toggle(c, v)} /> },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "140px", align: "right", cell: (c) => (
      <div className="flex justify-end gap-1">
        <Button size="sm" variant="ghost" aria-label={`Edit ${c.name}`} onClick={() => setEditing(c)}>Edit</Button>
        <Button size="sm" variant="danger" aria-label={`Delete ${c.name}`} onClick={() => setDeleting(c)}>Delete</Button>
      </div>
    ) },
  ];

  return (
    <div className="space-y-4">
      {list.error && <ErrorBanner>{list.error}</ErrorBanner>}
      {!data && !list.error && <SectionSkeleton rows={2} />}
      {data && (
        <>
          <p className="text-[var(--muted)]">Connect Okta, Microsoft Entra ID, Google Workspace, OneLogin, Ping, AD FS, Keycloak or any SAML 2.0 identity provider. Responses must be signed unless you allow otherwise per connection.</p>
          {!data.xmlsec_available && <ErrorBanner>The xmlsec1 program is not installed on the server, so SAML signatures cannot be verified and connections cannot be enabled. macOS: brew install xmlsec1. Debian and Ubuntu: apt install xmlsec1.</ErrorBanner>}
          {data.items.length === 0
            ? <EmptyState compact art="list" title="No SAML connections yet" description="Add a connection to let people sign in with your identity provider." />
            : <Table columns={columns} rows={data.items} rowKey={(c) => c.id} />}
          <div className="flex gap-2">
            <Button variant="primary" icon={<Plus />} onClick={() => setEditing("new")}>Add SAML connection</Button>
            <Button icon={<RotateCw />} onClick={() => setRotating(true)}>Rotate signing certificate</Button>
          </div>
        </>
      )}
      {data && editing && (
        <ConnectionDialog key={editing === "new" ? "new" : editing.id} conn={editing === "new" ? null : editing} listing={data} onClose={() => setEditing(null)} onSaved={list.reload} />
      )}
      {deleting && (
        <ConfirmDialog title={`Delete ${deleting.name}?`} confirmLabel="Delete" danger onClose={() => setDeleting(null)}
          body="People who sign in through this connection lose that way in, and their SAML sessions end. Their accounts stay."
          onConfirm={async () => { await api(`/api/auth/saml/connections/${encodeURIComponent(deleting.id)}`, { method: "DELETE" }); toast.success("Connection deleted"); list.reload(); }} />
      )}
      {rotating && (
        <ConfirmDialog title="Rotate the signing certificate?" confirmLabel="Rotate" onClose={() => setRotating(false)}
          body="A new key pair replaces the one this server signs SAML requests with. Identity providers that verify signed requests need the new certificate from the connection details."
          onConfirm={async () => { await api("/api/auth/saml/sp/rotate", { method: "POST" }); toast.success("Signing certificate rotated"); list.reload(); }} />
      )}
    </div>
  );
}
