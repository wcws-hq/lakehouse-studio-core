// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { SettingRow } from "@/components/admin/SettingsShell";
import { Toggle, useFetch } from "@/components/admin/ui";
import { Button, Dialog, toast } from "@/components/shell";
import CopyLink from "./CopyLink";
import { fmtDate } from "./InviteTypes";
import type { AccountPrincipal } from "./IdentityTypes";

type AuthUser = { id: string; password_change_required?: boolean; last_signin_at?: string | number | null };

/** Sign-in rows on a user's detail page: last sign-in, a hand-over reset link and the "change password at next sign-in" switch. */
export default function UserSignInRows({ person, isSelf }: { person: AccountPrincipal; isSelf: boolean }) {
  const users = useFetch<AuthUser[]>("/api/auth/users");
  const [override, setOverride] = useState<boolean | null>(null);
  const [link, setLink] = useState<{ link: string; expires_at: string | number } | null>(null);
  const [busy, setBusy] = useState(false);
  const row = users.data?.find((u) => u.id === person.id);
  const required = override ?? row?.password_change_required ?? false;

  async function makeLink() {
    setBusy(true);
    try { setLink(await api<{ link: string; expires_at: string | number }>(`/api/auth/users/${encodeURIComponent(person.id)}/reset-link`, { method: "POST", body: JSON.stringify({}) })); }
    catch { /* api() already showed the failure */ } finally { setBusy(false); }
  }

  async function setRequired(on: boolean) {
    try {
      await api(`/api/auth/users/${encodeURIComponent(person.id)}/password-change-required`, { method: "POST", body: JSON.stringify({ required: on }) });
      setOverride(on);
      toast.success(on ? `${person.username} must choose a new password at next sign-in` : "Password change is no longer required");
    } catch { /* api() already showed the failure */ }
  }

  return (
    <>
      <SettingRow title="Last sign-in" description="The most recent successful sign-in to any workspace.">
        <span>{users.data ? (row?.last_signin_at ? fmtDate(row.last_signin_at) : "Never") : "-"}</span>
      </SettingRow>
      {person.has_password && (
        <>
          <SettingRow title="Password reset link" description="Create a one-time link the person can use to choose a new password. Use it when no email server is set up. Anyone with the link can set the password, so share it privately.">
            <Button loading={busy} disabled={isSelf} onClick={() => void makeLink()}>Create password reset link</Button>
          </SettingRow>
          <SettingRow title="Require password change at next sign-in" description="After signing in the person must choose a new password before they can continue.">
            <Toggle label="Require password change at next sign-in" checked={required} disabled={isSelf || !users.data} onChange={(on) => void setRequired(on)} />
          </SettingRow>
        </>
      )}
      {link && (
        <Dialog title="Password reset link" width={540} onClose={() => setLink(null)} footer={<Button variant="primary" onClick={() => setLink(null)}>Done</Button>}>
          <div className="flex flex-col gap-3 text-[13px]">
            <p className="text-[var(--muted)]">This link works once and expires on {fmtDate(link.expires_at)}. It is shown only now, so copy it before you close this window.</p>
            <CopyLink link={link.link} label="Reset link" name={person.username} />
          </div>
        </Dialog>
      )}
    </>
  );
}
