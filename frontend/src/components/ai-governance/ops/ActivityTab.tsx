// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { KeyRound, Trash2 } from "lucide-react";
import { useState } from "react";
import { ErrorBanner, useFetch } from "@/components/admin/ui";
import { Card, CardLink } from "@/components/ops/dashboard/ui";
import { Chip, EmptyState, Skeleton } from "@/components/shell";
import { GOV_BASE } from "../types";
import { useAiAccess } from "../access";
import ActivityCharts from "./ActivityCharts";
import DecisionLog from "./DecisionLog";
import GuardStatusCard from "./GuardStatusCard";
import type { ActivitySeries, ActivitySummary, QuotaUse, RetentionOverview, RotationInfo } from "./types";
import { Stat, fmtDateTime, fmtInt, fmtMillis } from "./ui";

const PERIODS = [
  { id: "24h", label: "Last 24 hours", days: 1, bucket: "hour" },
  { id: "7d", label: "Last 7 days", days: 7, bucket: "day" },
  { id: "30d", label: "Last 30 days", days: 30, bucket: "day" },
] as const;
type PeriodId = (typeof PERIODS)[number]["id"];

const quotaText = (q: QuotaUse, unit: string) => (q.limit ? `${fmtInt(Math.round(q.used))} of ${fmtInt(q.limit)} ${unit}` : `${fmtInt(Math.round(q.used))} ${unit}, no limit`);

function StatusCards({ canSeeKeys }: { canSeeKeys: boolean }) {
  const retention = useFetch<RetentionOverview>("/api/ai-governance/retention");
  const rotation = useFetch<RotationInfo>(canSeeKeys ? "/api/ai-protection/rotation" : null);
  const last = retention.data?.last_run;
  return (
    <div className="grid gap-3 lg:grid-cols-2">
      <Card title="Retention purge" icon={<Trash2 />} hue="amber" note="What the last scheduled or manual purge removed." action={<CardLink href={`${GOV_BASE}/retention`}>Open retention</CardLink>}
        loading={!retention.data && !retention.error}>
        {retention.error ? <p className="text-[var(--err)]">{retention.error}</p> : last ? (
          <p>Last purge {fmtDateTime(last.ts)} ({last.trigger}): {fmtInt(last.deleted_total)} removed, {fmtInt(last.skipped_total)} kept by legal hold. Next run {fmtDateTime(retention.data?.next_run_at)}.</p>
        ) : <p className="text-[var(--muted)]">No purge has run yet. Next run {fmtDateTime(retention.data?.next_run_at)}.</p>}
      </Card>
      <Card title="Key rotation" icon={<KeyRound />} hue="violet" note="Data key and master key state." action={canSeeKeys ? <CardLink href={`${GOV_BASE}/encryption`}>Open encryption</CardLink> : undefined}
        loading={canSeeKeys && !rotation.data && !rotation.error}>
        {!canSeeKeys ? <p className="text-[var(--muted)]">Key state is visible to people who manage AI governance.</p> : rotation.error ? <p className="text-[var(--err)]">{rotation.error}</p> : rotation.data && (
          <p>
            Data key version {rotation.data.data_key.current ?? "n/a"}{rotation.data.data_key.in_flight ? ", a rotation is still re-sealing older content" : ", no rotation in flight"}.
            {" "}{rotation.data.master.unwrapped_keys_on_older_master === 0 ? "Every key is wrapped under the current master key." : `${rotation.data.master.unwrapped_keys_on_older_master} keys are still wrapped under an older master key.`}
          </p>
        )}
      </Card>
    </div>
  );
}

/** Activity dashboard: KPIs, charts, the decisions table and the status of retention and key rotation. Read only. */
export default function ActivityTab() {
  const { canManage } = useAiAccess();
  const [period, setPeriod] = useState<PeriodId>("7d");
  const p = PERIODS.find((x) => x.id === period) ?? PERIODS[1];
  const summary = useFetch<ActivitySummary>(`/api/ai-governance/activity/summary?days=${p.days}`);
  const series = useFetch<ActivitySeries>(`/api/ai-governance/activity/series?days=${p.days}&bucket=${p.bucket}`);
  const s = summary.data && summary.data.days === p.days ? summary.data : null;
  const ser = series.data && series.data.bucket === p.bucket ? series.data : null;
  const d = s?.by_decision;

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Period">
        {PERIODS.map((x) => <Chip key={x.id} selected={x.id === period} onClick={() => setPeriod(x.id)}>{x.label}</Chip>)}
      </div>
      {(summary.error || series.error) && <ErrorBanner>{summary.error ?? series.error}</ErrorBanner>}
      {!s && !summary.error && (
        <div role="status" aria-label="Loading AI activity" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">{Array.from({ length: 8 }, (_, i) => <Skeleton key={i} className="h-[84px]" />)}</div>
      )}
      {s && s.calls === 0 && (
        <EmptyState art="list" title="No AI calls in this period"
          description={<>The guard records a decision for every call to a model. To start, <a className="text-[var(--link)] hover:underline" href={`${GOV_BASE}/assignments`}>assign a governance template</a> to your workspace, then use Vyx or an agent. Calls appear here within seconds.</>} />
      )}
      {s && d && (
        <>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <Stat label="AI calls" value={fmtInt(s.calls)} note={`${fmtInt(d.allowed + d.warned)} passed unchanged`} />
            <Stat label="Blocked" value={fmtInt(d.blocked)} tone={d.blocked ? "err" : undefined} note="Stopped before reaching a model" />
            <Stat label="Redacted" value={fmtInt(d.redacted)} note="Sensitive text replaced" />
            <Stat label="Refused model" value={fmtInt(d.refused_model)} tone={d.refused_model ? "warn" : undefined} note="Model not allowed by the template" />
            <Stat label="Leak flags" value={fmtInt(d.leak_flagged)} tone={d.leak_flagged ? "warn" : undefined} note="Secrets found in an answer" />
            <Stat label="Preflight time" value={fmtMillis(s.preflight_ms.avg)} note={`p95 ${fmtMillis(s.preflight_ms.p95)}`} />
            <Stat label="Tokens" value={fmtInt(s.tokens_in + s.tokens_out)} note={`${fmtInt(s.tokens_in)} in, ${fmtInt(s.tokens_out)} out`} />
            <Stat label="AI quota today" value={s.quota.ai_tokens_per_day.utilisation === null ? "No limit" : `${Math.round(s.quota.ai_tokens_per_day.utilisation * 100)}%`}
              note={quotaText(s.quota.ai_tokens_per_day, "tokens")} />
          </div>
          {s.review_open > 0 && canManage && (
            <p className="text-[13px]">{fmtInt(s.review_open)} flagged {s.review_open === 1 ? "prompt waits" : "prompts wait"} for a decision. <CardLink href={`${GOV_BASE}/review`}>Open the review queue</CardLink></p>
          )}
          {s.truncated && <p className="text-[12px] text-[var(--muted)]">Reason and entity counts cover the most recent decisions only, because the period holds a very large number of them.</p>}
        </>
      )}
      <ActivityCharts summary={s} series={ser} loading={!s && !summary.error} />
      <StatusCards canSeeKeys={canManage} />
      {canManage && <GuardStatusCard />}
      {s && s.calls > 0 && <DecisionLog summary={s} />}
    </div>
  );
}
