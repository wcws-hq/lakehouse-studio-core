// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Network, RefreshCw } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback } from "react";
import { api } from "@/app/lib";
import { LearnMore } from "@/components/help/LearnMore";
import { Button, PageHeader, Select, StatusDot, Tabs, toast } from "@/components/shell";
import { timeAgo } from "@/components/workspace/ui";
import Explorer from "./Explorer";
import Glossary from "./Glossary";
import Insights from "./Insights";
import { GRAPH_TABS, type GraphTab } from "./kinds";
import { refreshGraph, useGraphStatus, usePermissions } from "./useGraph";

const INTERVAL_LABEL = (m: number) => (m === 0 ? "Off" : m < 60 ? `Every ${m} minutes` : m === 60 ? "Every hour" : m < 1440 ? `Every ${m / 60} hours` : "Every day");

export default function GraphPage() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const tab: GraphTab = GRAPH_TABS.find((t) => t.value === params.get("tab"))?.value ?? "explorer";
  const { status, failed, reload } = useGraphStatus();
  const { canWrite, isAdmin } = usePermissions();
  const running = !!status?.running;
  const last = status?.last;

  const go = useCallback((next: GraphTab) => {
    const q = new URLSearchParams();
    if (next !== "explorer") q.set("tab", next);
    router.replace(q.size ? `${pathname}?${q}` : pathname);
  }, [router, pathname]);

  async function setInterval_(minutes: number) {
    try { await api("/api/graph/schedule", { method: "PUT", body: JSON.stringify({ interval_minutes: minutes }) }); toast.success(minutes === 0 ? "Scheduled refresh turned off" : `Knowledge graph refreshes ${INTERVAL_LABEL(minutes).toLowerCase()}`); reload(); } catch { /* shown by api() */ }
  }

  const summary = !status ? (failed ? "Status unavailable" : "Checking status") : last?.finished_at
    ? `Updated ${timeAgo(last.finished_at)}${last.status === "partial" ? " with warnings" : last.status === "failed" ? ", last refresh failed" : ""}`
    : running ? "Building the graph" : "Not built yet";

  const tone = running ? "info" : !last?.finished_at ? "neutral" : last.status === "failed" ? "err" : last.status === "partial" ? "warn" : "ok";

  return (
    <div className="flex h-full min-h-0 flex-col max-md:overflow-auto">
      <div className="shrink-0 px-4 pt-4">
        <PageHeader className="!mb-3" icon={<Network />} iconHue="violet" title="Knowledge Graph"
          description={<>How your tables, queries, dashboards, jobs and models connect, with the people and terms around them. <LearnMore doc="knowledge-graph" anchor="explorer" /></>}
          actions={
            <Button variant="primary" icon={<RefreshCw className={running ? "animate-spin" : undefined} />} disabled={!canWrite || running} onClick={() => void refreshGraph()}>
              {running ? "Refreshing" : "Refresh"}
            </Button>
          }
          tabs={<Tabs className="max-md:flex-wrap" tabs={GRAPH_TABS.map((t) => ({ value: t.value, label: t.label }))} value={tab} onChange={go}
            trailing={
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <span className="inline-flex items-center gap-2 whitespace-nowrap text-[12px] text-[var(--muted)]" title={last?.errors.join("\n") || undefined}>
                  <StatusDot tone={tone} />{summary}{last && <span className="hidden text-[var(--faint)] min-[1250px]:inline">{` · ${last.nodes} entities, ${last.edges} relationships`}</span>}
                </span>
                {isAdmin && status && (
                  <Select className="!h-7 !min-w-[190px]" aria-label="Scheduled refresh" value={String(status.interval_minutes)} onChange={(v) => void setInterval_(Number(v))}
                    options={status.intervals.map((m) => ({ value: String(m), label: `Auto refresh: ${INTERVAL_LABEL(m)}` }))} />
                )}
              </div>
            } />} />
      </div>
      <div className="min-h-0 flex-1 max-md:min-h-[680px]">
        {tab === "explorer" && <Explorer built={!!last?.finished_at} />}
        {tab === "glossary" && <div className="h-full overflow-auto"><Glossary /></div>}
        {tab === "insights" && <div className="h-full overflow-auto"><Insights /></div>}
      </div>
    </div>
  );
}
