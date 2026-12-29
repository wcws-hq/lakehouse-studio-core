// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { AppWindow, Link2Off } from "lucide-react";
import { api } from "@/app/lib";
import { Button } from "@/components/shell/Button";
import { Skeleton } from "@/components/shell/Skeleton";
import AuthShell from "../AuthShell";
import { AUTH_BUTTON, AUTH_BUTTON_QUIET } from "../authStyles";
import { StateMark } from "../StateMark";

type Scope = { id: string; label: string; description: string };
type Details = {
  client: { id: string; name: string };
  scopes: Scope[];
  redirect_uri: string;
  person: { username: string; display_name: string };
  expires_at: string;
  csrf: string;
};
type Phase =
  | { name: "loading" }
  | { name: "ready"; details: Details }
  | { name: "sending"; details: Details; decision: "allow" | "deny" }
  | { name: "sent"; decision: "allow" | "deny" }
  | { name: "failed"; message: string; mfa: boolean };

/** The server only ever answers a loopback address of this computer; a reply that says anything else is not followed. */
const LOOPBACK = /^http:\/\/(localhost|127\.0\.0\.1):[1-9][0-9]{0,4}\//;

/**
 * The consent step of "sign in with the browser" for the command line and the SDK. The person is already signed in (the app gate sends anyone else to the sign-in page
 * and back here), so Allow is backed by their own session. The page names the program and what it asks for, and Allow or Deny sends the browser to the program that is
 * listening on this computer.
 */
export default function AuthorizeApp() {
  const request = useSearchParams().get("request") ?? "";
  const [phase, setPhase] = useState<Phase>({ name: "loading" });
  const asked = useRef("");

  useEffect(() => {
    if (asked.current === request) return; // one read per request id: the page is the only place its secret is shown
    asked.current = request;
    if (!request) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setPhase({ name: "failed", message: "This address has no sign-in request in it. Start the sign-in again from the program.", mfa: false });
      return;
    }
    api<Details>(`/api/auth/oauth/requests/${encodeURIComponent(request)}`, { quiet: true })
      .then((details) => setPhase({ name: "ready", details }))
      .catch((e: Error & { status?: number }) => setPhase({ name: "failed", message: e.message, mfa: /second factor/i.test(e.message) }));
  }, [request]);

  const answer = useCallback((details: Details, decision: "allow" | "deny") => {
    setPhase({ name: "sending", details, decision });
    api<{ redirect_to: string }>(`/api/auth/oauth/requests/${encodeURIComponent(request)}/decision`, { method: "POST", quiet: true, body: JSON.stringify({ decision, csrf: details.csrf }) })
      .then((r) => {
        if (!LOOPBACK.test(r.redirect_to)) throw new Error("The server named an address that is not on this computer, so nothing was sent. Close this tab.");
        setPhase({ name: "sent", decision });
        window.location.assign(r.redirect_to);
      })
      .catch((e: Error) => setPhase({ name: "failed", message: e.message, mfa: false }));
  }, [request]);

  if (phase.name === "loading") {
    return (
      <AuthShell title="Checking the sign-in request" subtitle="One moment">
        <div className="flex flex-col gap-4" role="status" aria-label="Loading the sign-in request">
          <Skeleton className="h-4 w-3/4" /><Skeleton className="h-16 w-full rounded-lg" /><Skeleton className="h-11 w-full rounded-lg" /><Skeleton className="h-11 w-full rounded-lg" />
        </div>
      </AuthShell>
    );
  }

  if (phase.name === "failed") {
    return (
      <AuthShell title="This sign-in cannot continue">
        <div className="flex flex-col items-start gap-5">
          <StateMark tone="err" icon={<Link2Off size={22} />} />
          <p role="alert" className="break-words text-[14px] leading-6 text-[var(--muted)]">{phase.message}</p>
          {phase.mfa && <Button variant="primary" href="/settings/user/profile" className={AUTH_BUTTON}>Open your profile</Button>}
          <Button variant={phase.mfa ? "default" : "primary"} href="/" className={phase.mfa ? AUTH_BUTTON_QUIET : AUTH_BUTTON}>Back to the app</Button>
        </div>
      </AuthShell>
    );
  }

  if (phase.name === "sent") {
    return (
      <AuthShell title={phase.decision === "allow" ? "Sending you back" : "Not allowed"}>
        <div className="flex flex-col items-start gap-5" role="status">
          <StateMark tone={phase.decision === "allow" ? "ok" : "warn"} />
          <p className="text-[14px] leading-6 text-[var(--muted)]">
            {phase.decision === "allow" ? "Your browser is going back to the program. You can close this tab when it says you are signed in." : "Nothing was shared. You can close this tab."}
          </p>
          <Button href="/" className={AUTH_BUTTON_QUIET}>Open the app</Button>
        </div>
      </AuthShell>
    );
  }

  const { details } = phase;
  const busy = phase.name === "sending";
  const host = details.redirect_uri.replace(/^http:\/\//, "").replace(/\/$/, "");
  return (
    <AuthShell
      title={`Allow ${details.client.name}?`}
      subtitle={<>Signed in as <span className="break-all font-medium text-[var(--text)]">{details.person.username}</span>.</>}
    >
      <div className="flex flex-col gap-5">
        <div className="flex items-start gap-3">
          <StateMark tone="info" icon={<AppWindow size={20} />} size={44} />
          <p className="min-w-0 text-[14px] leading-6 text-[var(--muted)]">
            <span className="font-medium text-[var(--text)]">{details.client.name}</span> wants to sign in as you. It is running on this computer: after you decide, this browser goes back to it at <span className="break-all font-mono text-[13px] text-[var(--text)]">{host}</span>.
          </p>
        </div>
        <div>
          <h2 className="text-[13px] font-semibold text-[var(--text)]">It will be able to</h2>
          <ul className="mt-2 flex flex-col gap-2">
            {details.scopes.map((s) => (
              <li key={s.id} className="rounded-lg border border-[var(--line)] bg-[var(--surface-2)] px-3 py-2.5">
                <span className="block text-[14px] font-medium text-[var(--text)]">{s.label}</span>
                <span className="block break-words text-[13px] leading-5 text-[var(--muted)]">{s.description}</span>
              </li>
            ))}
          </ul>
        </div>
        <p className="text-[13px] leading-5 text-[var(--muted)]">Only allow this if you just started a sign-in from the Lakehouse command line or the SDK. You can end it later under Settings, Access tokens, Authorized applications.</p>
        <div className="flex flex-col gap-2.5" aria-busy={busy}>
          <Button variant="primary" className={AUTH_BUTTON} loading={busy && phase.decision === "allow"} disabled={busy} onClick={() => answer(details, "allow")}>Allow</Button>
          <Button className={AUTH_BUTTON_QUIET} loading={busy && phase.decision === "deny"} disabled={busy} onClick={() => answer(details, "deny")}>Deny</Button>
        </div>
      </div>
    </AuthShell>
  );
}
