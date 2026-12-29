// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { Badge, Button, Dialog, EmptyState, Spinner } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import { send } from "../shared";
import { TYPE_LABEL, describe, type Expectation, type Proposal } from "./model";

type Profile = { table: string; row_count: number; sampled: boolean; profiled_rows: number; proposals: Proposal[]; note: string | null };

/** Profiles the table through the governed engine and lists proposed checks; the person ticks the ones they want to keep. */
export function SuggestDialog({ table, onClose, onPick }: { table: string; onClose: () => void; onPick: (picked: Expectation[]) => void }) {
  const [profile, setProfile] = useState<Profile | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [chosen, setChosen] = useState<Set<number>>(new Set());

  useEffect(() => {
    let live = true;
    send<Profile>("POST", "/api/quality/profile", { table }).then(
      (p) => { if (live) { setProfile(p); setChosen(new Set(p.proposals.map((_, i) => i))); } },
      (e: Error) => { if (live) setError(e.message); },
    );
    return () => { live = false; };
  }, [table]);

  const toggle = (i: number) => setChosen((cur) => { const next = new Set(cur); if (!next.delete(i)) next.add(i); return next; });

  return (
    <Dialog title="Suggested checks" width={680} onClose={onClose}
      description={<span className="mono">{table}</span>}
      footer={<><Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={chosen.size === 0} onClick={() => profile && onPick(profile.proposals.filter((_, i) => chosen.has(i)).map((p) => p.expectation))}>
          Add {chosen.size} check{chosen.size === 1 ? "" : "s"}</Button></>}>
      {error ? <div role="alert" className="text-[var(--err)]">{error}</div>
        : !profile ? <div className="flex items-center gap-2 py-6 text-[var(--muted)]"><Spinner size={16} /> Profiling the table</div>
        : profile.proposals.length === 0 ? <EmptyState compact art="search" title="Nothing to suggest" description={profile.note ?? "Nothing could be proposed for this table."} />
        : (
          <div className="flex flex-col gap-3">
            <div className="text-[12px] text-[var(--muted)]">
              Proposals come from counts, ranges and distinct values read as you, so data policies apply.{profile.note ? ` ${profile.note}` : ""} Review each one: it becomes a rule you own when you save the suite.
            </div>
            <ul className="divide-y divide-[var(--divider)] overflow-hidden rounded-lg border border-[var(--line)]">
              {profile.proposals.map((p, i) => (
                <li key={i} className="px-3 py-2.5 hover:bg-[var(--hover)]">
                  <Check checked={chosen.has(i)} onChange={() => toggle(i)}>
                    <span className="flex items-center gap-2"><span className="truncate font-medium">{describe(p.expectation)}</span>
                      <Badge tone={p.expectation.severity === "warn" ? "warn" : "neutral"}>{TYPE_LABEL[p.type]}</Badge></span>
                    <span className="block text-[12px] text-[var(--muted)]">{p.rationale}</span>
                  </Check>
                </li>
              ))}
            </ul>
          </div>
        )}
    </Dialog>
  );
}
