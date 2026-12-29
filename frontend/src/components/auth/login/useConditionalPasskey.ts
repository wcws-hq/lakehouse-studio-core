// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef } from "react";
import { ApiError, api } from "@/app/lib";
import { conditionalPasskeysAvailable, getPasskey } from "@/components/admin/passkeys";
import type { SignedInUser } from "./types";

/**
 * Passkey autofill: while `enabled`, the browser offers the user's passkeys in the suggestions of the email field (it needs
 * `autocomplete="username webauthn"`). Picking one signs the user in. The request is cancelled when `enabled` turns false or the page unmounts.
 * Browser side failures are ignored (autofill is a bonus); a refusal from the server is reported through `onFailed`.
 */
export function useConditionalPasskey({ enabled, onSignedIn, onFailed }: { enabled: boolean; onSignedIn: (user: SignedInUser) => void; onFailed: (message: string) => void }) {
  const handlers = useRef({ onSignedIn, onFailed });
  useEffect(() => { handlers.current = { onSignedIn, onFailed }; });

  useEffect(() => {
    if (!enabled) return;
    const ctrl = new AbortController();
    void (async () => {
      try {
        if (!(await conditionalPasskeysAvailable()) || ctrl.signal.aborted) return;
        const { options, token } = await api<{ options: unknown; token: string }>("/api/auth/passkey/signin/options", { method: "POST", quiet: true, body: JSON.stringify({}) });
        if (ctrl.signal.aborted) return;
        const credential = await getPasskey(options, { conditional: true, signal: ctrl.signal });
        if (ctrl.signal.aborted) return;
        const user = await api<SignedInUser>("/api/auth/passkey/signin", { method: "POST", quiet: true, body: JSON.stringify({ token, credential }) });
        handlers.current.onSignedIn(user);
      } catch (e) {
        if (ctrl.signal.aborted) return;
        if (e instanceof ApiError && e.status !== 0) handlers.current.onFailed(e.message);
      }
    })();
    return () => ctrl.abort();
  }, [enabled]);
}
