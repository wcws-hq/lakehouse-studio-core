// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, Field, Input, Select, Spinner, cx, toast } from "@/components/shell";
import { ErrorBox, useFetch } from "@/components/ml/ui";
import type { DiscoveredModel, ModelKind, ModelRow, Provider, RegistryProvider } from "../types";
import { Check } from "./ui";

type Found = { models: DiscoveredModel[]; manual: boolean; note: string | null };

/** Pick which models of a connection the gateway serves: discovered from the provider, or typed in (Azure deployments, custom ids). */
export default function ConnectionModels({ providers, registry, models, initialId, onClose, onChanged }: {
  providers: Provider[]; registry: RegistryProvider[]; models: ModelRow[]; initialId: string; onClose: () => void; onChanged: () => void;
}) {
  const [providerId, setProviderId] = useState(initialId);
  const provider = providers.find((p) => p.id === providerId)!;
  const spec = registry.find((r) => r.id === provider.kind)!;
  const [upstream, setUpstream] = useState("");
  const [alias, setAlias] = useState("");
  const [kind, setKind] = useState<ModelKind>("chat");
  const [baseModel, setBaseModel] = useState("");
  const [busy, setBusy] = useState(false);

  const mine = models.filter((m) => m.provider_id === providerId);

  async function addTyped() {
    setBusy(true);
    try {
      await api("/api/gateway/models", {
        method: "POST",
        body: JSON.stringify({ provider_id: providerId, upstream: upstream.trim(), alias: alias.trim() || null, kind, base_model: baseModel.trim() || null }),
      });
      toast.success(`Added ${alias.trim() || upstream.trim()}`);
      setUpstream("");
      setAlias("");
      setBaseModel("");
      onChanged();
    } catch (e) { toast.error(e); } finally { setBusy(false); }
  }

  const azure = provider.kind === "azure_openai";
  return (
    <Dialog title="Models of a connection" onClose={onClose} width={680} footer={<Button onClick={onClose}>Done</Button>}>
      <div className="space-y-4">
        <Field label="Connection">
          <Select aria-label="Connection" className="w-full" value={providerId} onChange={setProviderId} options={providers.map((p) => ({ value: p.id, label: `${p.name} (${p.kind_label})` }))} />
        </Field>

        <DiscoverList key={providerId} provider={provider} spec={spec} models={models} onChanged={onChanged} />

        <div className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-3">
          <div className="mb-2 font-semibold">{azure ? "Add a deployment" : "Add a model by id"}</div>
          <div className="grid grid-cols-2 gap-3">
            <Field label={azure ? "Deployment name" : "Model id at the provider"}>
              <Input value={upstream} onChange={(e) => setUpstream(e.target.value)} placeholder={azure ? "gpt-4o-prod" : "model id"} wrapperClassName="w-full" />
            </Field>
            <Field label="Name in the gateway" hint="What apps send as the model. Defaults to the id.">
              <Input value={alias} onChange={(e) => setAlias(e.target.value)} placeholder={upstream || "same as id"} wrapperClassName="w-full" />
            </Field>
            <Field label="Type">
              <Select aria-label="Type" className="w-full" value={kind} onChange={(v) => setKind(v as ModelKind)} options={[{ value: "chat", label: "Chat" }, { value: "embedding", label: "Embedding" }]} />
            </Field>
            {azure && (
              <Field label="Base model (optional)" hint="Azure model behind the deployment, for example gpt-4o. Lets spend tracking price it.">
                <Input value={baseModel} onChange={(e) => setBaseModel(e.target.value)} placeholder="gpt-4o" wrapperClassName="w-full" />
              </Field>
            )}
          </div>
          <Button className="mt-3" variant="primary" disabled={!upstream.trim()} loading={busy} onClick={addTyped}>Add model</Button>
        </div>

        {mine.length > 0 && (
          <div>
            <div className="mb-1 font-medium">Already in the gateway ({mine.length})</div>
            <div className="flex flex-wrap gap-1.5">
              {mine.map((m) => (
                <span key={m.id} className={cx("rounded-md border border-[var(--line)] bg-[var(--tag-bg)] px-2 py-0.5 text-[13px]", !m.enabled && "text-[var(--muted)] line-through")}>
                  {m.alias}{m.kind === "embedding" ? " (embedding)" : ""}
                </span>
              ))}
            </div>
          </div>
        )}
      </div>
    </Dialog>
  );
}

function DiscoverList({ provider, spec, models, onChanged }: {
  provider: Provider; spec: RegistryProvider; models: ModelRow[]; onChanged: () => void;
}) {
  const { data: found, error: listError } = useFetch<Found>(`/api/gateway/providers/${provider.id}/available-models`);
  const [picked, setPicked] = useState<Record<string, boolean>>({});
  const [busy, setBusy] = useState(false);
  const have = new Set(models.map((m) => m.alias));
  const added = new Set(models.filter((m) => m.provider_id === provider.id).map((m) => m.upstream));
  const choices = (found?.models ?? []).filter((m) => !added.has(m.id));
  const selected = choices.filter((m) => picked[m.id]);

  async function addSelected() {
    setBusy(true);
    try {
      const r = await api<{ added: ModelRow[]; skipped: string[] }>("/api/gateway/models/bulk", {
        method: "POST",
        body: JSON.stringify({ models: selected.map((m) => ({ provider_id: provider.id, upstream: m.id, kind: m.kind, alias: have.has(m.id) ? `${provider.name.toLowerCase().replace(/[^a-z0-9]+/g, "-")}/${m.id}` : null })) }),
      });
      toast.success(`Added ${r.added.length} model${r.added.length === 1 ? "" : "s"}.${r.skipped.length ? ` Skipped ${r.skipped.length} whose name is taken.` : ""}`);
      setPicked({});
      onChanged();
    } catch (e) { toast.error(e); } finally { setBusy(false); }
  }

  return (
    <div>
      <div className="mb-1 flex items-center">
        <span className="font-medium">{spec.manual_models ? "Deployments" : "Available at the provider"}</span>
        {found && !spec.manual_models && <span className="ml-2 text-[12px] text-[var(--muted)]">{choices.length} not added yet</span>}
      </div>
      {!found && !listError && <div className="flex items-center gap-2 py-3 text-[var(--muted)]"><Spinner size={14} />Asking {spec.label} for its models...</div>}
      {listError && <ErrorBox>{listError}</ErrorBox>}
      {found?.manual && <p className="text-[var(--muted)]">{found.note || "This provider names models yourself. Add them below."}</p>}
      {found?.note && !found.manual && <p className="mb-2 text-[12px] text-[var(--muted)]">{found.note}</p>}
      {found && !found.manual && choices.length === 0 && <p className="text-[var(--muted)]">Everything the provider lists is already added. You can still add an id by hand below.</p>}
      {choices.length > 0 && (
        <>
          <div className="max-h-64 overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
            {choices.map((m) => (
              <div key={m.id} className="flex items-center gap-2 border-b border-[var(--divider)] px-3 py-1.5 last:border-b-0 hover:bg-[var(--hover)]">
                <Check checked={!!picked[m.id]} onChange={(v) => setPicked((s) => ({ ...s, [m.id]: v }))}><span className="mono text-[13px]">{m.id}</span></Check>
                <span className="ml-auto flex gap-1">
                  {m.kind === "embedding" && <Badge tone="cyan">Embedding</Badge>}
                  {m.source === "curated" && <Badge>Curated list</Badge>}
                </span>
              </div>
            ))}
          </div>
          <div className="mt-2 flex items-center gap-2">
            <Button variant="primary" disabled={selected.length === 0} loading={busy} onClick={addSelected}>{`Add ${selected.length || ""} selected`}</Button>
            <Button variant="ghost" onClick={() => setPicked(Object.fromEntries(choices.filter((m) => m.kind === "chat").map((m) => [m.id, true])))}>Select all chat models</Button>
          </div>
        </>
      )}
    </div>
  );
}
