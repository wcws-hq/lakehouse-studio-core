// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import type { ReactNode } from "react";
import { Cable, Clock, Coins, Gauge, Layers, Receipt } from "lucide-react";
import { IconTile, Spinner, type Hue } from "@/components/shell";
import { idlePolicy, kindLabel, money } from "./format";
import type { Estimate, Meta, PoolDetail } from "./types";

function Card({ title, icon, hue, children }: { title: string; icon: ReactNode; hue: Hue; children: ReactNode }) {
  return (
    <div className="flex gap-3 rounded-lg border border-[var(--line)] bg-[var(--panel)] p-3.5 shadow-[var(--shadow-card)]">
      <IconTile icon={icon} hue={hue} size="md" />
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <dt className="text-[12px] text-[var(--muted)]">{title}</dt>
        <dd className="min-w-0 break-words">{children}</dd>
      </div>
    </div>
  );
}

function estimateText(pool: PoolDetail, e: { data: Estimate | null; error: string | null }): ReactNode {
  if (e.error) return <span className="text-[var(--muted)]">No estimate: {e.error}</span>;
  if (!e.data) return <span className="inline-flex items-center gap-2 text-[var(--muted)]"><Spinner size={14} />Looking up the price</span>;
  const { hourly_cost, instance, note } = e.data;
  const price = pool.kind === "local" && hourly_cost === 0 ? "No hourly cost set" : `About ${money(hourly_cost)} per hour per worker`;
  return <>{price}{instance ? <span className="text-[var(--muted)]"> ({instance})</span> : null}{note && <div className="text-[12px] text-[var(--muted)]">{note}</div>}</>;
}

export default function PoolSummary({ pool, meta, estimate }: { pool: PoolDetail; meta: Meta | null; estimate: { data: Estimate | null; error: string | null } }) {
  const { budget } = pool;
  const pct = budget.limit ? Math.min(100, (budget.spent_today / budget.limit) * 100) : 0;
  return (
    <dl className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3">
      <Card title="Type" icon={<Layers />} hue="violet">{kindLabel(meta?.kinds, pool.kind)}</Card>
      <Card title="Connection" icon={<Cable />} hue="cyan">
        {pool.connection_missing ? <span className="text-[var(--err)]">Deleted connection</span>
          : pool.connection_id ? <Link href={`/compute/clouds/${pool.connection_id}`} className="text-[var(--link)] hover:underline">{pool.connection_name ?? pool.connection_id}</Link> : "None, runs on this machine"}
      </Card>
      <Card title="Cost estimate" icon={<Coins />} hue="amber">{estimateText(pool, estimate)}</Card>
      <Card title="Idle policy" icon={<Clock />} hue="blue">{idlePolicy(pool.config)}</Card>
      <Card title="Max workers" icon={<Gauge />} hue="emerald">{pool.config.max_workers}</Card>
      <Card title="Spent today (UTC day)" icon={<Receipt />} hue="rose">
        {money(budget.spent_today)}{budget.limit != null ? ` of ${money(budget.limit)}` : ", no daily limit"}
        {budget.limit != null && (
          <div role="progressbar" aria-label="Spend against daily limit" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)} className="mt-2 h-1.5 overflow-hidden rounded-full bg-[var(--tag-bg)]">
            <div className="h-full rounded-full transition-[width]" style={{ width: `${pct}%`, background: pool.guard_blocking ? "var(--err)" : "var(--grad-primary)" }} />
          </div>
        )}
      </Card>
    </dl>
  );
}
