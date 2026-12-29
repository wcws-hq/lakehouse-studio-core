// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { KeyRound, Mail, ShieldAlert } from "lucide-react";
import { API } from "@/app/lib";
import { Button } from "@/components/shell/Button";
import { Input } from "@/components/shell/Input";
import { AUTH_BUTTON, AUTH_BUTTON_QUIET, AUTH_INPUT, AUTH_TEXT_BUTTON } from "../authStyles";
import type { LastSignIn } from "../lastSignIn";
import type { AuthStatus } from "../session";
import { LastUsedPill, OrDivider } from "./parts";

export function oidcLoginUrl(next: string): string {
  return `${API}/api/auth/oidc/login?next=${encodeURIComponent(next)}`;
}

export function samlLoginUrl(id: string, next: string): string {
  return `${API}/api/auth/saml/${encodeURIComponent(id)}/login?next=${encodeURIComponent(next)}`;
}

/** Step 1: the email address (also the field passkey autofill attaches to), then the other ways in. */
export function EmailStep({ status, email, onEmail, busy, disabled, passwordEnabled, passkeyButton, last, next, onSubmit, onPasskey, onIdp, breakGlass, onBreakGlass }: {
  status: AuthStatus;
  email: string;
  onEmail: (v: string) => void;
  busy: boolean;
  disabled: boolean;
  /** The password path is open (the account allows it, or the owner opened break-glass). */
  passwordEnabled: boolean;
  passkeyButton: boolean;
  last: LastSignIn | null;
  next: string;
  onSubmit: () => void;
  onPasskey: () => void;
  onIdp: (method: string) => void;
  breakGlass: boolean;
  onBreakGlass: () => void;
}) {
  const idps = (status.sso.enabled ? 1 : 0) + status.saml.length;
  const others = idps > 0 || passkeyButton;
  const lastMethod = last?.method;
  return (
    <div className="flex flex-col gap-4">
      <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (!busy && !disabled) onSubmit(); }}>
        <div className="flex flex-col gap-1.5">
          <label htmlFor="login-email" className="font-medium">Email</label>
          <Input id="login-email" name="username" type="text" inputMode="email" autoCapitalize="none" autoCorrect="off" spellCheck={false} autoFocus disabled={disabled}
            autoComplete={status.methods.passkey ? "username webauthn" : "username"} placeholder="you@company.com" value={email} onChange={(e) => onEmail(e.target.value)}
            leading={<Mail />} wrapperClassName={AUTH_INPUT} />
        </div>
        <Button type="submit" variant="primary" loading={busy} disabled={disabled} className={`${AUTH_BUTTON} relative`}>
          Continue
          {passwordEnabled && lastMethod === "password" && !busy && <LastUsedPill onPrimary />}
        </Button>
      </form>

      {others && <OrDivider />}
      {passkeyButton && (
        <Button disabled={busy || disabled} onClick={onPasskey} icon={<KeyRound className="text-[var(--muted)]" />} className={`${AUTH_BUTTON_QUIET} relative`}>
          Use a passkey
          {lastMethod === "passkey" && <LastUsedPill />}
        </Button>
      )}
      {status.sso.enabled && (
        <Button href={oidcLoginUrl(next)} onClick={() => onIdp("oidc")} icon={<KeyRound className="text-[var(--muted)]" />} className={`${AUTH_BUTTON_QUIET} relative`}>
          Continue with {status.sso.name}
          {lastMethod === "oidc" && <LastUsedPill />}
        </Button>
      )}
      {status.saml.map((c) => (
        <Button key={c.id} href={samlLoginUrl(c.id, next)} onClick={() => onIdp(`saml:${c.id}`)} icon={<KeyRound className="text-[var(--muted)]" />} className={`${AUTH_BUTTON_QUIET} relative`}>
          Continue with {c.name}
          {lastMethod === `saml:${c.id}` && <LastUsedPill />}
        </Button>
      ))}

      {!status.methods.password && (
        <div className="flex flex-col items-start gap-2">
          <button type="button" aria-expanded={breakGlass} onClick={onBreakGlass} className={`${AUTH_TEXT_BUTTON} -ml-2 gap-1.5 text-[var(--muted)]`}>
            <ShieldAlert size={14} aria-hidden />Owner break-glass sign in
          </button>
          {breakGlass && <p className="ls-auth-step text-[12px] leading-5 text-[var(--muted)]">Password sign in is turned off for everyone else. Only the account owner can use it here. Enter your email and continue.</p>}
        </div>
      )}
    </div>
  );
}
