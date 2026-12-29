// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { LockKeyhole } from "lucide-react";
import { api } from "@/app/lib";
import { Button } from "@/components/shell/Button";
import { Skeleton } from "@/components/shell/Skeleton";
import AuthShell from "../AuthShell";
import { AUTH_BUTTON, AUTH_BUTTON_QUIET, AUTH_LINK } from "../authStyles";
import { StateMark } from "../StateMark";
import { useAuth } from "../session";

type Contacts = { contacts: { display_name: string; username: string }[]; support_contact: string; account_admin: boolean };

/** Shown to a signed-in user who has no workspace: who to ask for access, plus the way out. */
export default function NoAccess() {
  const { status, signOut } = useAuth();
  const signedIn = status.authenticated;
  const [data, setData] = useState<Contacts | null>(null);

  useEffect(() => {
    if (!signedIn) return;
    let alive = true;
    api<Contacts>("/api/auth/workspaces", { quiet: true })
      .then((r) => { if (alive) setData(r); })
      .catch(() => { if (alive) setData({ contacts: [], support_contact: "", account_admin: false }); });
    return () => { alive = false; };
  }, [signedIn]);

  const who = status.user?.username;
  const support = (status.branding?.support_contact ?? "") || data?.support_contact || "";

  if (!signedIn) {
    return (
      <AuthShell title="Sign in to continue" subtitle="You need to sign in to see which workspaces you can use.">
        <Button variant="primary" href="/login" className={AUTH_BUTTON}>Sign in</Button>
      </AuthShell>
    );
  }

  return (
    <AuthShell title="No access yet" subtitle={<>{who ? <>Signed in as <span className="font-medium text-[var(--text)]">{who}</span>. </> : null}Your account has not been given access to a workspace.</>}>
      <div className="flex flex-col items-start gap-5">
        <StateMark tone="warn" icon={<LockKeyhole size={22} />} />
        {!data ? (
          <div className="flex w-full flex-col gap-2.5" role="status" aria-label="Loading contacts"><Skeleton className="h-4 w-2/3" /><Skeleton className="h-12 w-full rounded-lg" /><Skeleton className="h-12 w-full rounded-lg" /></div>
        ) : (
          <div className="flex w-full flex-col gap-3 text-[14px] leading-6 text-[var(--muted)]">
            {data.contacts.length > 0 ? (
              <>
                <p>Ask one of these people to add you to a workspace:</p>
                <ul className="flex flex-col gap-2">
                  {data.contacts.map((c) => (
                    <li key={c.username} className="rounded-lg border border-[var(--line)] bg-[var(--surface-2)] px-3 py-2">
                      <span className="block font-medium text-[var(--text)]">{c.display_name || c.username}</span>
                      {c.username.includes("@") ? <a href={`mailto:${c.username}`} className={`${AUTH_LINK} break-all text-[13px]`}>{c.username}</a> : <span className="text-[13px]">{c.username}</span>}
                    </li>
                  ))}
                </ul>
              </>
            ) : (
              <p>Ask your administrator to add you to a workspace.</p>
            )}
            {support && <p className="break-words">You can also contact: <span className="text-[var(--text)]">{support}</span></p>}
          </div>
        )}
        <div className="flex w-full flex-col gap-2.5">
          {data?.account_admin && <Button variant="primary" href="/account" className={AUTH_BUTTON}>Open the account console</Button>}
          <Button onClick={() => { void signOut(); }} className={data?.account_admin ? AUTH_BUTTON_QUIET : AUTH_BUTTON}>Sign out</Button>
        </div>
      </div>
    </AuthShell>
  );
}
