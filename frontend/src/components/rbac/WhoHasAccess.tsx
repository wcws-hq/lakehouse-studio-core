// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { AlertTriangle, CheckCircle2, CircleSlash, Info } from "lucide-react";
import { Badge, Button, Select, Skeleton } from "@/components/shell";
import { ErrorBanner } from "@/components/admin/ui";
import { levelLabel } from "./accessLevels";
import type { Explanation, ExplainStep } from "./types";
import { rbacApi, useAsync } from "./useRbac";
import { PrincipalName } from "./AclPrincipalPicker";

const STEP_ICON: Record<ExplainStep["effect"], { icon: typeof Info; color: string }> = {
  grant: { icon: CheckCircle2, color: "var(--ok)" },
  deny: { icon: CircleSlash, color: "var(--err)" },
  cap: { icon: AlertTriangle, color: "var(--warn)" },
  info: { icon: Info, color: "var(--muted)" },
};

function Steps({ title, steps }: { title: string; steps: ExplainStep[] }) {
  if (steps.length === 0) return null;
  return (
    <div>
      <div className="mb-1 text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--faint)]">{title}</div>
      <ol className="flex flex-col gap-1.5">
        {steps.map((s, i) => {
          const { icon: Icon, color } = STEP_ICON[s.effect];
          return (
            <li key={i} className="flex items-start gap-2">
              <Icon size={14} className="mt-0.5 shrink-0" style={{ color }} aria-hidden />
              <span className="min-w-0 break-words">
                {s.text}
                {s.via && s.via.length > 0 && <span className="text-[var(--muted)]"> (through {s.via.join(", ")})</span>}
                {s.expires_at && <span className="text-[var(--muted)]"> (expires {new Date(s.expires_at).toLocaleDateString()})</span>}
              </span>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

/** The chain of decisions behind one person's access to the object: the permission their roles give, then the object level. */
function ExplainView({ kind, objectId, principalId, needed }: { kind: string; objectId: string; principalId: string; needed: string }) {
  const result = useAsync<Explanation>(`${kind}|${objectId}|${principalId}|${needed}`, () => rbacApi.explain({ principal_id: principalId, kind, object: objectId, needed }));
  if (result.error) return <ErrorBanner onRetry={result.reload}>{result.error}</ErrorBanner>;
  if (!result.data) return <Skeleton className="h-16 w-full" />;
  const x = result.data;
  return (
    <div className="flex flex-col gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2.5">
      <div className="flex items-center gap-2 font-medium">
        <Badge tone={x.allowed ? "ok" : "err"}>{x.allowed ? "Allowed" : "Not allowed"}</Badge>
        <span className="min-w-0 break-words">{x.reason}</span>
      </div>
      <Steps title="Role permission" steps={x.chain.filter((s) => s.part === "permission")} />
      <Steps title="Access to this object" steps={x.chain.filter((s) => s.part === "object")} />
    </div>
  );
}

const SHOWN = 50;

/** Everyone who holds at least the chosen level on the object, with the reason, and an Explain link for each. `version` changes when the lists change. */
export function WhoHasAccess({ kind, objectId, levels, version }: { kind: string; objectId: string; levels: string[]; version: number }) {
  const [needed, setNeeded] = useState(levels[0] ?? "");
  const [explained, setExplained] = useState<string | null>(null);
  const holders = useAsync(`${kind}|${objectId}|${needed}|${version}`, () => rbacApi.effectiveObject(kind, objectId, needed));
  const list = holders.data?.principals ?? [];

  return (
    <section aria-label="Who has access" className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold">Who has access</h3>
        <label className="flex items-center gap-2 text-[var(--muted)]">
          At least
          <Select aria-label="Level to check" className="w-[200px]" value={needed} onChange={(v) => { setNeeded(v); setExplained(null); }} options={levels.map((l) => ({ value: l, label: levelLabel(l, kind) }))} />
        </label>
      </div>
      {holders.error && <ErrorBanner onRetry={holders.reload}>{holders.error}</ErrorBanner>}
      {holders.loading && <Skeleton className="h-16 w-full" />}
      {holders.data && (
        <>
          <p className="text-[var(--muted)]">{list.length} {list.length === 1 ? "person has" : "people have"} {levelLabel(needed, kind).toLowerCase()} or stronger, counting roles, groups, inherited access and deny rules.</p>
          <ul className="flex max-h-64 flex-col divide-y divide-[var(--divider)] overflow-auto rounded-lg border border-[var(--line)]">
            {list.slice(0, SHOWN).map((h) => (
              <li key={h.id} className="flex flex-col gap-2 px-3 py-2">
                <div className="flex items-center justify-between gap-3">
                  <span className="min-w-0 flex-1"><PrincipalName name={h.display_name || h.username} /></span>
                  <span className="truncate text-[var(--muted)]" title={h.reason}>{h.reason}</span>
                  <Button size="sm" variant="ghost" aria-expanded={explained === h.id} onClick={() => setExplained(explained === h.id ? null : h.id)}>Explain</Button>
                </div>
                {explained === h.id && <ExplainView kind={kind} objectId={objectId} principalId={h.id} needed={needed} />}
              </li>
            ))}
            {list.length === 0 && <li className="px-3 py-3 text-[var(--muted)]">Nobody except administrators holds this level.</li>}
          </ul>
          {list.length > SHOWN && <p className="text-[var(--muted)]">Showing the first {SHOWN} of {list.length}.</p>}
        </>
      )}
    </section>
  );
}
