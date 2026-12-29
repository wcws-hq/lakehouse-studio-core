// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Binary, EllipsisVertical, Layers } from "lucide-react";
import { api } from "@/app/lib";
import { useHasPermission } from "@/components/auth/session";
import { Badge, Button, EmptyState, IconButton, Menu, Page, PageHeader, Skeleton, Tabs, toast } from "@/components/shell";
import { ConfirmDialog, ErrorBox, useFetch } from "@/components/ml/ui";
import { ObjectAccessButton } from "@/components/rbac/ObjectAccessDialog";
import type { ModelRow, Overview } from "../types";
import { EditEndpointDialog, QueryDialog, TestDialog } from "./EndpointDialogs";
import MetricsTab from "./MetricsTab";
import OverviewTab from "./OverviewTab";
import RateLimitsTab from "./RateLimitsTab";
import RoutingTab from "./RoutingTab";
import { CopyButton, gatewayHref } from "./ui";

const TABS = [
  { value: "overview", label: "Overview" },
  { value: "routing", label: "Routing" },
  { value: "metrics", label: "Metrics" },
  { value: "rate-limits", label: "Rate limits" },
  { value: "permissions", label: "Permissions" },
] as const;
type TabId = (typeof TABS)[number]["value"];

export default function EndpointDetail({ name }: { name: string }) {
  const router = useRouter();
  const search = useSearchParams();
  const isAdmin = useHasPermission("admin.manage"); // changing an endpoint, its routing and its limits needs it; the server answers 403 otherwise
  const { data, error, reload } = useFetch<Overview>("/api/gateway/overview", 5000);
  const perms = useFetch<{ restricted: boolean }>(`/api/ml-permissions/gateway-endpoint/${encodeURIComponent(name)}`);
  const [dialog, setDialog] = useState<"query" | "test" | "edit" | "delete" | null>(null);

  const model = data?.models.find((m) => m.alias === name);
  // Someone who may only query this endpoint sees the Overview (code, docs and the Query dialog). Metrics, rate limits and access are for its managers, routing for administrators.
  const shown = TABS.filter((t) => t.value === "overview" || (t.value === "routing" ? isAdmin : !!model?.can_manage));
  const tab: TabId = shown.some((t) => t.value === search.get("tab")) ? (search.get("tab") as TabId) : "overview";
  const setTab = (t: string) => router.replace(gatewayHref(name, t === "overview" ? undefined : t));

  async function patch(m: ModelRow, body: object, done: string) {
    try { await api(`/api/gateway/models/${m.id}`, { method: "PATCH", body: JSON.stringify(body) }); toast.success(done); reload(); } catch (e) { toast.error(e); }
  }

  if (error && !data) return <Page><ErrorBox>{error}</ErrorBox></Page>;
  if (!data) {
    return (
      <Page>
        <div className="mb-4 flex items-center gap-3"><Skeleton className="size-10 rounded-[10px]" /><div className="space-y-2"><Skeleton className="h-5 w-56" /><Skeleton className="h-3 w-80" /></div></div>
        <Skeleton className="mb-4 h-8 w-full max-w-[520px]" />
        <Skeleton className="h-[220px] w-full rounded-xl" />
      </Page>
    );
  }
  if (!model) {
    return (
      <Page>
        <EmptyState art="search" title="Endpoint not found" description={<>There is no endpoint named {name}. It may have been renamed or deleted.</>} action={<Button href="/ai-gateway">Back to AI Gateway</Button>} />
      </Page>
    );
  }

  const usable = model.enabled && model.provider_enabled;
  const embedding = model.kind === "embedding";
  return (
    <Page>
      <PageHeader
        breadcrumb={[{ label: "AI Gateway", href: "/ai-gateway" }, { label: "Models", href: "/ai-gateway" }, { label: model.alias }]}
        icon={embedding ? <Binary /> : <Layers />} iconHue={embedding ? "cyan" : "violet"}
        title={<span className="inline-flex max-w-full items-center gap-1 align-middle"><span className="truncate">{model.alias}</span><CopyButton text={model.alias} label="Copy endpoint name" what="Name" /></span>}
        description={
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <Badge tone={embedding ? "cyan" : "violet"}>{embedding ? "Embedding" : "Chat"}</Badge>
            <Badge tone={usable ? "ok" : "warn"} dot>{usable ? "Enabled" : model.enabled ? "Provider off" : "Off"}</Badge>
            {data.default_model === model.alias && <Badge tone="info">Default</Badge>}
            <span className="min-w-0 truncate">Served by {model.provider_name}{model.upstream && <> as <span className="mono text-[12px]">{model.upstream}</span></>}</span>
          </span>
        }
        actions={
          <>
            {model.kind === "chat" && <Button variant="primary" href={`/playground?model=${encodeURIComponent(model.alias)}`} aria-disabled={!usable}>Chat in playground</Button>}
            <Menu align="end" trigger={<IconButton label="More actions" icon={<EllipsisVertical />} className="border border-[var(--control-border)]" />} items={[
              { label: "Query", disabled: !usable, onSelect: () => setDialog("query") },
              ...(isAdmin ? [
                { label: "Test connection", disabled: !usable, onSelect: () => setDialog("test") },
                { type: "separator" as const },
                { label: "Edit name and prices", onSelect: () => setDialog("edit") },
                ...(model.kind === "chat" && data.default_model !== model.alias ? [{ label: "Make default model", onSelect: async () => { try { await api("/api/gateway/default-model", { method: "PUT", body: JSON.stringify({ alias: model.alias }) }); toast.success(`${model.alias} is now the default model`); reload(); } catch (e) { toast.error(e); } } }] : []),
                { label: model.enabled ? "Turn off" : "Turn on", onSelect: () => patch(model, { enabled: !model.enabled }, `${model.enabled ? "Turned off" : "Turned on"} ${model.alias}`) },
                { type: "separator" as const },
                { label: "Delete", danger: true, onSelect: () => setDialog("delete") },
              ] : []),
            ]} />
          </>
        }
        tabs={<Tabs tabs={shown.map((t) => ({ ...t }))} value={tab} onChange={setTab} />}
      />

      {tab === "overview" && <OverviewTab data={data} model={model} restricted={!!perms.data?.restricted} goTab={setTab} onChanged={() => reload()} />}
      {tab === "routing" && <RoutingTab key={model.updated_at} data={data} model={model} onChanged={() => reload()} />}
      {tab === "metrics" && <MetricsTab alias={model.alias} id={model.id} />}
      {tab === "rate-limits" && <RateLimitsTab model={model} onChanged={() => reload()} />}
      {tab === "permissions" && (
        <div className="max-w-[760px]">
          <p className="mb-4 text-[var(--muted)]">Who can use this endpoint. With no entries every signed-in user can query it. Once you add entries, only people with Can query or stronger can query it, in the Playground, in the apps and with a virtual key. Can query is all someone needs to use the endpoint, and it changes nothing.</p>
          <ObjectAccessButton kind="gateway-endpoint" objectId={model.alias} title={model.alias} onChanged={() => perms.reload()} />
        </div>
      )}

      {dialog === "query" && <QueryDialog model={model} onClose={() => setDialog(null)} />}
      {dialog === "test" && <TestDialog model={model} onClose={() => setDialog(null)} />}
      {dialog === "edit" && <EditEndpointDialog model={model} onClose={() => setDialog(null)} onSaved={(m) => { setDialog(null); if (m.alias !== name) router.replace(gatewayHref(m.alias, tab === "overview" ? undefined : tab)); else reload(); }} />}
      {dialog === "delete" && (
        <ConfirmDialog title="Delete endpoint" confirmLabel="Delete" onCancel={() => setDialog(null)}
          message={<>Delete <strong>{model.alias}</strong> from the gateway? Apps that call this name will get an error, and its permissions and routes are removed. The provider and its key stay.</>}
          onConfirm={async () => { await api(`/api/gateway/models/${model.id}`, { method: "DELETE" }); toast.success(`Deleted ${model.alias}`); router.push("/ai-gateway"); }} />
      )}
    </Page>
  );
}
