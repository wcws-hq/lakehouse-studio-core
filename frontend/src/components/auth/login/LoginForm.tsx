// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { ApiError, api } from "@/app/lib";
import { PASSKEYS_UNSUPPORTED, getPasskey, passkeyError, passkeysSupported } from "@/components/admin/passkeys";
import { Spinner } from "@/components/shell/Spinner";
import { AuthAlert } from "../AuthAlert";
import AuthShell from "../AuthShell";
import { AUTH_LINK, AUTH_TEXT_BUTTON } from "../authStyles";
import { useLastSignIn, writeLastSignIn } from "../lastSignIn";
import { safeNext } from "../next";
import { routeAfterSignIn } from "../postLogin";
import { useAuth } from "../session";
import { setupPromptDue } from "../setupPrompt";
import { useBranding } from "../useBranding";
import { EmailStep, oidcLoginUrl, samlLoginUrl } from "./EmailStep";
import { MfaStep, mfaSubtitle, type CodeMode } from "./MfaStep";
import { PasskeyDialog } from "./PasskeyDialog";
import { PasswordStep } from "./PasswordStep";
import type { IdpConnection, LoginResponse, MfaChallenge, SignedInUser } from "./types";
import { useConditionalPasskey } from "./useConditionalPasskey";
import { formatCountdown, useLock } from "./useLock";

type Step = "email" | "password" | "mfa";

const INVALID_CODE = "That code is not valid";
const SIGN_IN_EXPIRED = /enter your password again/i;

function Working({ children }: { children: string }) {
  return (
    <div role="status" className="flex min-h-[220px] flex-col items-center justify-center gap-4 text-[var(--muted)]">
      <Spinner size={28} label={children} />
      <p className="text-[14px]">{children}</p>
    </div>
  );
}

/** The sign-in flow: email, then password, then a second factor when the account has one. Passkeys and identity providers are alternatives on the first step. */
export default function LoginForm() {
  const { status, refresh } = useAuth();
  const { product_name } = useBranding();
  const router = useRouter();
  const params = useSearchParams();
  const next = safeNext(params.get("next"));
  const last = useLastSignIn();
  const lock = useLock();
  const routed = useRef(false);

  const [typedEmail, setTypedEmail] = useState<string | null>(null);
  const [password, setPassword] = useState("");
  const [step, setStep] = useState<Step>("email");
  const [error, setError] = useState<string | null>(params.get("error"));
  const [busy, setBusy] = useState(false);
  const [challenge, setChallenge] = useState<MfaChallenge | null>(null);
  const [mode, setMode] = useState<CodeMode>("totp");
  const [code, setCode] = useState("");
  const [trust, setTrust] = useState(false);
  const [passkeyOpen, setPasskeyOpen] = useState(false);
  const [breakGlass, setBreakGlass] = useState(false);
  const [redirecting, setRedirecting] = useState<{ name: string; href: string } | null>(null);

  const email = (typedEmail ?? last?.email ?? "").trim();
  const passwordEnabled = status.methods.password || breakGlass;
  const passkeyButton = status.methods.passkey && passkeysSupported();
  const locked = lock.locked;

  useEffect(() => {
    if (status.setup_required) router.replace("/setup"); // the first-run owner account is created on the setup page
  }, [status.setup_required, router]);

  useEffect(() => {
    // Signed in (just now, or the page was opened while signed in): go where the workspaces say. The first-run wizard, when due, is the gate's job.
    if (!status.authenticated || routed.current || setupPromptDue(status)) return;
    routed.current = true;
    if (status.user?.password_change_required) { router.replace(next); return; } // the gate shows the forced change screen there
    void routeAfterSignIn(router, next);
  }, [status, next, router]);

  useConditionalPasskey({
    enabled: step === "email" && status.methods.passkey && !passkeyOpen && !locked && !redirecting && !status.authenticated && !status.setup_required,
    onSignedIn: (user) => { writeLastSignIn({ method: "passkey", email: user.username }); void refresh(); },
    onFailed: setError,
  });

  /** A 429 starts the countdown (the form stays paused until it ends); anything else is shown as the server worded it. */
  function fail(e: unknown) {
    if (e instanceof ApiError && e.status === 429 && e.retryAfter) { setError(null); lock.lock(e.retryAfter); return; }
    setError((e as Error).message);
  }

  function reset() {
    setStep("email");
    setPassword("");
    setCode("");
    setChallenge(null);
    setError(null);
    setTrust(false);
  }

  function redirectToIdp(conn: IdpConnection, who: string) {
    const href = conn.kind === "saml" ? samlLoginUrl(conn.id, next) : oidcLoginUrl(next);
    writeLastSignIn({ method: conn.kind === "saml" ? `saml:${conn.id}` : "oidc", email: who });
    setRedirecting({ name: conn.name, href });
    window.location.assign(href);
  }

  /** Home realm discovery: an address whose domain belongs to an identity provider goes straight there. */
  async function continueWithEmail() {
    if (!email) { setError("Enter your email address"); return; }
    setBusy(true);
    setError(null);
    try {
      if (email.includes("@")) {
        const found = await api<{ connection: IdpConnection | null }>(`/api/auth/discover?email=${encodeURIComponent(email)}`, { quiet: true });
        if (found.connection) { redirectToIdp(found.connection, email); return; }
      }
      if (passwordEnabled) setStep("password");
      else setError("No single sign-on is set up for that address. Use a passkey, or ask your administrator how to sign in.");
    } catch (e) {
      fail(e);
    }
    setBusy(false);
  }

  async function submitPassword() {
    setBusy(true);
    setError(null);
    try {
      const res = await api<LoginResponse>("/api/auth/login", { method: "POST", quiet: true, body: JSON.stringify({ username: email, password }) });
      if (res.mfa_required) {
        setChallenge({ token: res.mfa_token, methods: res.methods, canTrustDevice: !!res.can_trust_device });
        setMode(res.methods.includes("totp") ? "totp" : "recovery");
        setCode("");
        setTrust(false);
        setPassword("");
        setStep("mfa");
      } else {
        writeLastSignIn({ method: "password", email });
        await refresh();
      }
    } catch (e) {
      fail(e);
    }
    setBusy(false);
  }

  /** When the sign-in step expired the password has to be entered again; a wrong code or passkey keeps the token usable. */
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
      writeLastSignIn({ method: "password", email });
      await refresh();
    } catch (e) {
      mfaFailed(e, e instanceof ApiError && e.status === 401 && (e.message !== INVALID_CODE));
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
      writeLastSignIn({ method: "password", email });
      await refresh();
    } catch (e) {
      mfaFailed(e, e instanceof ApiError && e.status === 401 && SIGN_IN_EXPIRED.test(e.message));
    }
    setBusy(false);
  }

  if (status.setup_required) return <AuthShell title="Setting up"><Working>Opening setup</Working></AuthShell>;
  if (status.authenticated) return <AuthShell title="Signed in"><Working>Taking you to your workspace</Working></AuthShell>;
  if (redirecting) {
    return (
      <AuthShell title={`Redirecting to ${redirecting.name}`} subtitle="You will sign in with your organization.">
        <Working>{`Redirecting to ${redirecting.name}`}</Working>
        <p className="text-center text-[12px] text-[var(--muted)]">Nothing happening? <a href={redirecting.href} className={AUTH_LINK}>Continue to {redirecting.name}</a></p>
      </AuthShell>
    );
  }

  const title = step === "mfa" ? "Two-step verification" : step === "password" ? "Enter your password" : "Sign in";
  const subtitle = step === "mfa" && challenge ? mfaSubtitle(challenge) : step === "password" ? email : `Continue to ${product_name}`;

  return (
    <AuthShell title={title} subtitle={subtitle}
      footer={step !== "email" ? <button type="button" className={AUTH_TEXT_BUTTON} onClick={reset}>Use a different account</button> : status.public_site === false ? undefined : (
        <p>No account? <Link href="/forewarden#request-access" className={AUTH_TEXT_BUTTON}>Request access</Link></p>
      )}>
      <div className="flex min-h-[260px] flex-col gap-4">
        {locked ? (
          <AuthAlert>
            <span className="block font-medium">Sign in temporarily locked</span>
            Too many attempts. Please wait <span aria-hidden className="tnum font-medium">{formatCountdown(lock.remaining)}</span><span className="sr-only">a moment</span> before trying again.
          </AuthAlert>
        ) : lock.released ? (
          <AuthAlert tone="info">You can try again now.</AuthAlert>
        ) : error ? (
          <AuthAlert>{error}</AuthAlert>
        ) : null}
        <div key={step} className="ls-auth-step">
          {step === "email" && (
            <EmailStep status={status} email={typedEmail ?? last?.email ?? ""} onEmail={setTypedEmail} busy={busy} disabled={locked} passwordEnabled={passwordEnabled}
              passkeyButton={passkeyButton} last={last} next={next} onSubmit={() => void continueWithEmail()} onPasskey={() => { setError(null); setPasskeyOpen(true); }}
              onIdp={(method) => writeLastSignIn({ method, email })} breakGlass={breakGlass} onBreakGlass={() => setBreakGlass((v) => !v)} />
          )}
          {step === "password" && (
            <PasswordStep email={email} password={password} onPassword={setPassword} busy={busy} disabled={locked} resetByEmail={status.password_reset}
              onChangeEmail={reset} onSubmit={() => void submitPassword()} />
          )}
          {step === "mfa" && challenge && (
            <MfaStep challenge={challenge} mode={mode} onMode={setMode} code={code} onCode={setCode} trust={trust} onTrust={setTrust} busy={busy} disabled={locked}
              onSubmit={(c) => void submitCode(c)} onPasskey={() => void submitMfaPasskey()} />
          )}
        </div>
      </div>
      {passkeyOpen && (
        <PasskeyDialog onClose={() => setPasskeyOpen(false)}
          onSignedIn={async (user: SignedInUser) => { writeLastSignIn({ method: "passkey", email: user.username }); setPasskeyOpen(false); await refresh(); }} />
      )}
    </AuthShell>
  );
}
