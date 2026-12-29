// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { EllipsisVertical, Plus } from "lucide-react";
import { api } from "@/app/lib";
import { useHasPermission } from "@/components/auth/session";
import { Badge, Button, IconButton, IconTile, Menu, Table, toast } from "@/components/shell";
import { CheckToggle, ConfirmDialog, EmptyState, SearchBox } from "@/components/ml/ui";
import type { Overview, Provider } from "../types";
import ConnectionModels from "./ConnectionModels";
import ProviderForm from "./ProviderForm";
import ProviderPicker, { GROUP_STYLE } from "./ProviderPicker";
import { GATEWAY_DENIED, compact, fmtDate } from "./ui";

export default function ProvidersTab({ data, reload }: { data: Overview; reload: () => void }) {
  const isAdmin = useHasPermission("admin.manage"); // every change to the gateway needs it; the server answers 403 otherwise
  const [picking, setPicking] = useState(false);
  const [form, setForm] = useState<{ spec: NonNullable<Overview["registry"][number]>; provider: Provider | null } | null>(null);
  const [removing, setRemoving] = useState<Provider | null>(null);
  const [modelsFor, setModelsFor] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [enabledOnly, setEnabledOnly] = useState(false);

  const stats = useMemo(() => {
    const out: Record<string, { models: number; tokens: number }> = {};
    for (const m of data.models) {
      const s = (out[m.provider_id] ??= { models: 0, tokens: 0 });
      s.models += 1;
      s.tokens += m.tokens_7d;
    }
    return out;
  }, [data.models]);
  const rows = data.providers.filter((p) => (!enabledOnly || p.enabled) && `${p.name} ${p.kind_label}`.toLowerCase().includes(q.toLowerCase()));

  async function toggle(p: Provider) {
    try { await api(`/api/gateway/providers/${p.id}`, { method: "PATCH", body: JSON.stringify({ enabled: !p.enabled }) }); toast.success(`${p.enabled ? "Turned off" : "Turned on"} ${p.name}`); reload(); } catch (e) { toast.error(e); }
  }

  return (
    <div>
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <SearchBox value={q} onChange={setQ} placeholder="Search by name or provider" className="w-[420px] max-w-full" />
        <CheckToggle checked={enabledOnly} onChange={setEnabledOnly}>Enabled only</CheckToggle>
        <Button className="ml-auto" variant="primary" icon={<Plus />} disabled={!isAdmin} title={isAdmin ? undefined : GATEWAY_DENIED} onClick={() => setPicking(true)}>Provider</Button>
      </div>
      <Table
        rows={rows} rowKey={(p) => p.id}
        columns={[
          { key: "name", header: "Name", width: "22%", cell: (p) => {
            const style = GROUP_STYLE[data.registry.find((r) => r.id === p.kind)?.group ?? ""] ?? GROUP_STYLE.Cloud;
            return <span className="flex min-w-0 items-center gap-2"><IconTile icon={style.icon} hue={style.hue} size="sm" /><span className="truncate font-medium">{p.name}</span></span>;
          } },
          { key: "kind", header: "Provider", width: "15%", cell: (p) => p.kind_label },
          { key: "where", header: "Location", width: "23%", cell: (p) => {
            const where = p.config.api_base || p.config.host || p.config.aws_region_name || (p.config.vertex_project ? `${p.config.vertex_project} / ${p.config.vertex_location}` : "");
            return where ? <span className="mono text-[12px]" title={where}>{where}</span> : <span className="text-[var(--muted)]">Provider default</span>;
          } },
          { key: "models", header: "Models", width: "8%", align: "right", cell: (p) => stats[p.id]?.models ?? 0 },
          { key: "tokens", header: "Total tokens (7d)", width: "12%", align: "right", cell: (p) => compact(stats[p.id]?.tokens ?? 0) },
          { key: "state", header: "Status", width: "9%", cell: (p) => (p.enabled ? <Badge tone="ok" dot>On</Badge> : <Badge>Off</Badge>) },
          { key: "created", header: "Created", width: "12%", cell: (p) => fmtDate(p.created_at) },
          { key: "menu", header: <span className="sr-only">Actions</span>, width: "40px", cell: (p) => (
            <Menu align="end" disabled={!isAdmin} trigger={<IconButton label={isAdmin ? `Actions for ${p.name}` : GATEWAY_DENIED} size="sm" icon={<EllipsisVertical />} disabled={!isAdmin} />} items={[
              { label: "Manage models", onSelect: () => setModelsFor(p.id) },
              { label: "Edit", onSelect: () => setForm({ spec: data.registry.find((r) => r.id === p.kind)!, provider: p }) },
              { label: p.enabled ? "Turn off" : "Turn on", onSelect: () => toggle(p) },
              { type: "separator" },
              { label: "Delete", danger: true, onSelect: () => setRemoving(p) },
            ]} />
          ) },
        ]}
        empty={data.providers.length === 0 ? (
          <EmptyState art="data" title="No providers yet"
            description="Add Azure OpenAI, Bedrock, Vertex AI, OpenAI, Anthropic and more, a local Ollama, or any OpenAI-compatible URL. Credentials are stored encrypted on the server and never sent back to the browser."
            action={<Button variant="primary" icon={<Plus />} disabled={!isAdmin} title={isAdmin ? undefined : GATEWAY_DENIED} onClick={() => setPicking(true)}>Provider</Button>} />
        ) : <EmptyState art="search" compact title="No providers match" description="Change the search or turn off Enabled only." />}
      />
      {picking && <ProviderPicker registry={data.registry} onClose={() => setPicking(false)} onPick={(spec) => { setPicking(false); setForm({ spec, provider: null }); }} />}
      {form && (
        <ProviderForm spec={form.spec} provider={form.provider} onClose={() => setForm(null)}
          onSaved={(saved, created) => { setForm(null); reload(); if (created) setModelsFor(saved.id); }} />
      )}
      {modelsFor && data.providers.some((p) => p.id === modelsFor) && (
        <ConnectionModels providers={data.providers} registry={data.registry} models={data.models} initialId={modelsFor} onClose={() => setModelsFor(null)} onChanged={reload} />
      )}
      {removing && (
        <ConfirmDialog title="Delete provider" confirmLabel="Delete" onCancel={() => setRemoving(null)}
          message={<>Delete <strong>{removing.name}</strong> and its {stats[removing.id]?.models ?? 0} model endpoint(s)? The stored credentials are erased and the models leave every route.</>}
          onConfirm={async () => { await api(`/api/gateway/providers/${removing.id}`, { method: "DELETE" }); setRemoving(null); toast.success(`Deleted ${removing.name}`); reload(); }} />
      )}
    </div>
  );
}
