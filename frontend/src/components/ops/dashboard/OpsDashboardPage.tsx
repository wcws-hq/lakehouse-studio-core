// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Activity, Bug, RefreshCw, TriangleAlert } from "lucide-react";
import { useState } from "react";
import { Badge, Button, EmptyState, IconButton, Page, PageHeader, StatusDot, Tabs, cx } from "@/components/shell";
import { AlertsTab } from "./AlertsTab";
import { MetricsTab } from "./MetricsTab";
import { OverviewTab } from "./OverviewTab";
import { TelemetryTab } from "./TelemetryTab";
import type { Environments, Overview } from "./types";
import { fmtClock } from "./ui";
import { usePolling } from "./usePolling";

type TabId = "overview" | "alerts" | "telemetry" | "metrics";

/** Polling state as the header shows it: live while reads succeed, reconnecting (with the age of the figures on screen) after a failed one, paused while the tab is hidden. */
function LiveIndicator({ active, failing, denied, updatedAt }: { active: boolean; failing: boolean; denied: boolean; updatedAt: number | null }) {
  const tone = !active ? "neutral" : denied ? "err" : failing ? "warn" : "ok";
  const word = !active ? "Paused" : denied ? "No access" : failing ? "Reconnecting" : updatedAt === null ? "Connecting" : "Live";
  return (
    <span role="status" aria-live="polite" className={cx("flex h-7 items-center gap-2 whitespace-nowrap rounded-full border px-3 text-[12px] text-[var(--muted)]", failing && active && !denied ? "border-[var(--accent-5-line)] bg-[var(--warn-bg)]" : "border-[var(--line)] bg-[var(--surface-1)]")}>
      <StatusDot tone={updatedAt === null && !failing && active ? "info" : tone} className={tone === "ok" && updatedAt !== null ? "animate-pulse" : undefined} />
      <span className="font-medium text-[var(--text)]">{word}</span>
      <span className="min-w-[96px] tabular-nums">{updatedAt !== null ? `${failing ? "Last update" : "Updated"} ${fmtClock(updatedAt)}` : denied ? "metrics.read needed" : failing ? "No update yet" : "Loading figures"}</span>
    </span>
  );
}

export default function OpsDashboardPage() {
  const [tab, setTab] = useState<TabId>("overview");
  const overview = usePolling<Overview>("/api/ops/overview", 5000);
  const envs = usePolling<Environments>("/api/environments", 15000);
  // Polled slowly so a failed first read heals itself instead of leaving the controls off.
  const me = usePolling<{ permissions?: string[] }>("/api/settings/whoami", 30000);
  const access = me.data ? me.data.permissions?.includes("admin.manage") === true : undefined;
  const diagnostics = me.data?.permissions?.includes("diagnostics.read") === true;
  const { data, error } = overview;

  const header = (
    <PageHeader icon={<Activity />} iconHue="amber" title="Operations" description="How this server is doing right now: traffic, services, queues, storage, and the alerts that tell you when something needs attention."
      actions={(
        <>
          {diagnostics && <Button href="/ops/diagnostics" icon={<Bug />}>Diagnostics</Button>}
          {data && <Badge tone="info">{data.environment}</Badge>}
          <LiveIndicator active={overview.active} failing={error !== null} denied={error?.status === 403} updatedAt={overview.updatedAt} />
          <IconButton label="Refresh now" icon={<RefreshCw className={overview.fetching ? "animate-spin" : undefined} />} onClick={() => { overview.refresh(); envs.refresh(); }} />
        </>
      )} />
  );

  if (!data && error?.status === 403) {
    return (
      <Page>
        {header}
        <EmptyState title="You need the metrics.read permission" description="Operations shows server health and statements that ran in this workspace, so it is limited to roles that hold metrics.read. Ask a workspace admin to add it to your role." />
      </Page>
    );
  }
  if (!data && error) {
    return (
      <Page>
        {header}
        <EmptyState title="Could not load the operations data" description={error.message} action={<Button onClick={overview.refresh}>Try again</Button>} />
      </Page>
    );
  }

  const firing = data?.alerts.firing.length ?? 0;
  return (
    <Page>
      {header}
      {error && data && (
        <p role="alert" className="mb-3 flex items-center gap-2 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2 text-[13px] text-[var(--warn)]">
          <TriangleAlert size={16} className="shrink-0" aria-hidden />
          <span>The last update failed: {error.message.replace(/\.$/, "")}. Showing the previous figures and trying again every few seconds.</span>
        </p>
      )}
      <Tabs<TabId> className="mb-4" value={tab} onChange={setTab} tabs={[
        { value: "overview", label: "Overview" },
        { value: "alerts", label: "Alerts", count: firing > 0 ? firing : undefined },
        { value: "telemetry", label: "Telemetry" },
        { value: "metrics", label: "Metrics" },
      ]} />
      {tab === "overview" && <OverviewTab data={data} envs={envs.data} onReviewRules={() => setTab("alerts")} />}
      {tab === "alerts" && <AlertsTab access={access} />}
      {tab === "telemetry" && <TelemetryTab access={access} />}
      {tab === "metrics" && <MetricsTab managed={envs.data?.managed ?? false} />}
    </Page>
  );
}
