// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Webhook } from "lucide-react";
import { useState } from "react";
import { Page } from "@/components/admin/SettingsShell";
import { ErrorBanner, useFetch } from "@/components/admin/ui";
import { Tabs } from "@/components/shell";
import DeliveriesTab from "./DeliveriesTab";
import SubscriptionsTab from "./SubscriptionsTab";
import { WEBHOOKS_API, type Subscription } from "./types";

type TabId = "subscriptions" | "deliveries" | "dead";

export default function WebhooksPage() {
  const [tab, setTab] = useState<TabId>("subscriptions");
  const subs = useFetch<{ items: Subscription[] }>(`${WEBHOOKS_API}/subscriptions`, 15000);
  const stats = useFetch<{ pending: number; retrying: number; dead: number }>(`${WEBHOOKS_API}/stats`, 15000);
  const items = subs.data?.items ?? [];
  const changed = () => { subs.reload(); stats.reload(); };

  return (
    <Page title="Webhooks" icon={<Webhook />} iconHue="violet"
      description="Send signed JSON requests to your own systems when events happen in this workspace: job and alert results, backups, quota and health changes, and every audit event. Failed deliveries are retried with growing waits.">
      {subs.error && <ErrorBanner>{subs.error}</ErrorBanner>}
      <Tabs<TabId> className="mb-5" value={tab} onChange={setTab} tabs={[
        { value: "subscriptions", label: "Subscriptions", count: subs.data?.items.length },
        { value: "deliveries", label: "Deliveries", count: stats.data ? stats.data.pending + stats.data.retrying : undefined },
        { value: "dead", label: "Dead letters", count: stats.data?.dead },
      ]} />
      {!(subs.error && !subs.data) && tab === "subscriptions" && <SubscriptionsTab subscriptions={subs.data ? items : null} reload={changed} />}
      {!(subs.error && !subs.data) && tab === "deliveries" && <DeliveriesTab subscriptions={items} onChanged={changed} />}
      {!(subs.error && !subs.data) && tab === "dead" && <DeliveriesTab subscriptions={items} deadOnly onChanged={changed} />}
    </Page>
  );
}
