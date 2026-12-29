// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { useParams, usePathname, useRouter, useSearchParams } from "next/navigation";
import { ChevronDown, MoreVertical, Pencil, Rocket } from "lucide-react";
import { Button, IconButton, Menu, Page, PageHeader, SkeletonText, Tabs, copyText } from "@/components/shell";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import { ErrorBox, RUN_MODELS_REASON, useCanRunModels, useFetch } from "../ui";
import { DeleteEndpointDialog } from "./DeleteEndpointDialog";
import { LogsTab } from "./LogsTab";
import { MetricsTab } from "./MetricsTab";
import { OverviewTab } from "./OverviewTab";
import { PermissionsTab } from "./PermissionsTab";
import { ModelPolicies } from "@/components/policies/ModelPolicies";
import { QueryModal } from "./QueryModal";
import type { Endpoint } from "./types";
import { LifecycleButton, StateBadge, endpointEditHref, invocationsUrl, servingCrumbs } from "./shared";

const TABS = [
  { value: "overview", label: "Overview" }, { value: "metrics", label: "Metrics" }, { value: "logs", label: "Logs" }, { value: "permissions", label: "Permissions" }, { value: "policies", label: "Policies" },
] as const;
type Tab = (typeof TABS)[number]["value"];

export function EndpointDetail() {
  const name = decodeURIComponent(useParams<{ name: string }>().name);
  const router = useRouter();
  const canChange = useCanChange(); // editing, sharing and deleting an endpoint are refused (403) to a read-only role; querying follows Can query on the endpoint
  const canRun = useCanRunModels(); // editing one re-points it, which runs the model's code: refused (403) without code.execute
  const pathname = usePathname();
  const search = useSearchParams();
  const requested = search.get("tab");
  const tab: Tab = TABS.some((t) => t.value === requested) ? (requested as Tab) : "overview";
  const [querying, setQuerying] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const { data: loaded, error, reload } = useFetch<Endpoint>(`/api/serving/${encodeURIComponent(name)}`, 3000);
  const data = loaded && loaded.name === name ? loaded : null;

  if (!data) {
    return (
      <Page>
        <PageHeader title={name} icon={<Rocket />} iconHue="cyan" breadcrumb={servingCrumbs(name)} />
        {error ? <><ErrorBox>{error}</ErrorBox><div className="mt-3"><Button href="/serving">Back to serving endpoints</Button></div></> : <SkeletonText lines={6} />}
      </Page>
    );
  }

  const setTab = (t: Tab) => router.replace(t === "overview" ? pathname : `${pathname}?tab=${t}`);

  return (
    <Page>
      <PageHeader title={name} icon={<Rocket />} iconHue="cyan" breadcrumb={servingCrumbs(name)} description={<span className="inline-flex items-center gap-3"><StateBadge endpoint={data} />{data.task && <span>{data.task}</span>}</span>}
        actions={<>
          <Button href={endpointEditHref(name)} icon={<Pencil />} disabled={!canChange || !canRun} title={!canChange ? READ_ONLY_REASON : canRun ? undefined : RUN_MODELS_REASON}>Edit configuration</Button>
          <LifecycleButton endpoint={data} onDone={reload} />
          <Menu align="end" trigger={<Button variant="primary" iconRight={<ChevronDown />}>Use</Button>} items={[
            { label: "Query", disabled: !data.access?.can_query, description: data.access?.can_query ? undefined : "You need Can query on this endpoint.", onSelect: () => setQuerying(true) },
            { label: "Copy endpoint URL", onSelect: () => void copyText(invocationsUrl(data), "URL") },
          ]} />
          <Menu align="end" disabled={!canChange} trigger={<IconButton label={canChange ? "More actions" : READ_ONLY_REASON} icon={<MoreVertical />} disabled={!canChange} />} items={[
            { label: "Permissions", onSelect: () => setTab("permissions") },
            { type: "separator" },
            { label: "Delete", danger: true, onSelect: () => setDeleting(true) },
          ]} />
        </>}
        tabs={<Tabs tabs={[...TABS]} value={tab} onChange={setTab} />} />
      {error && <div className="mb-4"><ErrorBox>{error}</ErrorBox></div>}
      {tab === "overview" && <OverviewTab endpoint={data} />}
      {tab === "metrics" && <MetricsTab name={name} />}
      {tab === "logs" && <LogsTab name={name} />}
      {tab === "permissions" && <PermissionsTab name={name} />}
      {tab === "policies" && <ModelPolicies kind="serving-endpoint" object={name} />}
      {querying && <QueryModal endpoint={data} onClose={() => setQuerying(false)} onChanged={reload} />}
      {deleting && <DeleteEndpointDialog name={name} onClose={() => setDeleting(false)} onDeleted={() => router.push("/serving")} />}
    </Page>
  );
}
