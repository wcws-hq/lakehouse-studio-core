// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Bug } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback } from "react";
import { Page, PageHeader, Tabs, type TabItem } from "@/components/shell";
import { ActivityTab } from "./ActivityTab";
import { DIAG_HREF, qs, type DiagAccess } from "./api";
import { DiagGate } from "./Gate";
import { IssuesTab } from "./IssuesTab";
import { LiveTab } from "./LiveTab";
import { OverviewTab } from "./OverviewTab";
import { ReportsTab } from "./ReportsTab";
import { SettingsTab } from "./SettingsTab";
import { TraceTab } from "./TraceTab";
import { UsersTab } from "./UsersTab";

type TabId = "overview" | "issues" | "activity" | "users" | "trace" | "live" | "reports" | "settings";

function Body({ access }: { access: DiagAccess }) {
  const router = useRouter();
  const params = useSearchParams();
  const asked = params.get("tab");
  const tabs: TabItem<TabId>[] = [
    { value: "overview", label: "Overview" },
    { value: "issues", label: "Issues" },
    { value: "activity", label: "Activity" },
    ...(access.users ? [{ value: "users" as const, label: "Users" }] : []),
    { value: "trace", label: "Trace" },
    { value: "live", label: "Live" },
    { value: "reports", label: "Reports" },
    { value: "settings", label: "Settings" },
  ];
  const tab: TabId = tabs.some((t) => t.value === asked) ? (asked as TabId) : "overview";
  const go = useCallback((next: TabId) => router.replace(`${DIAG_HREF}${next === "overview" ? "" : qs({ tab: next })}`, { scroll: false }), [router]);
  const traceId = params.get("id") ?? "";

  return (
    <Page>
      <PageHeader icon={<Bug />} iconHue="rose" title="Diagnostics" breadcrumb={[{ label: "Operations", href: "/ops" }, { label: "Diagnostics" }]}
        description="Errors, requests and traces from the browser, the API and background work, so any problem can be traced back to what happened." />
      <Tabs<TabId> className="mb-4" aria-label="Diagnostics sections" value={tab} onChange={go} tabs={tabs} />
      {tab === "overview" && <OverviewTab />}
      {tab === "issues" && <IssuesTab access={access} />}
      {tab === "activity" && <ActivityTab access={access} />}
      {tab === "users" && access.users && <UsersTab />}
      {tab === "trace" && <TraceTab key={traceId} initialId={traceId} />}
      {tab === "live" && <LiveTab />}
      {tab === "reports" && <ReportsTab access={access} />}
      {tab === "settings" && <SettingsTab access={access} />}
    </Page>
  );
}

export default function DiagnosticsPage() {
  return <DiagGate need="read">{(access) => <Body access={access} />}</DiagGate>;
}
