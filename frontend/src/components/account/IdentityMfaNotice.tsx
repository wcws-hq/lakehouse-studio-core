// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ShieldCheck } from "lucide-react";
import { useState } from "react";
import SecuritySection from "@/components/admin/SecuritySection";
import { useAuth } from "@/components/auth/session";
import { Button } from "@/components/shell/Button";

/** Shown by the AuthGate instead of the app when the account requires a second factor and the signed-in user has none. The workspace
 *  API refuses their requests until they set one up (authenticator app or passkey), so this page offers exactly that and a way out. */
export default function IdentityMfaNotice() {
  const { status, refresh, signOut } = useAuth();
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const stillRequired = checked && status.user?.mfa_enrollment_required === true;

  async function proceed() {
    setBusy(true);
    try { await refresh(); setChecked(true); } finally { setBusy(false); }
  }

  return (
    <main className="flex min-h-0 flex-1 justify-center overflow-auto px-6 py-12">
      <div className="w-full max-w-[703px]">
        <div className="flex items-center gap-3">
          <ShieldCheck size={28} className="text-[var(--muted)]" aria-hidden />
          <h1 className="text-[22px] font-semibold leading-7">Set up a second factor to continue</h1>
        </div>
        <p className="mt-2 text-[13px] leading-5 text-[var(--muted)]">
          Your account administrator requires a second factor when you sign in{status.user ? ` as ${status.user.username}` : ""}. Add an authenticator app or a passkey below, then continue. Until you do, workspaces stay closed to you.
        </p>
        <div className="mt-6"><SecuritySection /></div>
        {stillRequired && <p role="alert" className="mt-4 text-[13px] text-[var(--err)]">No second factor is set up yet. Add an authenticator app or a passkey first.</p>}
        <div className="mt-6 flex gap-2">
          <Button variant="primary" loading={busy} onClick={() => void proceed()}>Continue</Button>
          <Button onClick={() => void signOut()}>Sign out</Button>
        </div>
      </div>
    </main>
  );
}
