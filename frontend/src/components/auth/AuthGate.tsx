// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { usePathname, useRouter, useSelectedLayoutSegment } from "next/navigation";
import { API, api } from "@/app/lib";
import { diag } from "@/lib/diagnostics";
import { Spinner } from "@/components/shell/Spinner";
import { WifiOff } from "lucide-react";
import { Button } from "@/components/shell/Button";
import { EmptyState } from "@/components/shell/EmptyState";
import { IconTile } from "@/components/shell/IconTile";
import { AppFrame } from "@/components/shell/AppFrame";
import { ErrorBoundary } from "@/components/shell/ErrorBoundary";
import NotificationToaster from "@/components/notify/NotificationToaster";
import IdentityMfaNotice from "@/components/account/IdentityMfaNotice";
import ForcedPasswordChange from "./ForcedPasswordChange";
import ReauthModal from "./ReauthModal";
import SessionWatcher from "./SessionWatcher";
import { isChromelessPath, isLandingSegment, isPublicPath } from "./paths";
import { OnboardingProvider } from "@/components/onboarding/OnboardingProvider";
import { AuthContext, UNAUTHORIZED_EVENT, type AuthStatus } from "./session";
import { markSetupPrompted, resetSetupPrompt, setupPromptDue } from "./setupPrompt";
import { adoptUser, clearUserStorage } from "./userStorage";

function Centered({ children }: { children: ReactNode }) {
  return <div className="flex h-full flex-1 items-center justify-center text-[var(--muted)]">{children}</div>;
}

type IdpLogout = { method: "GET"; url: string } | { method: "POST"; url: string; fields: Record<string, string> };

/** Hands the browser to the identity provider's logout endpoint (a redirect, or an auto-submitted form for the POST binding). */
function sendIdpLogout(msg: IdpLogout) {
  if (msg.method === "GET") { window.location.assign(msg.url); return; }
  const form = document.createElement("form");
  form.method = "post";
  form.action = msg.url;
  for (const [name, value] of Object.entries(msg.fields)) {
    const input = document.createElement("input");
    input.type = "hidden";
    input.name = name;
    input.value = value;
    form.appendChild(input);
  }
  document.body.appendChild(form);
  form.submit();
}

/**
 * Decides what the app shows: a public page (sign in, setup, invite, password reset, signed out) without app chrome, the app itself, or a wait/error state.
 * The shell (top bar and sidebar) is passed in from the server layout and only rendered for signed-in users on pages that have chrome.
 *
 * A session that ends while the app is open (idle timeout, revoked elsewhere) does not navigate away: the app stays mounted, with its unsaved
 * work, behind a sign-in dialog for the same user. During that time the context keeps the last signed-in status so pages never see a missing user.
 */
export default function AuthGate({ header, sidebar, children }: { header: ReactNode; sidebar: ReactNode; children: ReactNode }) {
  const path = usePathname();
  const router = useRouter();
  const landing = isLandingSegment(useSelectedLayoutSegment());
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reauth, setReauth] = useState(false);
  const known = useRef<AuthStatus | null>(null); // the status the app is showing, readable from callbacks
  const leaving = useRef(false); // an explicit sign out is in progress: the end of the session is expected
  const checking = useRef(false);

  const refresh = useCallback(async () => {
    try {
      const next = await api<AuthStatus>("/api/auth/status");
      const prev = known.current;
      if (prev?.authenticated && prev.user && !next.authenticated && next.mode === "enabled" && !leaving.current) {
        setReauth(true); // keep the app and its last status; the dialog asks the user to sign in again
        setError(null);
        return;
      }
      if (prev?.user && next.user && next.authenticated && prev.user.id !== next.user.id) { window.location.reload(); return; } // another account signed in elsewhere: start clean
      if (next.authenticated && next.user) {
        leaving.current = false;
        adoptUser(next.user.id); // before the app renders, so a different user never sees the previous user's stored data
      }
      known.current = next;
      setStatus(next);
      setReauth(false);
      setError(null);
    } catch (e) {
      if (!known.current) setError((e as Error).message); // a blip while the app is open must not replace it with an error page
    }
  }, []);

  useEffect(() => {
    // initial session lookup
    // eslint-disable-next-line react-hooks/set-state-in-effect
    refresh();
  }, [refresh]);

  useEffect(() => {
    const onUnauthorized = () => {
      if (checking.current) return; // a burst of failed requests asks once
      checking.current = true;
      void refresh().finally(() => { checking.current = false; });
    };
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, [refresh]);

  const signOut = useCallback(async (opts?: { everywhere?: boolean }) => {
    leaving.current = true; // also for "sign out everywhere": the end of this session is the user's own act, not a session that ran out
    try {
      const res = await api<{ ok: true; idp_logout?: IdpLogout }>(opts?.everywhere ? "/api/auth/sessions/revoke-all" : "/api/auth/logout", { method: "POST" });
      clearUserStorage();
      resetSetupPrompt();
      if (res.idp_logout) { sendIdpLogout(res.idp_logout); return; } // best-effort SAML single logout: the identity provider ends its session and sends the browser back
      router.replace("/logged-out");
      await refresh();
    } catch {
      leaving.current = false; // the sign-out failed and `api` has already told the person why (a toast): they are still signed in, and no caller has anything to add
    }
  }, [refresh, router]);

  const publicPage = isPublicPath(path);
  const ctx = useMemo(() => (status ? { status, refresh, signOut } : null), [status, refresh, signOut]);

  // diagnostics captures everything the workspace allows for a signed in person and crashes only for a visitor; it follows the session without a reload
  useEffect(() => {
    if (status) diag.setAuthenticated(status.authenticated && status.user !== null);
  }, [status]);

  useEffect(() => {
    if (!status || leaving.current) return;
    if (landing) {
      // the landing page is for visitors: a signed-in user goes to the app, and a workspace that still needs its owner goes to first-run setup
      if (status.authenticated) router.replace("/");
      else if (status.setup_required) router.replace("/login");
      return;
    }
    if (status.authenticated || publicPage) return;
    if (path === "/" && status.public_site !== false) { router.replace("/forewarden"); return; } // a visitor with an expired or missing session who opens the home address sees the public page, not the sign-in form (unless the site is off: then the sign-in form below)
    const here = window.location.pathname + window.location.search;
    router.replace(`/login?next=${encodeURIComponent(here)}`);
  }, [status, landing, publicPage, path, router]);

  useEffect(() => {
    // the owner is offered the first-run wizard once per sign in
    if (!status?.user || !setupPromptDue(status)) return;
    markSetupPrompted(status.user.id);
    if (path !== "/setup" && !path.startsWith("/setup/")) router.replace("/setup");
  }, [status, path, router]);

  // The landing page needs neither a session nor the app: it renders at once (it is also what the server sends for `/` to a visitor), with no shell, notification stream or session watcher.
  if (landing) return <Suspense fallback={null}>{children}</Suspense>;

  if (error) {
    return (
      <Centered>
        <EmptyState icon={<IconTile icon={<WifiOff />} hue="rose" size="lg" glow />} title="Cannot reach the Lakehouse Studio API"
          description={<>{error.replace(/\.$/, "")}. It should be running at {API}.</>}
          action={<Button variant="primary" onClick={refresh}>Try again</Button>} />
      </Centered>
    );
  }
  // eslint-disable-next-line react-hooks/refs -- ctx carries callbacks that read refs only when they are called, never during render
  if (!ctx) return <Centered><Spinner size={20} label="Loading" /></Centered>;

  return (
    <AuthContext.Provider value={ctx}>
      {publicPage ? (
        <Suspense fallback={null}>{children}</Suspense>
      ) : !status?.authenticated ? (
        <Centered><span className="inline-flex items-center gap-2"><Spinner size={16} label="Redirecting" />Redirecting to sign in...</span></Centered>
      ) : status.user?.password_change_required ? (
        <ForcedPasswordChange />
      ) : status.user?.mfa_enrollment_required ? (
        <IdentityMfaNotice />
      ) : isChromelessPath(path) ? (
        <Suspense fallback={null}>{children}</Suspense>
      ) : (
        <OnboardingProvider>
          <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-2 focus:z-[100] focus:rounded-md focus:border focus:border-[var(--line-strong)] focus:bg-[var(--raised)] focus:px-3 focus:py-1.5 focus:text-[var(--text)] focus:outline-2 focus:outline-[var(--focus)]">Skip to content</a>
          <ErrorBoundary name="topbar" variant="bar">{header}</ErrorBoundary>
          <AppFrame sidebar={sidebar}>{children}</AppFrame>
          <ErrorBoundary name="notifications" fallback={() => null}><NotificationToaster /></ErrorBoundary>
        </OnboardingProvider>
      )}
      {status?.authenticated && status.mode === "enabled" && !reauth && <SessionWatcher onExpired={refresh} />}
      {reauth && status?.user && <ReauthModal user={status.user} status={status} onSignedIn={refresh} />}
    </AuthContext.Provider>
  );
}
