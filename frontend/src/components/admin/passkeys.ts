// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Browser side of WebAuthn: the server speaks the JSON forms, the browser parses and serializes them. */

export function passkeysSupported(): boolean {
  return typeof window !== "undefined" && "PublicKeyCredential" in window && !!navigator.credentials
    && typeof PublicKeyCredential.parseCreationOptionsFromJSON === "function"
    && typeof PublicKeyCredential.parseRequestOptionsFromJSON === "function";
}

export const PASSKEYS_UNSUPPORTED = "This browser does not support passkeys. Use a current version of Chrome, Safari, Edge or Firefox.";

function requireSupport() {
  if (!passkeysSupported()) throw new Error(PASSKEYS_UNSUPPORTED);
}

function asCredential(cred: Credential | null): PublicKeyCredential {
  if (!(cred instanceof PublicKeyCredential)) throw new Error("The browser did not return a passkey. Try again.");
  return cred;
}

/** Ask the browser to create a passkey from server-provided creation options; resolves to the credential JSON. */
export async function createPasskey(options: unknown): Promise<unknown> {
  requireSupport();
  const publicKey = PublicKeyCredential.parseCreationOptionsFromJSON(options as PublicKeyCredentialCreationOptionsJSON);
  return asCredential(await navigator.credentials.create({ publicKey })).toJSON();
}

/**
 * Ask the browser to sign in with a passkey from server-provided request options; resolves to the credential JSON.
 * `conditional` runs the request as browser autofill (the passkey shows up in the suggestions of an input marked `autocomplete="... webauthn"`
 * and nothing is shown until the user picks one). `signal` cancels a pending request, for example when the page is left.
 */
export async function getPasskey(options: unknown, opts: { conditional?: boolean; signal?: AbortSignal } = {}): Promise<unknown> {
  requireSupport();
  const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(options as PublicKeyCredentialRequestOptionsJSON);
  const credential = await navigator.credentials.get({ publicKey, ...(opts.conditional ? { mediation: "conditional" as const } : {}), signal: opts.signal });
  return asCredential(credential).toJSON();
}

/** True when this browser can offer passkeys in an input's autofill list. */
export async function conditionalPasskeysAvailable(): Promise<boolean> {
  if (!passkeysSupported() || typeof PublicKeyCredential.isConditionalMediationAvailable !== "function") return false;
  try { return await PublicKeyCredential.isConditionalMediationAvailable(); } catch { return false; }
}

/** A plain-language message for a failed passkey prompt (cancelled prompts included). */
export function passkeyError(e: unknown): string {
  if (e instanceof DOMException) {
    if (e.name === "NotAllowedError" || e.name === "AbortError") return "The passkey prompt was cancelled or timed out. Try again.";
    if (e.name === "InvalidStateError") return "This device already has a passkey for this account.";
    if (e.name === "SecurityError") return "Passkeys are not available on this address. Open the app on its normal URL and try again.";
  }
  return e instanceof Error ? e.message : "Passkey request failed";
}
