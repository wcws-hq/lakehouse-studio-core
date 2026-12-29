// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";
import { useParams } from "next/navigation";
import { MailX, RefreshCw } from "lucide-react";
import { ApiError, api } from "@/app/lib";
import { AuthAlert } from "@/components/auth/AuthAlert";
import AuthShell from "@/components/auth/AuthShell";
import { StateMark } from "@/components/auth/StateMark";
import { AUTH_BUTTON, AUTH_BUTTON_QUIET } from "@/components/auth/authStyles";
import { useAuth } from "@/components/auth/session";
import { useBranding } from "@/components/auth/useBranding";
import { Button } from "@/components/shell";
import { AcceptForm } from "./AcceptForm";
import { InviteDetails, InviteSkeleton } from "./InviteDetails";
import type { Invite } from "./types";

type Load =
  | { kind: "loading" }
  | { kind: "ready"; invite: Invite; at: number }
  | { kind: "gone" }
  | { kind: "error"; message: string };

/** The page a person lands on from an invitation email: who invited them, what they get, and how to join. */
export default function InvitePage() {
  const { token } = useParams<{ token: string }>();
  const { status } = useAuth();
  const { product_name } = useBranding();
  const [load, setLoad] = useState<Load>({ kind: "loading" });

  const fetchInvite = useCallback(async () => {
    try {
      const invite = await api<Invite>(`/api/auth/invites/${encodeURIComponent(token)}`, { quiet: true });
      setLoad({ kind: "ready", invite, at: Date.now() });
    } catch (e) {
      setLoad(e instanceof ApiError && (e.status === 404 || e.status === 410) ? { kind: "gone" } : { kind: "error", message: (e as Error).message });
    }
  }, [token]);

  useEffect(() => {
    // looks the invitation up when the page opens; the state is set when the request settles
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void fetchInvite();
  }, [fetchInvite]);

  if (load.kind === "gone") {
    return (
      <AuthShell title="This invitation is no longer valid" subtitle="It may have expired, been used already or been withdrawn. Ask the person who invited you to send a new one.">
        <div className="flex flex-col items-center gap-6">
          <StateMark tone="warn" icon={<MailX size={24} />} />
          <Button href="/login" variant="primary" className={AUTH_BUTTON}>Go to sign in</Button>
        </div>
      </AuthShell>
    );
  }

  if (load.kind === "error") {
    return (
      <AuthShell title="We could not open your invitation">
        <div className="flex flex-col gap-4">
          <AuthAlert>{load.message}</AuthAlert>
          <Button icon={<RefreshCw />} className={AUTH_BUTTON_QUIET} onClick={() => { setLoad({ kind: "loading" }); void fetchInvite(); }}>Try again</Button>
        </div>
      </AuthShell>
    );
  }

  if (load.kind === "loading") {
    return (
      <AuthShell size="md" title="Accept your invitation" subtitle="Checking your invitation">
        <InviteSkeleton />
      </AuthShell>
    );
  }

  const { invite, at } = load;
  const org = invite.org_name || product_name;
  const signedInAs = status.authenticated && status.user && status.user.username.toLowerCase() !== invite.email.toLowerCase() ? status.user.username : null;
  return (
    <AuthShell size="md" title={`Join ${org}`} subtitle={<>You were invited as <span className="font-medium text-[var(--text)] [overflow-wrap:anywhere]">{invite.email}</span>.</>}>
      <div className="flex flex-col gap-5">
        {signedInAs && <AuthAlert tone="info">You are signed in as {signedInAs}. Accepting this invitation signs you in as {invite.email} instead.</AuthAlert>}
        <InviteDetails invite={invite} now={at} />
        <AcceptForm token={token} invite={invite} onGone={() => setLoad({ kind: "gone" })} />
      </div>
    </AuthShell>
  );
}
