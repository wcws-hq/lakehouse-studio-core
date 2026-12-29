// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { Gauge } from "lucide-react";
import { Button, Table } from "@/components/shell";
import { EmptyState, ErrorBox, useFetch } from "@/components/ml/ui";
import type { Limit, ModelRow, RateLimitState } from "../types";
import { RateLimitsEditor } from "./EndpointDialogs";
import { ListSkeleton } from "./ui";

function Meter({ used, limit }: { used: number; limit?: number | null }) {
  if (!limit) return <span className="text-[var(--muted)]">{used.toLocaleString()} used, no limit</span>;
  const pct = Math.min(100, (used / limit) * 100);
  return (
    <span className="flex items-center gap-2">
      <span className="h-1.5 w-24 shrink-0 overflow-hidden rounded-full bg-[var(--surface-4)]"><span className="block h-full rounded-full" style={{ width: `${pct}%`, background: pct >= 100 ? "var(--err)" : "var(--grad-primary)" }} /></span>
      <span className={pct >= 100 ? "text-[var(--err)]" : ""}>{used.toLocaleString()} / {limit.toLocaleString()}</span>
    </span>
  );
}

type Use = { requests: number; tokens: number };
type Scope = { id: string; label: string; sub: string; limit?: Limit; usage?: Use };

const perMin = (n?: number) => (n ? `${n.toLocaleString()} / min` : <span className="text-[var(--muted)]">No limit</span>);

/** What the gateway enforces for this endpoint right now, with the last minute of usage next to each limit. */
export default function RateLimitsTab({ model, onChanged }: { model: ModelRow; onChanged: () => void }) {
  const { data, error, reload } = useFetch<RateLimitState>(`/api/gateway/models/${model.id}/rate-limits`, 5000);
  const [editing, setEditing] = useState(false);
  const none = data && !data.limits.endpoint.rpm && !data.limits.endpoint.tpm && !data.limits.default_user.rpm && !data.limits.default_user.tpm && Object.keys(data.limits.users).length === 0;
  const scopes: Scope[] = data ? [
    { id: "endpoint", label: "All requests", sub: "The whole endpoint", limit: data.limits.endpoint, usage: data.usage.endpoint },
    { id: "default", label: "Default per user", sub: "Users without their own limit", limit: data.limits.default_user },
    ...Object.entries(data.limits.users).map(([u, l]): Scope => ({ id: `user:${u}`, label: u, sub: "User override", limit: l, usage: data.usage.users[u] })),
  ] : [];

  return (
    <div>
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <span className="text-[var(--muted)]">Requests are counted in a sliding minute and tokens over the last minute. Usage below is for the last 60 seconds.</span>
        <Button className="ml-auto" variant="primary" icon={<Gauge />} onClick={() => setEditing(true)}>{none ? "Set up rate limits" : "Edit rate limits"}</Button>
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      {!data && !error && <ListSkeleton headers={["Scope", "Requests limit", "Tokens limit", "Requests (last minute)", "Tokens (last minute)"]} />}
      {data && (
        <div className="space-y-6">
          {none && <EmptyState art="chart" compact title="No rate limits on this endpoint" description="Every caller can send as many requests and tokens per minute as the provider allows. Set limits for the whole endpoint or per user." />}
          <Table
            rows={scopes} rowKey={(s) => s.id}
            columns={[
              { key: "scope", header: "Scope", width: "26%", cell: (s) => <span className="flex min-w-0 flex-col leading-4"><span className="truncate">{s.label}</span><span className="truncate text-[12px] text-[var(--muted)]">{s.sub}</span></span> },
              { key: "rpm", header: "Requests limit", width: "14%", cell: (s) => perMin(s.limit?.rpm) },
              { key: "tpm", header: "Tokens limit", width: "14%", cell: (s) => perMin(s.limit?.tpm) },
              { key: "ur", header: "Requests (last minute)", width: "23%", cell: (s) => (s.usage ? <Meter used={s.usage.requests} limit={s.limit?.rpm} /> : <span className="text-[var(--muted)]">-</span>) },
              { key: "ut", header: "Tokens (last minute)", cell: (s) => (s.usage ? <Meter used={s.usage.tokens} limit={s.limit?.tpm} /> : <span className="text-[var(--muted)]">-</span>) },
            ]}
          />

          <div>
            <h3 className="mb-1 text-[14px] font-semibold">Virtual keys that can call this endpoint</h3>
            <p className="mb-2 text-[var(--muted)]">Each key can also carry its own limits across all models. Change them in the <Link href="/ai-gateway?tab=keys" className="text-[var(--link)] hover:underline">Virtual keys</Link> tab.</p>
            <Table
              rows={data.keys} rowKey={(k) => k.id}
              columns={[
                { key: "name", header: "Key", width: "26%", cell: (k) => <span className="font-medium">{k.name}</span> },
                { key: "owner", header: "User", width: "14%", cell: (k) => k.owner },
                { key: "rpm", header: "Requests limit", width: "14%", cell: (k) => perMin(k.rpm_limit ?? undefined) },
                { key: "tpm", header: "Tokens limit", width: "14%", cell: (k) => perMin(k.tpm_limit ?? undefined) },
                { key: "used", header: "Used on this endpoint (last minute)", cell: (k) => `${k.usage.requests} requests, ${k.usage.tokens.toLocaleString()} tokens` },
              ]}
              empty={<EmptyState art="list" compact title="No active key can call this endpoint" />}
            />
          </div>
        </div>
      )}
      {editing && <RateLimitsEditor model={model} onClose={() => setEditing(false)} onSaved={() => { setEditing(false); reload(); onChanged(); }} />}
    </div>
  );
}
