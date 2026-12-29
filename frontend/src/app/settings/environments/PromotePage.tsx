// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Page } from "@/components/admin/SettingsShell";
import { Rocket } from "lucide-react";
import { Tabs } from "@/components/shell";
import { EnvGate } from "./EnvGate";
import { EnvTabs } from "./EnvTabs";
import { HistoryList } from "./HistoryList";
import { PromoteForm } from "./PromoteForm";

type Tab = "promote" | "history";

export default function PromotePage() {
  const [tab, setTab] = useState<Tab>("promote");
  return (
    <EnvGate title="Promote">
      <Page title="Promote" icon={<Rocket />} iconHue="violet" description="Copy queries, notebooks, dashboards, jobs and other assets from one environment to another, review the differences first, and roll back if needed.">
        <EnvTabs active="promote" />
        <Tabs<Tab> className="mb-6" value={tab} onChange={setTab} tabs={[{ value: "promote", label: "Promote" }, { value: "history", label: "History" }]} />
        {tab === "promote" ? <PromoteForm onHistory={() => setTab("history")} /> : <HistoryList />}
      </Page>
    </EnvGate>
  );
}
