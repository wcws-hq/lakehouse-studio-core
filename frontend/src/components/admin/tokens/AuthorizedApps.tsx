// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";
import { api } from "@/app/lib";
import { Button } from "@/components/shell/Button";
import { Skeleton } from "@/components/shell/Skeleton";
import { ErrorBanner } from "../ui";

type Grant = {
  id: string; client_name: string; scopes: string[]; created_at: string; last_used_at: string | null; last_used_ip: string | null;
  user_agent: string; refreshable: boolean; expires_at: string | null;
};

const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : "never");

/** The programs (the command line, the SDK) that signed in as you in a browser, with a way to sign each one out. */
export default function AuthorizedApps() {
  const [grants, setGrants] = useState<Grant[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(() => {
    api<{ items: Grant[] }>("/api/auth/oauth/grants", { quiet: true })
      .then((r) => { setGrants(r.items); setError(null); })
      .catch((e: Error) => setError(e.message));
  }, []);
  useEffect(() => {
    load();
  }, [load]);

  const revoke = (id: string) => {
    setBusy(id);
    api(`/api/auth/oauth/grants/${encodeURIComponent(id)}`, { method: "DELETE" }).then(load).catch(() => undefined).finally(() => setBusy(null));
  };

  return (
    <section aria-labelledby="authorized-apps" className="mt-8">
      <h2 id="authorized-apps" className="text-[15px] font-semibold">Authorized applications</h2>
      <p className="mt-1 text-[13px] text-[var(--muted)]">Programs you signed in with your browser, such as <code>lakehouse login --browser</code>. They act as you. Sign one out and it stops working at once.</p>
      {error && <ErrorBanner>{error}</ErrorBanner>}
      {grants === null && !error && <div className="mt-3 flex flex-col gap-2" role="status" aria-label="Loading authorized applications"><Skeleton className="h-14 w-full" /><Skeleton className="h-14 w-full" /></div>}
      {grants?.length === 0 && <p className="mt-3 text-[13px] text-[var(--muted)]">No program is signed in as you.</p>}
      <ul className="mt-3 flex flex-col gap-2">
        {grants?.map((g) => (
          <li key={g.id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] px-3 py-2.5">
            <div className="min-w-0 text-[13px]">
              <div className="font-medium text-[var(--text)]">{g.client_name}</div>
              <div className="break-words text-[var(--muted)]">Signed in {when(g.created_at)}. Last used {when(g.last_used_at)}{g.last_used_ip ? ` from ${g.last_used_ip}` : ""}. {g.refreshable ? `Stays signed in until ${when(g.expires_at)} without use.` : "Ends within the hour."}</div>
            </div>
            <Button variant="danger" size="sm" loading={busy === g.id} onClick={() => revoke(g.id)} aria-label={`Sign out ${g.client_name} from ${when(g.created_at)}`}>Sign out</Button>
          </li>
        ))}
      </ul>
    </section>
  );
}
