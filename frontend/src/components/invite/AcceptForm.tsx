// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { useRouter } from "next/navigation";
import { KeyRound, UserRound } from "lucide-react";
import { API, ApiError, api } from "@/app/lib";
import { AuthAlert } from "@/components/auth/AuthAlert";
import { PasswordField, type PasswordCheck } from "@/components/auth/PasswordField";
import { AUTH_BUTTON, AUTH_INPUT } from "@/components/auth/authStyles";
import { routeAfterSignIn } from "@/components/auth/postLogin";
import { useAuth } from "@/components/auth/session";
import { webUrl, useBranding } from "@/components/auth/useBranding";
import { Button, Field, Input } from "@/components/shell";
import type { Invite } from "./types";

function ssoUrl(sso: NonNullable<Invite["sso"]>): string {
  return sso.kind === "saml" ? `${API}/api/auth/saml/${encodeURIComponent(sso.id)}/login?next=%2F` : `${API}/api/auth/oidc/login?next=%2F`;
}

/** Terms and privacy links, shown only for the ones the account has set. */
function TermsNote() {
  const { terms_url, privacy_url } = useBranding();
  const terms = webUrl(terms_url);
  const privacy = webUrl(privacy_url);
  if (!terms && !privacy) return null;
  const link = "text-[color:var(--link)] underline-offset-2 hover:underline";
  return (
    <p className="text-[12px] leading-5 text-[var(--muted)]">
      By creating your account you agree to the{" "}
      {terms && <a href={terms} target="_blank" rel="noopener noreferrer" className={link}>Terms of service</a>}
      {terms && privacy && " and the "}
      {privacy && <a href={privacy} target="_blank" rel="noopener noreferrer" className={link}>Privacy policy</a>}.
    </p>
  );
}

/** Single sign-on button and/or the password form, depending on how the account lets this person in. `onGone` runs when the server says the invitation is no longer valid. */
export function AcceptForm({ token, invite, onGone }: { token: string; invite: Invite; onGone: () => void }) {
  const { refresh } = useAuth();
  const router = useRouter();
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [check, setCheck] = useState<PasswordCheck | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const mismatch = again !== "" && again !== password;
  const invalid = password === "" || password !== again || check?.ok === false;

  async function submit() {
    if (busy || invalid) return;
    setBusy(true);
    setError(null);
    try {
      await api(`/api/auth/invites/${encodeURIComponent(token)}/accept`, {
        method: "POST", quiet: true, body: JSON.stringify(name.trim() ? { password, display_name: name.trim() } : { password }),
      });
      await refresh();
      // This page is public, so the gate cannot show its second factor enrolment screen here: leave it. When the account requires a second
      // factor the gate shows that screen at the destination.
      await routeAfterSignIn(router, "/");
    } catch (e) {
      if (e instanceof ApiError && (e.status === 404 || e.status === 410)) { onGone(); return; }
      setError((e as Error).message);
      setBusy(false);
    }
  }

  if (!invite.sso && !invite.password_allowed) {
    return <AuthAlert>This invitation cannot be accepted because no sign-in method is available for it. Ask your administrator for help.</AuthAlert>;
  }

  return (
    <div className="flex flex-col gap-4">
      {invite.sso && (
        <>
          <Button href={ssoUrl(invite.sso)} variant="primary" icon={<KeyRound />} className={AUTH_BUTTON}>Continue with {invite.sso.name}</Button>
          <p className="text-center text-[12px] leading-5 text-[var(--muted)]">Your access is granted automatically when you sign in with {invite.sso.name}.</p>
          {invite.password_allowed && (
            <div className="my-1 flex items-center gap-4 text-[12px] text-[var(--muted)]" role="separator"><span className="h-px flex-1 bg-[var(--divider)]" />or use a password<span className="h-px flex-1 bg-[var(--divider)]" /></div>
          )}
        </>
      )}
      {invite.password_allowed && (
        <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
          {error && <AuthAlert>{error}</AuthAlert>}
          <Field label="Email">
            <Input readOnly name="username" autoComplete="username" value={invite.email} leading={<UserRound />} className="cursor-default text-[var(--muted)]" wrapperClassName={AUTH_INPUT} />
          </Field>
          <Field label="Display name (optional)">
            <Input name="name" autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} wrapperClassName={AUTH_INPUT} />
          </Field>
          <PasswordField name="new-password" label="Password" value={password} onChange={setPassword} autoComplete="new-password" email={invite.email} meter onCheck={setCheck} />
          <PasswordField name="confirm-password" label="Repeat password" value={again} onChange={setAgain} autoComplete="new-password" error={mismatch ? "Passwords do not match" : undefined} />
          <TermsNote />
          <Button type="submit" variant="primary" loading={busy} disabled={invalid} className={AUTH_BUTTON}>{busy ? "Creating account" : "Create account and join"}</Button>
        </form>
      )}
    </div>
  );
}
