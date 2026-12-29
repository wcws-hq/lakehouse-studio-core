// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { TriangleAlert } from "lucide-react";
import { Button, IconTile } from "@/components/shell";
import { RecentErrorsCard, SlowQueriesCard } from "./ErrorCards";
import { KpiRow } from "./KpiRow";
import { SeriesCharts } from "./SeriesCharts";
import { InstancesCard, SchedulersCard, ServicesCard } from "./ServiceCards";
import { AuditCard, BackupCard, GatewayCard, LakebaseCard, QuotasCard } from "./StatusCards";
import type { Environments, Overview } from "./types";
import { DiskCard, QueuesCard, WarehousesCard } from "./WorkCards";
import { fmtWhen } from "./ui";

function FiringBanner({ firing, onReview }: { firing: Overview["alerts"]["firing"]; onReview: () => void }) {
  if (firing.length === 0) return null;
  return (
    <div role="alert" className="flex items-start gap-3 rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-4 py-3 shadow-[0_0_28px_-14px_var(--err)]">
      <IconTile icon={<TriangleAlert />} hue="rose" size="md" glow />
      <div className="min-w-0 flex-1">
        <div className="font-semibold text-[var(--err)]">{firing.length === 1 ? "1 health rule is firing" : `${firing.length} health rules are firing`}</div>
        <ul className="mt-1 text-[13px]">
          {firing.map((f) => (
            <li key={f.rule}>
              <span className="font-medium">{f.name}</span>
              <span className="text-[var(--muted)]">{f.value !== null ? `, now ${f.value}` : ""}{f.since ? `, since ${fmtWhen(f.since)}` : ""}</span>
            </li>
          ))}
        </ul>
      </div>
      <Button size="sm" onClick={onReview}>Review rules</Button>
    </div>
  );
}

export function OverviewTab({ data, envs, onReviewRules }: { data: Overview | null; envs: Environments | null; onReviewRules: () => void }) {
  const loading = data === null;
  return (
    <div className="flex flex-col gap-3">
      {data && <FiringBanner firing={data.alerts.firing} onReview={onReviewRules} />}
      <KpiRow data={data} />
      <SeriesCharts points={data?.series.points ?? null} loading={loading} />
      <InstancesCard envs={envs} />
      <div className="grid gap-3 lg:grid-cols-2">
        <ServicesCard sidecars={data?.sidecars ?? null} loading={loading} />
        <SchedulersCard schedulers={data?.schedulers ?? null} loading={loading} />
      </div>
      <div className="grid gap-3 lg:grid-cols-2">
        <QueuesCard queues={data?.queues ?? null} loading={loading} />
        <div className="flex min-w-0 flex-col gap-3">
          <WarehousesCard warehouses={data?.warehouses ?? null} loading={loading} />
          <GatewayCard gateway={data?.gateway ?? null} loading={loading} />
        </div>
      </div>
      <DiskCard disk={data?.disk ?? null} loading={loading} />
      <div className="grid gap-3 lg:grid-cols-3">
        <BackupCard backup={data?.backup} loading={loading} />
        <AuditCard chain={data?.audit_chain ?? null} loading={loading} />
        <QuotasCard quotas={data?.quotas} loading={loading} />
      </div>
      <LakebaseCard lakebase={data?.lakebase} loading={loading} />
      <RecentErrorsCard errors={data?.recent_errors ?? null} loading={loading} />
      <SlowQueriesCard queries={data?.slow_queries ?? null} loading={loading} />
    </div>
  );
}
