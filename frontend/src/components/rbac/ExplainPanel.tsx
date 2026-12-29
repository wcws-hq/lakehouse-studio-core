// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CircleCheck, CircleX, Gauge, Info } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Chip, Select, Skeleton } from "@/components/shell";
import { ErrorBanner, Field } from "@/components/admin/ui";
import { ObjectPicker } from "./ObjectPicker";
import type { ExplainStep } from "./types";
import { relativeTime } from "./time";
import { useExplain, useRegistry } from "./useRbac";

const STEP_ICON = {
  grant: <CircleCheck size={16} className="text-[var(--ok)]" aria-label="Grant" />,
  deny: <CircleX size={16} className="text-[var(--err)]" aria-label="Deny" />,
  cap: <Gauge size={16} className="text-[var(--warn)]" aria-label="Cap" />,
  info: <Info size={16} className="text-[var(--muted)]" aria-label="Info" />,
} as const;

function Step({ s }: { s: ExplainStep }) {
  return (
    <li className="flex gap-2.5 border-b border-[var(--divider)] px-3 py-2 last:border-b-0">
      <span className="mt-0.5">{STEP_ICON[s.effect]}</span>
      <div className="min-w-0 flex-1">
        <div>{s.text}</div>
        <div className="mt-1 flex flex-wrap gap-1">
          <Badge tone={s.effect === "grant" ? "ok" : s.effect === "deny" ? "err" : s.effect === "cap" ? "warn" : "neutral"}>{s.step}</Badge>
          {s.role && <Badge tone="info">{s.role}</Badge>}
          {s.scope_type && <Badge>{s.scope_type === "account" ? "Account scope" : `Workspace ${s.scope_id}`}</Badge>}
          {s.via?.map((g) => <Badge key={g} tone="violet">via {g}</Badge>)}
          {s.source && <Badge>{s.source}</Badge>}
          {s.expires_at && <Badge tone="warn">Expires {relativeTime(s.expires_at)}</Badge>}
        </div>
      </div>
    </li>
  );
}

/** Asks /api/rbac/explain why a person has (or lacks) a permission or access to an object, and shows the chain of grants, denies and caps. */
export function ExplainPanel({ principalId, workspace, initialPermission }: { principalId: string; workspace: string; initialPermission?: string }) {
  const registry = useRegistry();
  const [mode, setMode] = useState<"permission" | "object">("permission");
  const [permission, setPermission] = useState(initialPermission ?? "");
  const [kind, setKind] = useState("");
  const [object, setObject] = useState("");
  const [needed, setNeeded] = useState("");
  const [asked, setAsked] = useState<{ permission?: string; kind?: string; object?: string; needed?: string } | null>(null);
  const kinds = registry.data?.object_kinds ?? [];
  const levels = kinds.find((k) => k.kind === kind)?.levels ?? [];
  const ready = mode === "permission" ? !!permission : !!kind && !!object.trim();
  const result = useExplain(asked ? { principal_id: principalId, workspace, ...asked } : null);

  function ask() {
    setAsked(mode === "permission" ? { permission } : { kind, object: object.trim(), needed: needed || undefined });
  }

  return (
    <section aria-label="Why" className="rounded-lg border border-[var(--line)] bg-[var(--panel)] p-4">
      <h3 className="text-[15px] font-semibold">Why?</h3>
      <p className="mb-3 text-[var(--muted)]">Pick a permission or an object to see the grants, denies and token caps behind the answer.</p>
      <div role="group" aria-label="What to explain" className="mb-3 flex gap-2">
        <Chip selected={mode === "permission"} onClick={() => { setMode("permission"); setAsked(null); }}>A permission</Chip>
        <Chip selected={mode === "object"} onClick={() => { setMode("object"); setAsked(null); }}>An object</Chip>
      </div>
      <div className="flex flex-wrap items-end gap-3">
        {mode === "permission" ? (
          <Field label="Permission" className="w-[340px]">
            <Select aria-label="Permission" value={permission || null} onChange={(v) => { setPermission(v); setAsked(null); }} placeholder="Select a permission"
              options={(registry.data?.permissions ?? []).map((p) => ({ value: p.key, label: `${p.label} (${p.key})` }))} />
          </Field>
        ) : (
          <ObjectPicker kind={kind} onKind={(k) => { setKind(k); setNeeded(""); setAsked(null); }} object={object} onObject={(o) => { setObject(o); setAsked(null); }}
            level={needed} onLevel={(l) => { setNeeded(l); setAsked(null); }} levels={levels} />
        )}
        <Button variant="primary" disabled={!ready} onClick={ask}>Explain</Button>
      </div>
      {result.error && <div className="mt-3"><ErrorBanner onRetry={result.reload}>{result.error}</ErrorBanner></div>}
      {asked && !result.data && !result.error && <div role="status" aria-label="Loading explanation" className="mt-3 space-y-2"><Skeleton className="h-4 w-1/2" /><Skeleton className="h-16 w-full" /></div>}
      {result.data && (
        <div className="mt-4">
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <Badge tone={result.data.allowed ? "ok" : "err"} dot>{result.data.allowed ? "Allowed" : "Denied"}</Badge>
            <span>{result.data.reason}</span>
          </div>
          {result.data.object && <p className="mb-2 text-[12px] text-[var(--muted)]">Container chain: {result.data.object.chain.map((c) => `${c.kind} ${c.id}`).join(" > ")}</p>}
          {(["permission", "object"] as const).map((part) => {
            const steps = result.data!.chain.filter((s) => s.part === part);
            if (steps.length === 0) return null;
            return (
              <div key={part} className="mb-3">
                <div className="mb-1 text-[12px] font-semibold uppercase tracking-wide text-[var(--faint)]">{part === "permission" ? "Permission check" : "Object access check"}</div>
                <ol className="rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">{steps.map((s, i) => <Step key={`${s.step}${i}`} s={s} />)}</ol>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
