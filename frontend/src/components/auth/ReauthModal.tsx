// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import Link from "next/link";
import { KeyRound, LockKeyhole } from "lucide-react";
import { ApiError, api } from "@/app/lib";
import { PASSKEYS_UNSUPPORTED, getPasskey, passkeyError, passkeysSupported } from "@/components/admin/passkeys";
import { Button } from "@/components/shell/Button";
import { joinDialogStack } from "@/components/shell/Dialog";
import { AuthAlert } from "./AuthAlert";
import { AUTH_BUTTON, AUTH_BUTTON_QUIET, AUTH_TEXT_BUTTON } from "./authStyles";
import { MfaStep, mfaSubtitle, type CodeMode } from "./login/MfaStep";
import { PasskeyDialog } from "./login/PasskeyDialog";
import { oidcLoginUrl, samlLoginUrl } from "./login/EmailStep";
import { OrDivider } from "./login/parts";
import type { LoginResponse, MfaChallenge, SignedInUser } from "./login/types";
import { formatCountdown, useLock } from "./login/useLock";
import { safeNext } from "./next";
import { PasswordField } from "./PasswordField";
import { StateMark } from "./StateMark";
import type { AuthStatus, SessionUser } from "./session";
import { brandStyle, useBranding } from "./useBranding";

const FOCUSABLE = "a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex='-1'])";
const SIGN_IN_EXPIRED = /enter your password again/i;

/**
 * Shown over the app when the session ended (timeout, revoked elsewhere, signed out in another tab). The page underneath stays mounted, so an
 * editor with unsaved work keeps it; signing the same user back in simply lets the app carry on. It cannot be dismissed.
 */
export default function ReauthModal({ user, status, onSignedIn }: { user: SessionUser; status: AuthStatus; onSignedIn: () => Promise<void> }) {
  const { accent } = useBranding();
  const panel = useRef<HTMLDivElement>(null);
  const lock = useLock();
  const [step, setStep] = useState<"password" | "mfa">("password");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [challenge, setChallenge] = useState<MfaChallenge | null>(null);
  const [mode, setMode] = useState<CodeMode>("totp");
  const [code, setCode] = useState("");
  const [trust, setTrust] = useState(false);
  const [passkeyOpen, setPasskeyOpen] = useState(false);
  const locked = lock.locked;
  const here = typeof window === "undefined" ? "/" : safeNext(window.location.pathname + window.location.search);

  // Focus moves into the dialog and stays there (the app behind it is not reachable); the sticky toasts stay usable.
  useEffect(() => {
    const el = panel.current;
    if (!el) return;
    const before = document.activeElement as HTMLElement | null;
    const leave = joinDialogStack(el); // a dialog the user had open keeps its text but stops answering Escape and Tab while this prompt is on top
    (el.querySelector<HTMLElement>("input:not([type=hidden]):not([readonly])") ?? el).focus(); // the password, not the readonly username field that lets the browser offer saved passwords
    const key = (e: KeyboardEvent) => {
      if (e.key !== "Tab" || !el.contains(document.activeElement)) return;
      const f = [...el.querySelectorAll<HTMLElement>(FOCUSABLE)];
      if (!f.length) return;
      const i = f.indexOf(document.activeElement as HTMLElement);
      if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
      else if (!e.shiftKey && i === f.length - 1) { e.preventDefault(); f[0].focus(); }
    };
    const focusIn = (e: FocusEvent) => {
      const t = e.target as Element | null;
      if (!t || el.contains(t) || t.closest("[role=dialog], [data-toaster]")) return;
      (el.querySelector<HTMLElement>(FOCUSABLE) ?? el).focus();
    };
    document.addEventListener("keydown", key);
    document.addEventListener("focusin", focusIn);
    return () => { document.removeEventListener("keydown", key); document.removeEventListener("focusin", focusIn); leave(); before?.focus?.(); };
  }, []);

  function fail(e: unknown) {
    if (e instanceof ApiError && e.status === 429 && e.retryAfter) { setError(null); lock.lock(e.retryAfter); return; }
    setError((e as Error).message);
  }

  async function submitPassword() {
    setBusy(true);
    setError(null);
    try {
      const res = await api<LoginResponse>("/api/auth/login", { method: "POST", quiet: true, body: JSON.stringify({ username: user.username, password }) });
      if (res.mfa_required) {
        setChallenge({ token: res.mfa_token, methods: res.methods, canTrustDevice: !!res.can_trust_device });
        setMode(res.methods.includes("totp") ? "totp" : "recovery");
        setCode("");
        setPassword("");
        setStep("mfa");
      } else {
        await onSignedIn();
      }
    } catch (e) {
      fail(e);
    }
    setBusy(false);
  }

  function mfaFailed(e: unknown, expired: boolean) {
    if (expired) { setStep("password"); setPassword(""); setChallenge(null); }
    setCode("");
    fail(e);
  }

  async function submitCode(value: string) {
    if (!challenge) return;
    setBusy(true);
    setError(null);
    try {
      await api("/api/auth/login/mfa", { method: "POST", quiet: true, body: JSON.stringify({ mfa_token: challenge.token, code: value, ...(challenge.canTrustDevice ? { trust_device: trust } : {}) }) });
      await onSignedIn();
    } catch (e) {
      mfaFailed(e, e instanceof ApiError && e.status === 401 && e.message !== "That code is not valid");
    }
    setBusy(false);
  }

  async function submitMfaPasskey() {
    if (!challenge) return;
    setBusy(true);
    setError(null);
    try {
      if (!passkeysSupported()) throw new Error(PASSKEYS_UNSUPPORTED);
      const { options, token } = await api<{ options: unknown; token: string }>("/api/auth/login/passkey/options", { method: "POST", quiet: true, body: JSON.stringify({ mfa_token: challenge.token }) });
      let credential: unknown;
      try { credential = await getPasskey(options); } catch (e) { throw new Error(passkeyError(e)); }
      await api("/api/auth/login/passkey", { method: "POST", quiet: true, body: JSON.stringify({ mfa_token: challenge.token, token, credential, ...(challenge.canTrustDevice ? { trust_device: trust } : {}) }) });
      await onSignedIn();
    } catch (e) {
      mfaFailed(e, e instanceof ApiError && e.status === 401 && SIGN_IN_EXPIRED.test(e.message));
    }
    setBusy(false);
  }

  /** A passkey sign in picks the account from the passkey; if it is somebody else the page is reloaded so nothing of the previous user stays on screen. */
  async function passkeySignedIn(who: SignedInUser) {
    setPasskeyOpen(false);
    if (who.id && who.id !== user.id) { window.location.replace("/"); return; }
    await onSignedIn();
  }

  const idps = (status.sso.enabled ? 1 : 0) + status.saml.length;
  const passkeyButton = status.methods.passkey && passkeysSupported();
  if (typeof document === "undefined") return null;

  return createPortal(
    // Same layer as the app's dialogs (z-70): a later portal paints over an earlier one, so a dialog that is open when the session ends cannot cover this prompt.
    <div className="ls-fade fixed inset-0 z-[70] flex items-start justify-center overflow-y-auto bg-[var(--overlay)] px-4 py-[8vh] backdrop-blur-[6px]">
      <div ref={panel} role="dialog" aria-modal="true" aria-labelledby="reauth-title" tabIndex={-1} style={brandStyle(accent)}
        className="ls-auth-scope ls-auth-card w-full max-w-[420px] p-6 outline-none sm:p-8">
        <div className="flex items-start gap-4">
          <StateMark tone="warn" size={44} icon={<LockKeyhole size={20} />} />
          <div className="min-w-0">
            <h2 id="reauth-title" className="text-[18px] font-semibold leading-6 tracking-[-0.015em]">{step === "mfa" ? "Two-step verification" : "Your session has ended"}</h2>
            <p className="mt-1 break-words text-[13px] leading-5 text-[var(--muted)]">
              {step === "mfa" && challenge ? mfaSubtitle(challenge) : <>Sign in again as <span className="font-medium text-[var(--text)]">{user.display_name || user.username}</span> to keep going. This page stays open, so unsaved work is kept.</>}
            </p>
          </div>
        </div>

        <div className="mt-6 flex flex-col gap-4">
          {locked ? (
            <AuthAlert>
              <span className="block font-medium">Sign in temporarily locked</span>
              Too many attempts. Please wait <span aria-hidden className="tnum font-medium">{formatCountdown(lock.remaining)}</span><span className="sr-only">a moment</span> before trying again.
            </AuthAlert>
          ) : lock.released ? <AuthAlert tone="info">You can try again now.</AuthAlert> : error ? <AuthAlert>{error}</AuthAlert> : null}

          {step === "password" && user.has_password && (
            <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (!busy && !locked && password) void submitPassword(); }}>
              <input type="text" name="username" autoComplete="username" value={user.username} readOnly tabIndex={-1} aria-hidden className="sr-only" />
              <PasswordField label="Password" name="password" autoComplete="current-password" autoFocus value={password} onChange={setPassword} disabled={locked} />
              <Button type="submit" variant="primary" loading={busy} disabled={!password || locked} className={AUTH_BUTTON}>{busy ? "Signing in" : "Sign in"}</Button>
            </form>
          )}
          {step === "mfa" && challenge && (
            <MfaStep challenge={challenge} mode={mode} onMode={setMode} code={code} onCode={setCode} trust={trust} onTrust={setTrust} busy={busy} disabled={locked}
              onSubmit={(c) => void submitCode(c)} onPasskey={() => void submitMfaPasskey()} />
          )}

          {step === "password" && (passkeyButton || idps > 0) && (
            <>
              {user.has_password && <OrDivider />}
              {passkeyButton && <Button onClick={() => setPasskeyOpen(true)} disabled={locked} icon={<KeyRound className="text-[var(--muted)]" />} className={AUTH_BUTTON_QUIET}>Use a passkey</Button>}
              {status.sso.enabled && <Button href={oidcLoginUrl(here)} icon={<KeyRound className="text-[var(--muted)]" />} className={AUTH_BUTTON_QUIET}>Sign in with {status.sso.name}</Button>}
              {status.saml.map((c) => <Button key={c.id} href={samlLoginUrl(c.id, here)} icon={<KeyRound className="text-[var(--muted)]" />} className={AUTH_BUTTON_QUIET}>Sign in with {c.name}</Button>)}
              {idps > 0 && <p className="text-[12px] leading-5 text-[var(--muted)]">Signing in with an identity provider leaves this page. Unsaved work in this tab will be lost.</p>}
            </>
          )}
        </div>

        <div className="mt-5 flex flex-col items-start border-t border-[var(--divider)] pt-3">
          <Link href={`/login?next=${encodeURIComponent(here)}`} className={`${AUTH_TEXT_BUTTON} -ml-2`}>Sign in as someone else</Link>
          <p className="text-[12px] leading-5 text-[var(--muted)]">This leaves the page, so unsaved work in this tab will be lost.</p>
        </div>
      </div>
      {passkeyOpen && <PasskeyDialog onClose={() => setPasskeyOpen(false)} onSignedIn={passkeySignedIn} />}
    </div>,
    document.body,
  );
}
