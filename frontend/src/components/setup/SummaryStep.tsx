// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { ExternalLink, FolderKanban, UserPlus } from "lucide-react";
import { api } from "@/app/lib";
import { AuthAlert } from "@/components/auth/AuthAlert";
import { Badge, Button, type BadgeTone } from "@/components/shell";
import { STEPS, type StepCtx, type StepId } from "./types";
import { BUTTON, Panel, StepFooter } from "./ui";

export type Outcome = { tone: BadgeTone; label: string; detail?: string };

/** Step 7: what is set up, what was left for later, and the Finish button that closes the wizard for good. */
export default function SummaryStep({ outcomes, ctx, onFinished }: { outcomes: Partial<Record<StepId, Outcome>>; ctx: StepCtx; onFinished: () => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function finish() {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await api("/api/auth/setup/complete", { method: "POST", quiet: true, body: JSON.stringify({}) });
      await onFinished();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-5">
      {error && <AuthAlert>{error}</AuthAlert>}
      <Panel>
        <ul aria-label="Setup checklist">
          {STEPS.filter((s) => s.id !== "summary").map((s) => {
            const o = outcomes[s.id];
            return (
              <li key={s.id} className="flex items-center gap-3 border-b border-[var(--divider)] py-3 last:border-b-0">
                <div className="min-w-0 flex-1">
                  <div className="font-medium">{s.label}</div>
                  {o?.detail && <div className="truncate text-[var(--muted)]">{o.detail}</div>}
                </div>
                <Badge tone={o?.tone ?? "neutral"} dot>{o?.label ?? "Not set up"}</Badge>
                {s.id !== "owner" && <Button variant="ghost" size="sm" aria-label={`Go to ${s.label}`} onClick={() => ctx.goTo(s.id)}>{o?.tone === "ok" ? "Edit" : "Set up"}</Button>}
              </li>
            );
          })}
        </ul>
      </Panel>

      <div>
        <h3 className="mb-2 text-[14px] font-semibold">What to do next</h3>
        <div className="flex flex-wrap gap-2">
          <Button href="/account/users" target="_blank" rel="noopener" icon={<UserPlus />} iconRight={<ExternalLink />} className={BUTTON}>Invite people</Button>
          <Button href="/workspaces" target="_blank" rel="noopener" icon={<FolderKanban />} iconRight={<ExternalLink />} className={BUTTON}>Open the workspace picker</Button>
        </div>
        <p className="mt-2 text-[12px] text-[var(--muted)]">Both open in a new tab. Choose Finish to close this wizard and open Lakehouse Studio. It does not appear again.</p>
      </div>

      <StepFooter onBack={ctx.back} onNext={() => { void finish(); }} nextLabel="Finish" busy={busy} />
    </div>
  );
}
