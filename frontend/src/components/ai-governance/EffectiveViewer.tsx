// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { ErrorBanner, useFetch } from "@/components/admin/ui";
import { Badge, Select, Skeleton } from "@/components/shell";
import {
  CLASSIFICATION_LABEL, CLASSIFICATION_TONE, GOV_API, GOV_BASE, SOURCE_LABEL, type AgentRow, type ChainStep, type EffectiveOut, type GatewayModel, type SpaceRow,
} from "./types";

const NONE = "";
const CHAIN_LABEL: Record<string, string> = { endpoint: "Gateway endpoint override", agent: "Agent override", space: "Vyx space override", workspace: "Workspace", default: "Built-in default" };

function chainNote(s: ChainStep): string {
  if (s.scope_kind === "default") return s.winner ? "Used: nothing is assigned above." : "Used only when nothing is assigned above.";
  if (!s.considered) return "Not part of this question.";
  if (!s.assigned) return "No override set.";
  return s.winner ? "Used." : "Set, but a more specific scope wins.";
}

function pickOptions(label: string, rows: { value: string; label: string }[]) {
  return [{ value: NONE, label }, ...rows];
}

/** Pick a space, an agent and a gateway endpoint (each optional) and read which policy a call for them gets, where it comes from and why. */
export default function EffectiveViewer({ spaces, agents, endpoints }: { spaces: SpaceRow[]; agents: AgentRow[]; endpoints: GatewayModel[] }) {
  const [space, setSpace] = useState(NONE);
  const [agent, setAgent] = useState(NONE);
  const [endpoint, setEndpoint] = useState(NONE);
  const params = new URLSearchParams();
  if (space) params.set("space", space);
  if (agent) params.set("agent", agent);
  if (endpoint) params.set("endpoint", endpoint);
  const query = params.toString();
  const out = useFetch<EffectiveOut>(`${GOV_API}/effective${query ? `?${query}` : ""}`);
  const fresh = out.data;

  return (
    <div className="space-y-5">
      <p className="text-[13px] text-[var(--muted)]">Choose what a call is made for. The most specific assignment wins: endpoint, then agent, then space, then the workspace. Leave all three empty to see the workspace policy.</p>
      <div className="flex flex-wrap items-end gap-4">
        <div className="flex flex-col gap-1"><span className="font-medium">Vyx space</span>
          <Select aria-label="Vyx space" className="w-[220px]" value={space} onChange={setSpace} options={pickOptions("No space", spaces.map((s) => ({ value: s.id, label: s.name })))} /></div>
        <div className="flex flex-col gap-1"><span className="font-medium">Agent</span>
          <Select aria-label="Agent" className="w-[220px]" value={agent} onChange={setAgent} options={pickOptions("No agent", agents.map((a) => ({ value: a.name, label: a.name })))} /></div>
        <div className="flex flex-col gap-1"><span className="font-medium">Gateway endpoint</span>
          <Select aria-label="Gateway endpoint" className="w-[220px]" value={endpoint} onChange={setEndpoint} options={pickOptions("No endpoint", endpoints.map((m) => ({ value: m.alias, label: m.alias })))} /></div>
      </div>
      {out.error && <ErrorBanner>{out.error}</ErrorBanner>}
      {!fresh && !out.error && <div role="status" aria-label="Loading the effective policy" className="space-y-2"><Skeleton className="h-8 w-72" /><Skeleton className="h-32 w-full" /></div>}
      {fresh && (
        <div className="grid gap-5 lg:grid-cols-2">
          <section aria-label="Effective policy" className="space-y-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
            <div className="flex flex-wrap items-center gap-2">
              <Link href={`${GOV_BASE}/templates/${fresh.template_id}`} className="text-[15px] font-semibold text-[var(--accent-text)] hover:underline">{fresh.template_name}</Link>
              <Badge>{fresh.version > 0 ? `v${fresh.version}` : "No version"}</Badge>
              <Badge tone={fresh.pinned_version !== null ? "warn" : "neutral"}>{fresh.pinned_version !== null ? "Pinned" : "Follows latest"}</Badge>
              <Badge tone={CLASSIFICATION_TONE[fresh.body.classification]}>{CLASSIFICATION_LABEL[fresh.body.classification]}</Badge>
            </div>
            <div className="text-[13px] text-[var(--muted)]">Comes from: <b className="text-[var(--text)]">{SOURCE_LABEL[fresh.source] ?? fresh.source}</b></div>
            <ul aria-label="Policy summary" className="space-y-1.5">
              {fresh.summary.map((s) => <li key={s} className="flex gap-2 text-[13px] leading-5"><span aria-hidden className="mt-2 size-1 shrink-0 rounded-full bg-[var(--accent)]" /><span>{s}</span></li>)}
            </ul>
          </section>
          <section aria-label="How it was resolved" className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
            <h3 className="mb-2 text-[13px] font-semibold">How it was resolved</h3>
            <ol className="space-y-1.5">
              {fresh.chain.map((s) => (
                <li key={s.scope_kind} className={`rounded-md border px-3 py-2 ${s.winner ? "border-[var(--accent-line)] bg-[var(--accent-bg)]" : "border-[var(--divider)]"}`}>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{CHAIN_LABEL[s.scope_kind]}{s.scope_id && s.scope_kind !== "workspace" ? `: ${s.scope_kind === "space" ? (spaces.find((x) => x.id === s.scope_id)?.name ?? s.scope_id) : s.scope_id}` : ""}</span>
                    {s.winner && <Badge tone="info">Wins</Badge>}
                    {s.template_name && <span className="text-[13px]">{s.template_name} v{s.version}{s.pinned_version !== null ? " (pinned)" : ""}</span>}
                  </div>
                  <div className="text-[12px] text-[var(--muted)]">{chainNote(s)}</div>
                </li>
              ))}
            </ol>
          </section>
        </div>
      )}
    </div>
  );
}
