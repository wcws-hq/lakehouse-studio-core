// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useSyncExternalStore } from "react";

/**
 * Remembers how this browser signed in last, so the sign-in page can mark that method ("Last used") and pre-fill the email.
 * It is a convenience stored on the device (not user data: it survives sign out), never a credential.
 */
const KEY = "ls-last-signin";
const EVENT = "ls-last-signin-change";

/** "password", "passkey", "oidc" or "saml:<connection id>". */
export type LastSignIn = { method: string; email?: string };

function parse(raw: string | null): LastSignIn | null {
  if (!raw) return null;
  try {
    const v = JSON.parse(raw) as Partial<LastSignIn>;
    if (typeof v.method !== "string" || !v.method) return null;
    return { method: v.method, email: typeof v.email === "string" ? v.email : undefined };
  } catch {
    return null;
  }
}

function rawValue(): string | null {
  try { return window.localStorage.getItem(KEY); } catch { return null; }
}

export function readLastSignIn(): LastSignIn | null {
  return parse(rawValue());
}

export function writeLastSignIn(value: LastSignIn): void {
  try {
    window.localStorage.setItem(KEY, JSON.stringify({ method: value.method, email: value.email?.trim() || undefined }));
    window.dispatchEvent(new Event(EVENT));
  } catch { /* storage unavailable: the badge just does not appear next time */ }
}

function subscribe(onChange: () => void): () => void {
  window.addEventListener("storage", onChange);
  window.addEventListener(EVENT, onChange);
  return () => { window.removeEventListener("storage", onChange); window.removeEventListener(EVENT, onChange); };
}

/** The remembered sign-in (null on the server render and when nothing is stored). */
export function useLastSignIn(): LastSignIn | null {
  const raw = useSyncExternalStore(subscribe, rawValue, () => null);
  return useMemo(() => parse(raw), [raw]);
}
