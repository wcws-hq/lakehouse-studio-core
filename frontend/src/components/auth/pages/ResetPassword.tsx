// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { Link2Off } from "lucide-react";
import { ApiError, api } from "@/app/lib";
import { Button } from "@/components/shell/Button";
import { Skeleton } from "@/components/shell/Skeleton";
import { AuthAlert } from "../AuthAlert";
import AuthShell from "../AuthShell";
import { AUTH_BUTTON, AUTH_BUTTON_QUIET } from "../authStyles";
import { PasswordField, type PasswordCheck } from "../PasswordField";
import { StateMark } from "../StateMark";
import { useAuth } from "../session";

type Phase = { name: "checking" } | { name: "invalid"; message: string } | { name: "ready"; hint: string } | { name: "done" };

const GONE = "This link is no longer valid. Reset links work once and expire after a while.";

/** The page behind the link in the reset email: checks the token, takes the new password, and sends the user to sign in. */
export default function ResetPassword({ token }: { token: string }) {
  const { status } = useAuth();
  const [phase, setPhase] = useState<Phase>({ name: "checking" });
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [check, setCheck] = useState<PasswordCheck | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    api<{ valid: boolean; email_hint?: string }>("/api/auth/password/reset/check", { method: "POST", quiet: true, body: JSON.stringify({ token }) })
      .then((r) => { if (alive) setPhase(r.valid ? { name: "ready", hint: r.email_hint ?? "" } : { name: "invalid", message: GONE }); })
      .catch((e: Error) => { if (alive) setPhase({ name: "invalid", message: e.message || GONE }); });
    return () => { alive = false; };
  }, [token]);

  const mismatch = again !== "" && again !== password;
  const valid = password !== "" && again === password && check?.ok !== false;

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      await api("/api/auth/password/reset", { method: "POST", quiet: true, body: JSON.stringify({ token, password }) });
      setPhase({ name: "done" });
    } catch (e) {
      if (e instanceof ApiError && e.status === 410) setPhase({ name: "invalid", message: e.message });
      else setError((e as Error).message);
    }
    setBusy(false);
  }

  if (phase.name === "checking") {
    return (
      <AuthShell title="Choose a new password" subtitle="Checking your link">
        <div className="flex flex-col gap-4" role="status" aria-label="Checking your reset link">
          <Skeleton className="h-4 w-28" /><Skeleton className="h-11 w-full rounded-lg" />
          <Skeleton className="h-4 w-36" /><Skeleton className="h-11 w-full rounded-lg" />
          <Skeleton className="mt-2 h-11 w-full rounded-lg" />
        </div>
      </AuthShell>
    );
  }

  if (phase.name === "invalid") {
    return (
      <AuthShell title="This reset link cannot be used">
        <div className="flex flex-col items-start gap-5">
          <StateMark tone="err" icon={<Link2Off size={22} />} />
          <p className="text-[14px] leading-6 text-[var(--muted)]">{phase.message}</p>
          {status.password_reset
            ? <Button variant="primary" href="/forgot-password" className={AUTH_BUTTON}>Request a new link</Button>
            : <AuthAlert tone="info">Password reset by email is not set up. Ask your administrator for a new link.</AuthAlert>}
          <Button href="/login" className={AUTH_BUTTON_QUIET}>Back to sign in</Button>
        </div>
      </AuthShell>
    );
  }

  if (phase.name === "done") {
    return (
      <AuthShell title="Password updated">
        <div className="flex flex-col items-start gap-5">
          <StateMark tone="ok" />
          <p className="text-[14px] leading-6 text-[var(--muted)]">Your password has been changed. Sign in with the new one. If your account uses a second step, you will be asked for it as usual.</p>
          <Button variant="primary" href="/login" className={AUTH_BUTTON}>Sign in</Button>
        </div>
      </AuthShell>
    );
  }

  return (
    <AuthShell title="Choose a new password" subtitle={phase.hint ? <>For the account <span className="font-medium text-[var(--text)]">{phase.hint}</span></> : undefined}>
      <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (valid && !busy) void submit(); }}>
        {error && <AuthAlert>{error}</AuthAlert>}
        <PasswordField label="New password" name="new-password" autoComplete="new-password" autoFocus meter value={password} onChange={setPassword} onCheck={setCheck}
          hint={`At least ${status.password_policy.min_length} characters${status.password_policy.require_complexity ? ", mixing letters, numbers and symbols" : ""}.`} />
        <PasswordField label="Repeat new password" name="confirm-password" autoComplete="new-password" value={again} onChange={setAgain} error={mismatch ? "Passwords do not match" : undefined} />
        <Button type="submit" variant="primary" loading={busy} disabled={!valid} className={`${AUTH_BUTTON} mt-1`}>{busy ? "Saving" : "Set new password"}</Button>
      </form>
    </AuthShell>
  );
}
