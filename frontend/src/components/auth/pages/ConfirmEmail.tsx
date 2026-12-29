// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { Link2Off } from "lucide-react";
import { api } from "@/app/lib";
import { Button } from "@/components/shell/Button";
import { Skeleton } from "@/components/shell/Skeleton";
import AuthShell from "../AuthShell";
import { AUTH_BUTTON, AUTH_BUTTON_QUIET } from "../authStyles";
import { StateMark } from "../StateMark";
import { useAuth } from "../session";

type Phase = { name: "working" } | { name: "done"; email: string } | { name: "failed"; message: string };

/** The page behind the link in the confirmation email: the signed-in account uses the link once and its sign-in email changes. */
export default function ConfirmEmail({ token }: { token: string }) {
  const { refresh } = useAuth();
  const [phase, setPhase] = useState<Phase>({ name: "working" });
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return; // the link works once: a second call (a development re-render) would find it used
    started.current = true;
    api<{ username: string }>("/api/auth/email/confirm", { method: "POST", quiet: true, body: JSON.stringify({ token }) })
      .then(async (user) => { await refresh(); setPhase({ name: "done", email: user.username }); })
      .catch((e: Error) => setPhase({ name: "failed", message: e.message }));
  }, [token, refresh]);

  if (phase.name === "working") {
    return (
      <AuthShell title="Confirming your email" subtitle="One moment">
        <div className="flex flex-col gap-4" role="status" aria-label="Confirming your email">
          <Skeleton className="h-4 w-40" /><Skeleton className="h-11 w-full rounded-lg" />
        </div>
      </AuthShell>
    );
  }

  if (phase.name === "failed") {
    return (
      <AuthShell title="This link cannot be used">
        <div className="flex flex-col items-start gap-5">
          <StateMark tone="err" icon={<Link2Off size={22} />} />
          <p className="text-[14px] leading-6 text-[var(--muted)]">{phase.message}</p>
          <Button variant="primary" href="/settings/user/profile" className={AUTH_BUTTON}>Open your profile</Button>
          <Button href="/" className={AUTH_BUTTON_QUIET}>Back to the app</Button>
        </div>
      </AuthShell>
    );
  }

  return (
    <AuthShell title="Email changed">
      <div className="flex flex-col items-start gap-5">
        <StateMark tone="ok" />
        <p className="text-[14px] leading-6 text-[var(--muted)]">You now sign in with <span className="font-medium text-[var(--text)]">{phase.email}</span>. Your other sessions were signed out.</p>
        <Button variant="primary" href="/" className={AUTH_BUTTON}>Continue</Button>
      </div>
    </AuthShell>
  );
}
