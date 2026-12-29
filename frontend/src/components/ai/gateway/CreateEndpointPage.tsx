// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Check, Cloud, Layers, Plus, Server } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Field, IconTile, Input, Page, PageHeader, Select, Table, cx, toast, type Hue } from "@/components/shell";
import { Banner, ButtonGroup, EmptyState, SearchBox, useFetch } from "@/components/ml/ui";
import type { DiscoveredModel, ModelKind, ModelRow, Overview, Provider, RegistryProvider } from "../types";
import ProviderForm from "./ProviderForm";
import ProviderPicker from "./ProviderPicker";
import { Card, fmtBytes, gatewayHref } from "./ui";

type Source = "local" | "external";
type Found = { models: DiscoveredModel[]; manual: boolean; note: string | null };
type Choice = { upstream: string; kind: ModelKind; detail: string };

const NAME = /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}$/;
const RESERVED = new Set(["auto", "create", "routing"]);

function RadioCard({ selected, title, description, icon, hue, onClick }: { selected: boolean; title: string; description: string; icon: React.ReactNode; hue: Hue; onClick: () => void }) {
  return (
    <button type="button" role="radio" aria-checked={selected} onClick={onClick}
      className={cx("flex cursor-pointer items-start gap-3 rounded-xl border p-3 text-left transition-[border-color,background-color,box-shadow]",
        selected ? "border-[var(--accent)] bg-[var(--accent-bg)] shadow-[0_0_22px_-10px_var(--accent)]" : "border-[var(--line)] bg-[var(--surface-1)] hover:border-[var(--border)] hover:bg-[var(--surface-2)]")}>
      <IconTile icon={icon} hue={hue} size="md" />
      <span className="min-w-0 flex-1"><span className="block font-semibold">{title}</span><span className="block text-[var(--muted)]">{description}</span></span>
      <span className={cx("mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-full border", selected ? "border-[var(--accent)]" : "border-[var(--control-border)]")}>
        {selected && <span className="size-2 rounded-full bg-[var(--accent)]" />}
      </span>
    </button>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return <div className="grid grid-cols-[160px_1fr] gap-4 border-b border-[var(--divider)] py-6 max-md:grid-cols-1 max-md:gap-2"><div className="pt-1 font-semibold">{label}</div><div className="min-w-0">{children}</div></div>;
}

export default function CreateEndpointPage() {
  const router = useRouter();
  const { data, reload } = useFetch<Overview>("/api/gateway/overview");
  const [name, setName] = useState("");
  const [source, setSource] = useState<Source>("local");
  const [providerId, setProviderId] = useState<string | null>(null);
  const [choice, setChoice] = useState<Choice | null>(null);
  const [q, setQ] = useState("");
  const [typeFilter, setTypeFilter] = useState<"all" | ModelKind>("all");
  const [manual, setManual] = useState("");
  const [manualKind, setManualKind] = useState<ModelKind>("chat");
  const [baseModel, setBaseModel] = useState("");
  const [picking, setPicking] = useState(false);
  const [form, setForm] = useState<RegistryProvider | null>(null);
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);

  // The connection the "Local (Ollama)" choice creates points at the local Ollama URL; the API reports that default as its api_base.
  const external = (data?.providers ?? []).filter((p) => !(p.kind === "ollama" && p.config.api_base === data?.ollama.url));
  const provider: Provider | undefined = external.find((p) => p.id === (providerId ?? external[0]?.id));
  const spec = provider ? data?.registry.find((r) => r.id === provider.kind) : undefined;
  const found = useFetch<Found>(source === "external" && provider ? `/api/gateway/providers/${provider.id}/available-models` : null);

  const served = new Set((data?.models ?? []).map((m) => m.alias));
  const upstreamsHere = new Set((data?.models ?? []).filter((m) => m.provider_id === provider?.id).map((m) => m.upstream));

  const options: Choice[] = useMemo(() => {
    if (!data) return [];
    if (source === "local") return data.ollama.models.map((m) => ({ upstream: m.name, kind: m.embedding_only ? "embedding" : "chat", detail: [m.parameter_size, m.family, fmtBytes(m.size)].filter(Boolean).join(" · ") }));
    return (found.data?.models ?? []).map((m) => ({ upstream: m.id, kind: m.kind, detail: m.source === "curated" ? "Curated list" : "" }));
  }, [data, source, found.data]);
  const taken = (c: Choice) => (source === "local" ? served.has(c.upstream) : upstreamsHere.has(c.upstream));
  const shown = options.filter((o) => (typeFilter === "all" || o.kind === typeFilter) && o.upstream.toLowerCase().includes(q.toLowerCase()));

  const destination: Choice | null = source === "external" && found.data?.manual
    ? (manual.trim() ? { upstream: manual.trim(), kind: manualKind, detail: "" } : null)
    : choice && options.some((o) => o.upstream === choice.upstream) ? choice : null;
  const finalName = (name.trim() || destination?.upstream || "").trim();
  const nameProblem = finalName && (!NAME.test(finalName) || RESERVED.has(finalName)) ? "Use letters, digits and . _ : / -, starting with a letter or digit. The names auto, create and routing are reserved."
    : finalName && served.has(finalName) ? `An endpoint named ${finalName} already exists.` : null;
  const ready = !!destination && !!finalName && !nameProblem && (source === "local" || !!provider) && !busy;

  async function create() {
    if (!destination) return;
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    try {
      let row: ModelRow;
      if (source === "local") {
        const r = await api<{ added: ModelRow[] }>("/api/gateway/models/ollama", { method: "POST", body: JSON.stringify({ names: [destination.upstream] }) });
        row = r.added[0];
        if (finalName !== row.alias) row = await api<ModelRow>(`/api/gateway/models/${row.id}`, { method: "PATCH", body: JSON.stringify({ alias: finalName }) });
      } else {
        row = await api<ModelRow>("/api/gateway/models", { method: "POST", body: JSON.stringify({
          provider_id: provider!.id, upstream: destination.upstream, alias: finalName, kind: destination.kind, base_model: provider!.kind === "azure_openai" ? baseModel.trim() || null : null }) });
      }
      toast.success(`Created endpoint ${row.alias}`);
      router.push(gatewayHref(row.alias));
    } catch (e) { toast.error(e); setBusy(false); inflight.current = false; }
  }

  const providerType = source === "local" ? "Local (Ollama)" : provider ? provider.kind_label : "Not set";
  return (
    <div className="flex min-h-full flex-col">
      <Page className="flex-1 pb-0">
        <PageHeader icon={<Layers />} iconHue="violet" breadcrumb={[{ label: "AI Gateway", href: "/ai-gateway" }, { label: "Models", href: "/ai-gateway" }, { label: "Create" }]} title="Create model endpoint" description="Serve one provider model under a name any OpenAI client can call." className="mb-0 border-b border-[var(--divider)] pb-4" />
        <div className="grid grid-cols-[1fr_300px] max-md:grid-cols-1">
          <div className="min-w-0 py-4 pr-8 max-md:pr-0">
            <Banner>An endpoint serves one provider model under a name any OpenAI client can call. Provider credentials stay on the server.</Banner>
            <Row label="Name">
              <Field hint="Apps send this name as the model. You can rename it later from the endpoint page." error={nameProblem}>
                <Input value={name} onChange={(e) => setName(e.target.value)} placeholder={destination?.upstream ?? "Enter endpoint name"} wrapperClassName="w-full max-w-[520px]" invalid={!!nameProblem} />
              </Field>
            </Row>
            <Row label="Provider">
              <div role="radiogroup" aria-label="Provider" className="grid grid-cols-2 gap-4 max-sm:grid-cols-1">
                <RadioCard selected={source === "local"} icon={<Server />} hue="emerald" title="Local (Ollama)" description="Models running on this machine. No credentials required." onClick={() => { setSource("local"); setChoice(null); }} />
                <RadioCard selected={source === "external"} icon={<Cloud />} hue="blue" title="External provider" description="OpenAI, Anthropic, Azure OpenAI, Bedrock, Vertex AI and any OpenAI-compatible URL." onClick={() => { setSource("external"); setChoice(null); }} />
              </div>
              {source === "external" && (
                <div className="mt-4 flex flex-wrap items-center gap-2">
                  {external.length > 0 && (
                    <Select aria-label="Provider connection" className="w-[320px] max-w-full" value={provider?.id ?? null} onChange={(v) => { setProviderId(v); setChoice(null); }}
                      options={external.map((p) => ({ value: p.id, label: `${p.name} (${p.kind_label})` }))} />
                  )}
                  <Button icon={<Plus />} onClick={() => setPicking(true)}>Add provider</Button>
                  {external.length === 0 && <span className="text-[var(--muted)]">No external provider is set up yet.</span>}
                </div>
              )}
            </Row>
            <Row label="Destination">
              {source === "external" && !provider ? <div className="text-[var(--muted)]">Add a provider to choose its models.</div>
                : source === "external" && found.data?.manual ? (
                  <div className="max-w-[520px] space-y-3">
                    <p className="text-[var(--muted)]">{found.data.note || `${spec?.label ?? "This provider"} names models yourself.`}</p>
                    <Field label={provider?.kind === "azure_openai" ? "Deployment name" : "Model id at the provider"}>
                      <Input value={manual} onChange={(e) => setManual(e.target.value)} placeholder="model id" wrapperClassName="w-full" />
                    </Field>
                    <Field label="Type"><Select className="w-full" value={manualKind} onChange={(v) => setManualKind(v as ModelKind)} aria-label="Type" options={[{ value: "chat", label: "Chat" }, { value: "embedding", label: "Embedding" }]} /></Field>
                    {provider?.kind === "azure_openai" && <Field label="Base model (optional)" hint="The Azure model behind the deployment, for example gpt-4o. Lets spend tracking price it."><Input value={baseModel} onChange={(e) => setBaseModel(e.target.value)} placeholder="gpt-4o" wrapperClassName="w-full" /></Field>}
                  </div>
                ) : (
                  <div>
                    <div className="mb-3 flex flex-wrap items-center gap-2">
                      <SearchBox value={q} onChange={setQ} placeholder="Search by name" className="min-w-[12rem] flex-1" />
                      <ButtonGroup value={typeFilter} onChange={setTypeFilter} options={[{ value: "all", label: "All" }, { value: "chat", label: "Chat" }, { value: "embedding", label: "Embedding" }]} />
                    </div>
                    {source === "local" && data && !data.ollama.running ? (
                      <EmptyState compact title="Ollama is not running" description={<>Install it from ollama.com, run <code className="mono">ollama serve</code>, then pull a model such as <code className="mono">ollama pull qwen2.5:3b</code>. It is detected automatically.</>} />
                    ) : (
                      <div className="max-h-[360px] overflow-auto rounded-lg border border-[var(--line)]">
                        <Table
                          rows={shown} rowKey={(o) => o.upstream} loading={!data || (source === "external" && !found.data && !found.error)} error={source === "external" ? found.error : null}
                          selectedKey={destination?.upstream} onRowClick={(o) => { if (!taken(o)) setChoice(o); }}
                          rowClassName={(o) => (taken(o) ? "opacity-50 cursor-not-allowed" : undefined)}
                          columns={[
                            { key: "sel", header: "", width: "32px", cell: (o) => (destination?.upstream === o.upstream ? <Check size={16} className="text-[var(--accent-text)]" /> : null) },
                            { key: "name", header: "Name", width: "46%", cell: (o) => <span className="mono text-[12px]">{o.upstream}</span> },
                            { key: "kind", header: "Type", width: "16%", cell: (o) => <Badge tone={o.kind === "chat" ? "neutral" : "info"}>{o.kind === "chat" ? "Chat" : "Embedding"}</Badge> },
                            { key: "detail", header: "Details", cell: (o) => (taken(o) ? <span className="text-[var(--muted)]">Already an endpoint</span> : <span className="text-[var(--muted)]">{o.detail}</span>) },
                          ]}
                          empty={source === "local" && (data?.ollama.models.length ?? 0) === 0
                            ? <EmptyState compact title="Ollama has no models" description={<>Pull one, for example <code className="mono">ollama pull qwen2.5:3b</code>.</>} />
                            : <EmptyState compact title="No models match" description="Change the search or the type." />}
                        />
                      </div>
                    )}
                    <div className="mt-2 text-[12px] text-[var(--muted)]">{options.length} model{options.length === 1 ? "" : "s"} available{found.data?.note ? `. ${found.data.note}` : ""}</div>
                  </div>
                )}
            </Row>
          </div>
          <aside className="py-4 pl-6 max-md:pl-0">
            <Card title="Summary" hint="What gets created" className="sticky top-4">
              <dl className="divide-y divide-[var(--divider)]">
                {([["Endpoint name", finalName || "Not set"], ["Provider type", providerType], ["Destination", destination?.upstream ?? "Not set"], ["Type", destination ? (destination.kind === "chat" ? "Chat" : "Embedding") : "Not set"]] as const).map(([k, v]) => (
                  <div key={k} className="flex justify-between gap-4 py-2"><dt className="text-[var(--muted)]">{k}</dt><dd className="min-w-0 truncate text-right" title={v}>{v}</dd></div>
                ))}
              </dl>
            </Card>
          </aside>
        </div>
      </Page>
      <div className="sticky bottom-0 z-[2] flex justify-end gap-2 border-t border-[var(--divider)] bg-[var(--bg)] px-4 py-3">
        <Button href="/ai-gateway">Cancel</Button>
        <Button variant="primary" disabled={!ready} loading={busy} onClick={create}>Create</Button>
      </div>
      {picking && data && <ProviderPicker registry={data.registry} onClose={() => setPicking(false)} onPick={(s) => { setPicking(false); setForm(s); }} />}
      {form && <ProviderForm spec={form} provider={null} onClose={() => setForm(null)} onSaved={(saved) => { setForm(null); setProviderId(saved.id); setChoice(null); reload(); }} />}
    </div>
  );
}
