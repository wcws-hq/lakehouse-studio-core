// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Database, DatabaseBackup, Gauge, ShieldCheck, Sparkles } from "lucide-react";
import { Badge, EmptyState } from "@/components/shell";
import { fmtBytes } from "@/components/admin/ui";
import UsageBar from "@/components/ops/quotas/UsageBar";
import type { Unit } from "@/components/ops/quotas/types";
import { AUDIT_HREF, type Overview } from "./types";
import { Card, CardLink, Fact, NO_DATA, fmtAge, fmtWhen } from "./ui";

export function GatewayCard({ gateway, loading }: { gateway: Overview["gateway"] | null; loading: boolean }) {
  return (
    <Card title="AI gateway today" note="Model requests since midnight UTC." icon={<Sparkles />} hue="violet" loading={loading || !gateway} action={<CardLink href="/ai-gateway">Open</CardLink>}>
      {gateway && (
        <div className="text-[13px]">
          <Fact label="Requests">{gateway.requests.toLocaleString()}</Fact>
          <Fact label="Tokens">{gateway.tokens.toLocaleString()}</Fact>
          <Fact label="Spend">{`$${gateway.spend.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`}</Fact>
          <Fact label="Errors">{gateway.errors > 0 ? <Badge tone="warn">{gateway.errors.toLocaleString()}</Badge> : 0}</Fact>
        </div>
      )}
    </Card>
  );
}

export function BackupCard({ backup, loading }: { backup: Overview["backup"] | undefined; loading: boolean }) {
  const none = backup === null || (backup !== undefined && backup.count === 0 && backup.last_failed_at === null);
  return (
    <Card title="Backups" note="Whole-workspace backups." icon={<DatabaseBackup />} hue="blue" loading={loading} action={<CardLink href="/settings/backups">Manage</CardLink>}>
      {backup && !none && (
        <div className="text-[13px]">
          <div className="mb-1">
            {backup.healthy === true && <Badge tone="ok" dot>Healthy</Badge>}
            {backup.healthy === false && <Badge tone="err" dot>Needs attention</Badge>}
            {backup.healthy === null && <Badge tone="neutral">Not checked</Badge>}
          </div>
          <Fact label="Last good backup">{fmtAge(backup.age_hours)}</Fact>
          <Fact label="Backups kept">{`${backup.count} (${fmtBytes(backup.total_bytes)})`}</Fact>
          <Fact label="Schedule">{backup.schedule_enabled ? `Next ${fmtWhen(backup.next_run_at)}` : "Off"}</Fact>
          {backup.last_error && <p className="mt-1 break-words text-[12px] text-[var(--err)]">{backup.last_error}</p>}
        </div>
      )}
      {none && <EmptyState compact art="folder" title="No backup yet" description={backup?.schedule_enabled ? "The first scheduled backup has not run." : "Scheduled backups are off."} className="!py-3" />}
    </Card>
  );
}

export function LakebaseCard({ lakebase, loading }: { lakebase: Overview["lakebase"] | undefined; loading: boolean }) {
  const items = lakebase?.instances ?? [];
  return (
    <Card title="Managed PostgreSQL backups" note="Backups and WAL archiving of the PostgreSQL instances." icon={<Database />} hue="emerald" loading={loading} action={<CardLink href="/compute/postgres/backups">Manage</CardLink>}>
      {lakebase && items.length === 0 && <EmptyState compact art="folder" title="Archiving is off" description="No Managed PostgreSQL instance has WAL archiving set up." className="!py-3" />}
      {items.length > 0 && (
        <div className="text-[13px]">
          <div className="mb-1">
            {lakebase?.failing ? <Badge tone="err" dot>{lakebase.failing} need attention</Badge> : <Badge tone="ok" dot>Healthy</Badge>}
          </div>
          {items.map((i) => (
            <Fact key={i.id} label={i.id}>
              {i.archive_failing ? <Badge tone="err">Archiving failing</Badge> : `Last backup ${fmtAge(i.age_hours)}${i.wal_lag_bytes == null ? "" : `, WAL lag ${fmtBytes(i.wal_lag_bytes)}`}${i.repo_bytes == null ? "" : `, repo ${fmtBytes(i.repo_bytes)}`}`}
            </Fact>
          ))}
        </div>
      )}
    </Card>
  );
}

export function AuditCard({ chain, loading }: { chain: Overview["audit_chain"] | null; loading: boolean }) {
  return (
    <Card title="Audit chain" note="Tamper check of the audit log." icon={<ShieldCheck />} hue={chain?.ok === false ? "rose" : "emerald"} loading={loading || !chain} action={<CardLink href={AUDIT_HREF}>Open audit log</CardLink>}>
      {chain && (
        <div className="text-[13px]">
          <div className="mb-1">
            {chain.ok === true && <Badge tone="ok" dot>Verified</Badge>}
            {chain.ok === false && <Badge tone="err" dot>Broken{chain.bad_count ? `, ${chain.bad_count} ${chain.bad_count === 1 ? "entry" : "entries"}` : ""}</Badge>}
            {chain.ok === null && <Badge tone="neutral">Never verified</Badge>}
          </div>
          <Fact label="Entries">{chain.rows.toLocaleString()}</Fact>
          <Fact label="Chained">{chain.chained.toLocaleString()}</Fact>
          <Fact label="Before chaining">{chain.legacy.toLocaleString()}</Fact>
          <Fact label="Last checked">{chain.checked_at ? fmtWhen(chain.checked_at) : NO_DATA}</Fact>
        </div>
      )}
    </Card>
  );
}

const QUOTA_KINDS: Record<string, { label: string; unit: Unit }> = {
  max_concurrent_queries: { label: "Concurrent queries", unit: "count" },
  sql_seconds_per_day: { label: "SQL time", unit: "seconds" },
  export_rows_per_day: { label: "Exported rows", unit: "rows" },
  ai_tokens_per_day: { label: "AI tokens", unit: "tokens" },
  ai_spend_per_day: { label: "AI spend", unit: "usd" },
  serverless_spend_per_day: { label: "Serverless spend", unit: "usd" },
  storage_bytes: { label: "Storage", unit: "bytes" },
};

export function QuotasCard({ quotas, loading }: { quotas: Overview["quotas"] | undefined; loading: boolean }) {
  const limited = Object.entries(quotas?.workspace ?? {}).filter(([kind, q]) => q.limit !== null && kind in QUOTA_KINDS);
  return (
    <Card title="Quotas today" note="Workspace limits, counted per UTC day." icon={<Gauge />} hue="amber" loading={loading} action={<CardLink href="/settings/quotas">Manage</CardLink>}>
      {limited.length === 0 ? <EmptyState compact art="chart" title="No workspace limits" description="Set a limit on Quotas to see its use here." className="!py-3" /> : (
        <div className="grid gap-4">
          {limited.map(([kind, q]) => <UsageBar key={kind} label={QUOTA_KINDS[kind].label} unit={QUOTA_KINDS[kind].unit} used={q.used} limit={q.limit} />)}
        </div>
      )}
    </Card>
  );
}
