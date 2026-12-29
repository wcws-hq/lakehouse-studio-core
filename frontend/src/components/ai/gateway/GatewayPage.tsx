// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Check, ChevronDown, HeartPulse, Network, Play, Route, RotateCw, ShieldCheck, Square, Copy } from "lucide-react";
import { api } from "@/app/lib";
import { useHasPermission } from "@/components/auth/session";
import { Badge, Button, Menu, Page, PageHeader, Tabs, copyText, toast } from "@/components/shell";
import { Banner, ErrorBox, useFetch } from "@/components/ml/ui";
import type { GatewayStatus, Overview } from "../types";
import KeysTab from "./KeysTab";
import ModelsTab from "./ModelsTab";
import ProvidersTab from "./ProvidersTab";
import UsageTab from "./UsageTab";
import AgentsTab from "../agents/AgentsTab";
import EvalsTab from "../agents/EvalsTab";
import McpsTab from "../agents/McpsTab";
import SkillsTab from "../agents/SkillsTab";
import { GATEWAY_DENIED, ListSkeleton, fmtMs } from "./ui";

const TABS = [
  { value: "models", label: "Models" },
  { value: "providers", label: "Providers" },
  { value: "keys", label: "Virtual keys" },
  { value: "usage", label: "Usage and spend" },
  { value: "agents", label: "Agents" },
  { value: "mcps", label: "MCPs" },
  { value: "skills", label: "Skills" },
  { value: "evals", label: "Evals" },
] as const;
type TabId = (typeof TABS)[number]["value"];
/** Tabs whose bodies fetch their own data, so they render while the overview loads or when the proxy is stopped. */
const SELF_LOADING: TabId[] = ["usage", "agents", "mcps", "skills", "evals"];
const COLUMNS = {
  models: ["Name", "Configuration", "Total tokens (7d)", "Location", "Created by", "Tags", "Last modified"],
  providers: ["Name", "Provider", "Location", "Models", "Total tokens (7d)", "Status", "Created"],
  keys: ["Name", "User", "Key", "Models", "Spend / budget", "Rate limit", "Requests", "Expires"],
};

const STATE: Record<GatewayStatus["state"], { label: string; tone: "ok" | "info" | "err" | "neutral" }> = {
  running: { label: "Running", tone: "ok" }, starting: { label: "Starting", tone: "info" }, error: { label: "Failed", tone: "err" }, stopped: { label: "Stopped", tone: "neutral" },
};

type Health = { healthy: unknown[]; unhealthy: { error?: string; model?: string }[]; elapsed_ms: number };

export default function GatewayPage() {
  const router = useRouter();
  const search = useSearchParams();
  const isAdmin = useHasPermission("admin.manage"); // changing the gateway and reading virtual keys need it; the server answers 403 otherwise
  const canActivity = useHasPermission("admin.manage", "ai.activity.read"); // request logs and usage hold everyone's prompts' metadata and spend
  const shownTabs = TABS.filter((t) => (t.value !== "keys" || isAdmin) && (t.value !== "usage" || canActivity));
  const tab: TabId = shownTabs.some((t) => t.value === search.get("tab")) ? (search.get("tab") as TabId) : "models";
  const setTab = (t: TabId) => router.replace(t === "models" ? "/ai-gateway" : `/ai-gateway?tab=${t}`);

  const { data, error, reload } = useFetch<Overview>("/api/gateway/overview", 3000);
  const [busy, setBusy] = useState<string | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [stoppedByUser, setStoppedByUser] = useState(false);

  const gw = data?.gateway;
  const state = gw?.state;

  async function act(name: "start" | "stop" | "restart") {
    setBusy(name);
    setHealth(null);
    setStoppedByUser(name === "stop");
    try { await api(`/api/gateway/${name}`, { method: "POST" }); toast.success(name === "start" ? "Gateway started" : name === "stop" ? "Gateway stopped" : "Gateway restarted"); reload(); } catch (e) { toast.error(e); } finally { setBusy(null); }
  }

  // The proxy starts lazily: opening this page with models configured is the first reason to need it. A restart of the API process
  // also stops it, so start it again unless the user pressed Stop.
  const hasModels = (data?.models.length ?? 0) > 0;
  useEffect(() => {
    if (state === "stopped" && hasModels && !stoppedByUser && isAdmin) {
      api("/api/gateway/start", { method: "POST" }).then(reload).catch((e) => toast.error(e));
    }
  }, [state, hasModels, stoppedByUser, isAdmin, reload]);

  async function checkHealth() {
    setBusy("health");
    try { setHealth(await api<Health>("/api/gateway/health")); } catch (e) { toast.error(e); } finally { setBusy(null); }
  }

  const running = gw?.state === "running" || gw?.state === "starting";
  const tabs = shownTabs.map((t) => ({ ...t, count: t.value === "models" ? data?.models.length : t.value === "providers" ? data?.providers.length : undefined }));
  return (
    <Page>
      <PageHeader
        icon={<Network />} iconHue="violet"
        title="AI Gateway"
        description="Govern and access your AI through one OpenAI-compatible endpoint."
        actions={
          <>
            {gw && <Badge tone={STATE[gw.state].tone} dot>{STATE[gw.state].label}{gw.stale_config && gw.state === "running" ? ", restart pending" : ""}</Badge>}
            <Menu align="end" width={320} trigger={<Button icon={<ShieldCheck />} iconRight={<ChevronDown />}>Govern</Button>} items={[
              { label: "Model routing", description: "Choose which model each part of the workspace uses", icon: <Route />, href: "/ai-gateway/routing" },
              { type: "separator" },
              { type: "label", label: gw ? `LiteLLM ${gw.version} at ${gw.host}:${gw.port}` : "Gateway" },
              ...(running
                ? [
                    { label: busy === "health" ? "Checking..." : "Health check", icon: <HeartPulse />, disabled: !isAdmin || busy !== null || gw?.state !== "running", onSelect: checkHealth },
                    { label: "Restart gateway", icon: <RotateCw />, disabled: !isAdmin || busy !== null, onSelect: () => act("restart") },
                    { label: "Stop gateway", icon: <Square />, disabled: !isAdmin || busy !== null, onSelect: () => act("stop") },
                  ]
                : [{ label: busy === "start" ? "Starting..." : "Start gateway", icon: <Play />, disabled: !isAdmin || busy !== null || !gw, onSelect: () => act("start") }]),
              { type: "separator" },
              { label: "Copy base URL", description: gw?.base_url, icon: <Copy />, disabled: !gw, onSelect: () => { if (gw) void copyText(gw.base_url, "URL"); } },
            ]} />
          </>
        }
        tabs={<Tabs tabs={tabs} value={tab} onChange={setTab} />}
      />

      {error && <ErrorBox>{error}</ErrorBox>}
      {gw?.error && <pre className="mono mb-4 max-h-40 overflow-auto whitespace-pre-wrap rounded border border-[var(--err)] bg-[var(--err-bg)] p-3 text-[12px] text-[var(--err)]">{gw.error}</pre>}
      {gw?.state === "stopped" && stoppedByUser && (
        <Banner>
          <div className="flex items-center gap-3">
            <span className="min-w-0 flex-1">The gateway is stopped, so endpoints, virtual keys and every feature that calls a model are unavailable until you start it.</span>
            <Button size="sm" variant="primary" icon={<Play />} loading={busy === "start"} disabled={!isAdmin} title={isAdmin ? undefined : GATEWAY_DENIED} onClick={() => act("start")}>Start gateway</Button>
          </div>
        </Banner>
      )}
      {health && (
        <Banner tone={health.unhealthy.length ? "warn" : "info"} onDismiss={() => setHealth(null)}>
          <span className="inline-flex items-center gap-1 text-[var(--ok)]"><Check size={14} />{health.healthy.length} healthy</span>
          <span className="mx-2 text-[var(--muted)]">/</span>
          <span className={health.unhealthy.length ? "text-[var(--err)]" : "text-[var(--muted)]"}>{health.unhealthy.length} unhealthy</span>
          <span className="ml-3 text-[var(--muted)]">checked in {fmtMs(health.elapsed_ms)} with GET /health</span>
          {health.unhealthy.map((u, i) => <div key={i} className="mt-1 text-[var(--err)]">{u.model}: {(u.error ?? "").slice(0, 200)}</div>)}
        </Banner>
      )}

      {tab === "usage" && <UsageTab />}
      {tab === "agents" && <AgentsTab />}
      {tab === "mcps" && <McpsTab />}
      {tab === "skills" && <SkillsTab />}
      {tab === "evals" && <EvalsTab />}
      {!SELF_LOADING.includes(tab) && !data && !error && <ListSkeleton headers={COLUMNS[tab as keyof typeof COLUMNS]} />}
      {data && tab === "models" && <ModelsTab data={data} reload={reload} goKeys={() => setTab("keys")} />}
      {data && tab === "providers" && <ProvidersTab data={data} reload={reload} />}
      {data && tab === "keys" && <KeysTab data={data} />}
    </Page>
  );
}
