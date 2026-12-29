// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Bot, Building2, Info, Lock, ShieldEllipsis, Trash2, User, UsersRound } from "lucide-react";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { api } from "@/app/lib";
import { DefaultRolesEditor } from "./DefaultRolesEditor";
import { EditableValue, Page, Section, SectionSkeleton, SettingRow } from "@/components/admin/SettingsShell";
import { Check, ConfirmDialog, ErrorBanner, PickList, Toggle, useFetch } from "@/components/admin/ui";
import { useAuth } from "@/components/auth/session";
import { Badge, Button, Dialog, EmptyState, Field, Input, toast } from "@/components/shell";
import IdentityTokens from "./IdentityTokens";
import { KIND_COPY, useIdentityOptions, type AccountPrincipal, type IdentityOptions, type PrincipalKind } from "./IdentityTypes";
import IdentityWorkspaceMatrix from "./IdentityWorkspaceMatrix";
import UserSignInRows from "./UserSignInRows";

type Patch = (body: Record<string, unknown>, message: string) => Promise<void>;

function GroupsEditor({ person, options, patch }: { person: AccountPrincipal; options: IdentityOptions; patch: Patch }) {
  const initial = person.groups.map((g) => g.id);
  const [ids, setIds] = useState(initial);
  const dirty = ids.length !== initial.length || ids.some((i) => !initial.includes(i));
  return (
    <div className="py-4">
      {options.groups.length === 0 ? <div className="text-[var(--muted)]">No groups exist yet. Create one under Groups.</div> : (
        <>
          <PickList placeholder="Filter groups" items={options.groups.map((g) => ({ id: g.id, label: g.name }))} selected={ids} onChange={setIds} />
          <div className="mt-3"><Button variant="primary" disabled={!dirty} onClick={() => { patch({ groups: ids }, "Groups saved").catch((e) => toast.error(e)); }}>Save groups</Button></div>
        </>
      )}
    </div>
  );
}

function PasswordDialog({ person, onClose }: { person: AccountPrincipal; onClose: () => void }) {
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  async function save() {
    if (busy || password.length < 10) return;
    setBusy(true);
    try {
      await api(`/api/account/users/${person.id}/password`, { method: "POST", body: JSON.stringify({ password }) });
      toast.success(`Password set. ${person.username} was signed out everywhere.`);
      onClose();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }
  return (
    <Dialog title={person.has_password ? "Reset password" : "Set a password"} onClose={onClose} width={480} dismissOnBackdrop={!busy}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={password.length < 10} onClick={() => void save()}>Set password</Button></>}>
      <form onSubmit={(e) => { e.preventDefault(); void save(); }}>
        <Field label="New password" hint="At least 10 characters. Share it with the person over a private channel; they can change it under Settings > User > Profile.">
          <Input type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} wrapperClassName="w-full" disabled={busy} />
        </Field>
        <button type="submit" hidden />
      </form>
    </Dialog>
  );
}

/** One user or service principal: identity, default roles, groups, workspace access, sign-in controls (users) and tokens (service principals). */
export default function IdentityPrincipalDetail({ kind }: { kind: PrincipalKind }) {
  const c = KIND_COPY[kind];
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const { status } = useAuth();
  const person = useFetch<AccountPrincipal>(`/api/account/${c.path}/${id}`);
  const options = useIdentityOptions();
  const held = useFetch<{ role_id: string; effect: string; source: string }[]>(`/api/account/rbac/assignments?principal_id=${id}&scope_type=account`);
  const [dialog, setDialog] = useState<"delete" | "password" | "mfa" | null>(null);
  const p = person.data;
  const isSelf = p !== null && p.id === status.user?.id;

  const patch: Patch = async (body, message) => {
    await api(`/api/account/${c.path}/${id}`, { method: "PATCH", body: JSON.stringify(body) });
    toast.success(message);
    person.reload();
  };

  const listHref = `/account/${c.path}`;
  const isUser = kind === "user";
  return (
    <Page narrow trail={[{ label: c.title, href: listHref }]} title={p ? (p.display_name || p.username) : c.noun[0].toUpperCase() + c.noun.slice(1)}
      icon={isUser ? <User /> : <Bot />} iconHue={isUser ? "blue" : "amber"}
      description={p ? <span className="inline-flex max-w-full flex-wrap items-center gap-2"><span className="break-all">{p.username}</span><Badge tone={p.active ? "ok" : "neutral"} dot>{p.active ? "Active" : "Inactive"}</Badge>{p.is_owner && <Badge tone="warn">Account owner</Badge>}{p.account_admin && !p.is_owner && <Badge tone="info">Account admin</Badge>}</span> : undefined}>
      {(person.error || options.error) && <ErrorBanner onRetry={() => { if (person.error) person.reload(); if (options.error) options.reload(); }}>{person.error ?? options.error}</ErrorBanner>}
      {!p && !person.error && <SectionSkeleton rows={4} />}
      {!p && person.error && <EmptyState art="search" title={`This ${c.noun} could not be loaded`} description="It may have been deleted." action={<Button href={listHref}>Back to {c.title.toLowerCase()}</Button>} />}
      {p && options.data && (
        <>
          <Section title="Identity" icon={<Info />} hue="blue">
            <SettingRow title={isUser ? "Email" : "Name"}><span className="break-all">{p.username}</span></SettingRow>
            {kind === "service_principal" && <SettingRow title="Application ID"><span className="mono text-[12px]">{p.id}</span></SettingRow>}
            <SettingRow title="Display name">
              <EditableValue label="display name" value={p.display_name} empty="Not set" onSave={(v) => patch({ display_name: v }, "Display name saved")} />
            </SettingRow>
            <SettingRow title="Status" description={p.is_owner ? "The account owner cannot be deactivated." : isSelf ? "You cannot deactivate yourself." : "An inactive identity cannot sign in or use tokens."}>
              <Check checked={p.active} disabled={p.is_owner || isSelf} onChange={(v) => { patch({ active: v }, `${p.username} ${v ? "activated" : "deactivated"}`).catch((e) => toast.error(e)); }}>Active</Check>
            </SettingRow>
            {isUser && (
              <SettingRow title="Account admin"
                description={p.is_owner ? "The account owner always administers the account." : isSelf ? "You cannot remove your own account admin role. Ask another account admin." : "Account admins manage workspaces, metastores, identity and security policies for the whole account."}>
                <Toggle label="Account admin" checked={p.account_admin} disabled={p.is_owner || (isSelf && p.account_admin)}
                  onChange={(v) => { patch({ account_admin: v }, v ? `${p.username} is now an account admin` : `${p.username} is no longer an account admin`).catch((e) => toast.error(e)); }} />
              </SettingRow>
            )}
          </Section>

          <Section title="Workspace access" icon={<Building2 />} hue="cyan" bare>
            <IdentityWorkspaceMatrix principal={p} options={options.data} onSaved={person.reload} />
          </Section>

          <Section title="Default roles" icon={<ShieldEllipsis />} hue="amber" description="Roles that apply in every workspace, added to any role the table above gives in one workspace, plus roles inherited from groups.">
            {held.error && <ErrorBanner>{held.error}</ErrorBanner>}
            {held.data && (
              <DefaultRolesEditor selected={held.data.filter((a) => a.effect === "allow" && (a.source === "manual" || a.source === "migrated")).map((a) => a.role_id)}
                onSave={async (ids) => { await patch({ roles: ids }, "Default roles saved"); held.reload(); }} />
            )}
            {!held.data && !held.error && <SectionSkeleton rows={1} inside />}
          </Section>

          <Section title="Groups" icon={<UsersRound />} hue="violet">
            <GroupsEditor key={p.groups.map((g) => g.id).join(",")} person={p} options={options.data} patch={patch} />
          </Section>

          {isUser && (
            <Section title="Sign-in" icon={<Lock />} hue="rose">
              <SettingRow title="Password" description={p.has_password ? "A local password is set. Resetting it signs the user out everywhere." : "No local password. The user can only sign in with single sign-on."}>
                <Button disabled={isSelf} onClick={() => setDialog("password")}>{p.has_password ? "Reset password" : "Set password"}</Button>
              </SettingRow>
              <UserSignInRows person={p} isSelf={isSelf} />
              <SettingRow title="Second factor" description={p.mfa_enabled ? "An authenticator app or passkey is set up. Reset it only when the person lost their device and recovery codes." : "No second factor is set up."}>
                {p.mfa_enabled ? <Button variant="danger" disabled={isSelf} onClick={() => setDialog("mfa")}>Reset second factor</Button> : <Badge>None</Badge>}
              </SettingRow>
            </Section>
          )}

          {kind === "service_principal" && <IdentityTokens principal={p} />}

          <Section title="Danger zone" icon={<Trash2 />} hue="rose">
            <SettingRow title={`Delete this ${c.noun}`}
              description={p.is_owner ? "The account owner cannot be deleted." : isSelf ? "You cannot delete yourself." : "Their workspace assignments, group memberships and API tokens are removed in every workspace."}>
              <Button variant="danger" icon={<Trash2 />} disabled={p.is_owner || isSelf} onClick={() => setDialog("delete")}>Delete {c.noun}</Button>
            </SettingRow>
          </Section>

          {dialog === "password" && <PasswordDialog person={p} onClose={() => setDialog(null)} />}
          {dialog === "mfa" && (
            <ConfirmDialog title="Reset second factor" confirmLabel="Reset" danger onClose={() => setDialog(null)}
              body={<>Remove every authenticator app, passkey and recovery code of <b>{p.username}</b>? They are signed out everywhere and must set a second factor up again if the account requires one.</>}
              onConfirm={async () => { await api(`/api/account/users/${p.id}/mfa/reset`, { method: "POST" }); toast.success("Second factor reset"); person.reload(); }} />
          )}
          {dialog === "delete" && (
            <ConfirmDialog title={`Delete ${c.noun}`} confirmLabel="Delete" danger onClose={() => setDialog(null)}
              body={<>Delete <b>{p.username}</b> from the account? Their workspace assignments, group memberships and API tokens are removed in every workspace.</>}
              onConfirm={async () => { await api(`/api/account/${c.path}/${id}`, { method: "DELETE" }); toast.success(`${p.username} deleted`); router.push(listHref); }} />
          )}
        </>
      )}
    </Page>
  );
}
