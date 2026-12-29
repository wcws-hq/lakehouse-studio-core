// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Button } from "@/components/shell/Button";
import { AuthAlert } from "./AuthAlert";
import AuthShell from "./AuthShell";
import { AUTH_BUTTON, AUTH_BUTTON_QUIET } from "./authStyles";
import { PasswordField, type PasswordCheck } from "./PasswordField";
import { useAuth } from "./session";

/** Shown by the AuthGate instead of the app while an administrator requires this user to choose a new password. */
export default function ForcedPasswordChange() {
  const { status, refresh, signOut } = useAuth();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [check, setCheck] = useState<PasswordCheck | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const mismatch = again !== "" && again !== next;
  const sameAsOld = next !== "" && next === current;
  const valid = current !== "" && next !== "" && again === next && !sameAsOld && check?.ok !== false;

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      await api("/api/auth/password", { method: "PUT", quiet: true, body: JSON.stringify({ current_password: current, new_password: next }) });
      await refresh();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }

  return (
    <AuthShell title="Choose a new password to continue" subtitle="An administrator asked you to change your password before you use the workspace."
      footer={<span>Signed in as <span className="font-medium text-[var(--text)]">{status.user?.username}</span></span>}>
      <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (valid && !busy) void submit(); }}>
        {error && <AuthAlert>{error}</AuthAlert>}
        {/* A hidden username lets password managers store the new password for the right account. */}
        <input type="text" name="username" autoComplete="username" value={status.user?.username ?? ""} readOnly tabIndex={-1} aria-hidden className="sr-only" />
        <PasswordField label="Current password" name="current-password" autoComplete="current-password" autoFocus value={current} onChange={(v) => { setCurrent(v); setError(null); }} />
        <PasswordField label="New password" name="new-password" autoComplete="new-password" meter email={status.user?.username} value={next} onChange={(v) => { setNext(v); setError(null); }} onCheck={setCheck}
          error={sameAsOld ? "Choose a password you have not used here before" : undefined}
          hint={`At least ${status.password_policy.min_length} characters${status.password_policy.require_complexity ? ", mixing letters, numbers and symbols" : ""}.`} />
        <PasswordField label="Repeat new password" name="confirm-password" autoComplete="new-password" value={again} onChange={(v) => { setAgain(v); setError(null); }} error={mismatch ? "Passwords do not match" : undefined} />
        <div className="flex flex-col gap-2.5 pt-1">
          <Button type="submit" variant="primary" loading={busy} disabled={!valid} className={AUTH_BUTTON}>{busy ? "Saving" : "Change password and continue"}</Button>
          <Button onClick={() => void signOut()} disabled={busy} className={AUTH_BUTTON_QUIET}>Sign out</Button>
        </div>
      </form>
    </AuthShell>
  );
}
