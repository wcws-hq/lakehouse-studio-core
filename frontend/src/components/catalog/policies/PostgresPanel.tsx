// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, toast } from "@/components/shell";
import { PanelCard } from "../kit";
import { ErrorBox, Loading, useAsync } from "../ui";
import { pol, polSend, withEngine } from "./api";

type Script = { engine: string; sql: string; roles: string[]; notes: string[] };

/** PostgreSQL defence in depth: the same policies as row level security and column privileges, to review and apply. */
export default function PostgresPanel({ fqn, version }: { fqn: string; version: string }) {
  const q = useAsync(() => pol<Script>(`/data/postgres-script?fqn=${encodeURIComponent(fqn)}`), `${fqn}:${version}`);
  const [busy, setBusy] = useState<"apply" | "revert" | null>(null);

  async function apply(revert: boolean) {
    setBusy(revert ? "revert" : "apply");
    try {
      await polSend("POST", "/data/postgres-apply", withEngine({ fqn, revert }));
      toast.success(revert ? "Row level security and the generated grants were removed" : "Applied to PostgreSQL");
      q.reload();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(null);
    }
  }

  return (
    <PanelCard title="PostgreSQL enforcement" description="Row level security and column privileges generated from these policies, for sessions that bypass the app.">
      <div className="flex flex-col gap-3 p-3">
        {q.error ? <ErrorBox message={q.error} /> : !q.data ? <Loading /> : (
          <>
            <pre className="max-h-[260px] overflow-auto whitespace-pre-wrap break-words rounded border border-[var(--divider)] bg-[var(--tag-bg)] p-3 font-mono text-[12px] leading-5">{q.data.sql}</pre>
            {q.data.notes.map((n) => <div key={n} className="text-[var(--muted)]">{n}</div>)}
            <div className="text-[var(--muted)]">
              Roles created: {q.data.roles.length ? q.data.roles.join(", ") : "none"}. Grant them to the database logins that should be restricted. Superusers and the table owner bypass row level security, and PostgreSQL can hide a column but not mask it.
            </div>
            <div className="flex gap-2">
              <Button variant="primary" loading={busy === "apply"} disabled={busy !== null} onClick={() => apply(false)}>Apply to PostgreSQL</Button>
              <Button loading={busy === "revert"} disabled={busy !== null} onClick={() => apply(true)}>Remove from PostgreSQL</Button>
            </div>
          </>
        )}
      </div>
    </PanelCard>
  );
}
