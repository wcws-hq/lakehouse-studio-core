// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Mail, MailCheck } from "lucide-react";
import { ApiError, api } from "@/app/lib";
import { Button } from "@/components/shell/Button";
import { Input } from "@/components/shell/Input";
import { AuthAlert } from "../AuthAlert";
import AuthShell from "../AuthShell";
import { AUTH_BUTTON, AUTH_BUTTON_QUIET, AUTH_INPUT, AUTH_TEXT_BUTTON } from "../authStyles";
import { formatCountdown, useLock } from "../login/useLock";
import { StateMark } from "../StateMark";
import { useAuth } from "../session";
import { useBranding } from "../useBranding";

/** Asks for an email address and sends a reset link. The answer is the same for every address, so it never reveals which accounts exist. */
export default function ForgotPassword() {
  const { status } = useAuth();
  const { support_contact } = useBranding();
  const lock = useLock();
  const [email, setEmail] = useState("");
  const [sentTo, setSentTo] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit() {
    const address = email.trim();
    if (!address) { setError("Enter your email address"); return; }
    setBusy(true);
    setError(null);
    try {
      await api("/api/auth/password/forgot", { method: "POST", quiet: true, body: JSON.stringify({ email: address }) });
      setSentTo(address);
    } catch (e) {
      if (e instanceof ApiError && e.status === 429 && e.retryAfter) lock.lock(e.retryAfter);
      else setError((e as Error).message);
    }
    setBusy(false);
  }

  const back = <Button href="/login" className={AUTH_BUTTON_QUIET}>Back to sign in</Button>;

  if (!status.password_reset) {
    return (
      <AuthShell title="Reset your password">
        <div className="flex flex-col gap-5">
          <AuthAlert tone="info">
            Password reset by email is not set up. Ask your administrator.
            {support_contact && <span className="mt-1 block text-[var(--muted)]">Contact: {support_contact}</span>}
          </AuthAlert>
          {back}
        </div>
      </AuthShell>
    );
  }

  if (sentTo) {
    return (
      <AuthShell title="Check your email">
        <div className="flex flex-col items-start gap-5">
          <StateMark tone="ok" icon={<MailCheck size={24} />} />
          <p className="break-words text-[14px] leading-6 text-[var(--muted)]">
            If an account exists for <span className="font-medium text-[var(--text)]">{sentTo}</span>, we have sent a link to choose a new password. It can take a few minutes to arrive, so check your spam folder too.
          </p>
          <div className="flex w-full flex-col gap-2.5">
            {back}
            <button type="button" className={`${AUTH_TEXT_BUTTON} justify-center`} onClick={() => { setSentTo(null); setEmail(""); }}>Use a different address</button>
          </div>
        </div>
      </AuthShell>
    );
  }

  return (
    <AuthShell title="Reset your password" subtitle="Enter the email address of your account and we will send you a link to choose a new password."
      footer={<Button variant="link" href="/login">Back to sign in</Button>}>
      <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (!busy && !lock.locked) void submit(); }}>
        {lock.locked ? (
          <AuthAlert>
            <span className="block font-medium">Too many requests</span>
            Please wait <span aria-hidden className="tnum font-medium">{formatCountdown(lock.remaining)}</span><span className="sr-only">a moment</span> before asking again.
          </AuthAlert>
        ) : lock.released ? <AuthAlert tone="info">You can try again now.</AuthAlert> : error ? <AuthAlert>{error}</AuthAlert> : null}
        <div className="flex flex-col gap-1.5">
          <label htmlFor="forgot-email" className="font-medium">Email</label>
          <Input id="forgot-email" name="email" type="text" inputMode="email" autoCapitalize="none" autoCorrect="off" spellCheck={false} autoFocus autoComplete="username"
            placeholder="you@company.com" value={email} onChange={(e) => setEmail(e.target.value)} disabled={lock.locked} leading={<Mail />} wrapperClassName={AUTH_INPUT} />
        </div>
        <Button type="submit" variant="primary" loading={busy} disabled={lock.locked} className={AUTH_BUTTON}>Send reset link</Button>
      </form>
    </AuthShell>
  );
}
