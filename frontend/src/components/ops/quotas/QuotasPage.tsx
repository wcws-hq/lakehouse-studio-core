// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Gauge } from "lucide-react";
import { useState } from "react";
import { Page } from "@/components/admin/SettingsShell";
import type { Principal } from "@/components/admin/types";
import { ErrorBanner, useFetch } from "@/components/admin/ui";
import RateLimitsCard from "@/components/ops/limits/RateLimitsCard";
import { Tabs } from "@/components/shell";
import LimitsTab from "./LimitsTab";
import MyUsageTab from "./MyUsageTab";
import OverridesTab from "./OverridesTab";
import OverviewTab from "./OverviewTab";
import { UsageSkeleton } from "./UsageBar";
import type { QuotaConfig } from "./types";

type TabId = "overview" | "limits" | "overrides" | "mine";

export default function QuotasPage() {
  const me = useFetch<Principal>("/api/settings/whoami");
  const isAdmin = me.data?.permissions?.includes("admin.manage") ?? false;
  const config = useFetch<QuotaConfig>(isAdmin ? "/api/quotas" : null);
  const [tab, setTab] = useState<TabId>("overview");

  const description = "Limits on queries, SQL time, exports, AI use, serverless spend and storage, counted per UTC day. A request over a limit is refused with a message that says which limit and when it resets.";
  const error = me.error ?? config.error;

  return (
    <Page title="Quotas" icon={<Gauge />} iconHue="amber" description={description}>
      {error && <ErrorBanner>{error}</ErrorBanner>}
      <RateLimitsCard />
      {!me.data && !me.error && <UsageSkeleton label="Loading quotas" />}
      {me.data && !isAdmin && <MyUsageTab />}
      {isAdmin && !config.data && !config.error && <UsageSkeleton label="Loading limits" />}
      {isAdmin && config.data && (
        <>
          <Tabs<TabId> className="mb-6" value={tab} onChange={setTab} tabs={[
            { value: "overview", label: "Overview" },
            { value: "limits", label: "Limits" },
            { value: "overrides", label: "Per-user overrides", count: config.data.overrides.length },
            { value: "mine", label: "Your usage" },
          ]} />
          {tab === "overview" && <OverviewTab kinds={config.data.kinds} />}
          {tab === "limits" && <LimitsTab config={config.data} onSaved={config.reload} />}
          {tab === "overrides" && <OverridesTab config={config.data} onChanged={config.reload} />}
          {tab === "mine" && <MyUsageTab />}
        </>
      )}
    </Page>
  );
}
