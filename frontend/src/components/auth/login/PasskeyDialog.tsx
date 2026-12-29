// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { KeyRound } from "lucide-react";
import { api } from "@/app/lib";
import { PASSKEYS_UNSUPPORTED, getPasskey, passkeyError, passkeysSupported } from "@/components/admin/passkeys";
import { Button } from "@/components/shell/Button";
import { Dialog } from "@/components/shell/Dialog";
import { Spinner } from "@/components/shell/Spinner";
import { AuthAlert } from "../AuthAlert";
import { brandStyle, useBranding } from "../useBranding";
import type { SignedInUser } from "./types";

/**
 * "Use a passkey": runs the whole sign-in ceremony (options, browser prompt, verification) in a modal so the user sees what the browser is asking for.
 * `onSignedIn` runs once the server has created the session; the parent closes the dialog.
 */
export function PasskeyDialog({ onClose, onSignedIn }: { onClose: () => void; onSignedIn: (user: SignedInUser) => void | Promise<void> }) {
  const { accent } = useBranding();
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const signedIn = useRef(onSignedIn);
  useEffect(() => { signedIn.current = onSignedIn; });

  useEffect(() => {
    const ctrl = new AbortController();
    void (async () => {
      try {
        if (!passkeysSupported()) throw new Error(PASSKEYS_UNSUPPORTED);
        const { options, token } = await api<{ options: unknown; token: string }>("/api/auth/passkey/signin/options", { method: "POST", quiet: true, body: JSON.stringify({}) });
        let credential: unknown;
        try { credential = await getPasskey(options, { signal: ctrl.signal }); } catch (e) { throw new Error(passkeyError(e)); }
        if (ctrl.signal.aborted) return;
        const user = await api<SignedInUser>("/api/auth/passkey/signin", { method: "POST", quiet: true, body: JSON.stringify({ token, credential }) });
        await signedIn.current(user);
      } catch (e) {
        if (!ctrl.signal.aborted) setError((e as Error).message);
      }
    })();
    return () => ctrl.abort();
  }, [attempt]);

  return (
    <Dialog title="Sign in with a passkey" description="Follow the prompt from your browser or device." width={420} onClose={onClose}
      footer={<Button onClick={onClose}>Cancel</Button>}>
      <div className="ls-auth-scope flex min-h-[96px] flex-col justify-center gap-4" style={brandStyle(accent)}>
        {error ? (
          <>
            <AuthAlert>{error}</AuthAlert>
            <Button variant="primary" icon={<KeyRound />} onClick={() => { setError(null); setAttempt((a) => a + 1); }}>Try again</Button>
          </>
        ) : (
          <div role="status" className="flex items-center gap-3 text-[var(--muted)]">
            <Spinner size={18} label="Waiting for your passkey" />
            <span>Waiting for your passkey...</span>
          </div>
        )}
      </div>
    </Dialog>
  );
}
