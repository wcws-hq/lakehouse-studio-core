// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { DirectoryPicker } from "@/components/directory/DirectoryPicker";
import { Button, Dialog, Field, IconButton, Input, Spinner, TextArea, toast } from "@/components/shell";
import { ErrorBox, useFetch } from "@/components/ml/ui";
import type { Limit, ModelRow, RateLimitState } from "../types";
import { CodeSnippet, fmtMs } from "./ui";

type Usage = { prompt_tokens?: number; completion_tokens?: number; total_tokens?: number };
type QueryResult = { kind: "chat"; content: string; latency_ms: number; usage: Usage } | { kind: "embedding"; dimensions: number; preview: number[]; latency_ms: number; usage: Usage };

/** Send one real request through the gateway and show the answer. */
export function QueryDialog({ model, onClose }: { model: ModelRow; onClose: () => void }) {
  const embedding = model.kind === "embedding";
  const [text, setText] = useState(embedding ? "Lakehouse Studio serves every model through one endpoint." : "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<QueryResult | null>(null);

  async function send() {
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      setResult(await api<QueryResult>(`/api/gateway/models/${model.id}/query`, {
        method: "POST", quiet: true, body: JSON.stringify(embedding ? { input: text } : { messages: [{ role: "user", content: text }] }) }));
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }

  return (
    <Dialog title={`Query ${model.alias}`} width={640} onClose={onClose} description="Sends one request through the gateway, the same path your apps use."
      footer={<><Button onClick={onClose}>Close</Button><Button variant="primary" loading={busy} disabled={!text.trim()} onClick={send}>Send</Button></>}>
      <div className="space-y-3">
        <Field label={embedding ? "Text to embed" : "Message"}>
          <TextArea autoFocus rows={4} value={text} onChange={(e) => setText(e.target.value)} placeholder={embedding ? "" : "Ask something"}
            onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && text.trim() && !busy) send(); }} />
        </Field>
        {error && <ErrorBox>{error}</ErrorBox>}
        {result && (
          <div className="space-y-2">
            {result.kind === "chat"
              ? <div className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3">{result.content || "(empty reply)"}</div>
              : <CodeSnippet label="Copy preview" what="Preview" text={`${result.dimensions} dimensions\n[${result.preview.map((v) => v.toFixed(5)).join(", ")}, ...]`} />}
            <div className="text-[12px] text-[var(--muted)]">{fmtMs(result.latency_ms)}{result.usage.total_tokens ? ` · ${result.usage.prompt_tokens ?? 0} tokens in, ${result.usage.completion_tokens ?? 0} out` : ""}</div>
          </div>
        )}
      </div>
    </Dialog>
  );
}

/** The existing connectivity check: one tiny real call, reported with its latency. */
export function TestDialog({ model, onClose }: { model: ModelRow; onClose: () => void }) {
  const [r, setR] = useState<{ ok: boolean; reply?: string; error?: string; latency_ms: number } | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api<{ ok: boolean; reply?: string; error?: string; latency_ms: number }>(`/api/gateway/models/${model.id}/test`, { method: "POST", quiet: true }).then(setR).catch((e: Error) => setError(e.message));
  }, [model.id]);
  return (
    <Dialog title={`Test ${model.alias}`} onClose={onClose} footer={<Button onClick={onClose}>Close</Button>}>
      {error ? <ErrorBox>{error}</ErrorBox> : !r ? <div className="flex items-center gap-2 text-[var(--muted)]"><Spinner size={16} />Sending a test request...</div>
        : r.ok ? <div className="rounded-lg border border-[var(--accent-4-line)] bg-[var(--ok-bg)] px-3 py-2"><div className="font-semibold text-[var(--ok)]">The endpoint answered in {fmtMs(r.latency_ms)}</div><div className="mt-1 break-words text-[var(--muted)]">Reply: {(r.reply ?? "").slice(0, 120)}</div></div>
        : <ErrorBox>{`Failed after ${fmtMs(r.latency_ms)}: ${r.error ?? "unknown error"}`}</ErrorBox>}
    </Dialog>
  );
}

export function EditEndpointDialog({ model, onClose, onSaved }: { model: ModelRow; onClose: () => void; onSaved: (m: ModelRow) => void }) {
  const [alias, setAlias] = useState(model.alias);
  const [baseModel, setBaseModel] = useState(model.base_model ?? "");
  const [inCost, setInCost] = useState(model.input_cost_per_million == null ? "" : String(model.input_cost_per_million));
  const [outCost, setOutCost] = useState(model.output_cost_per_million == null ? "" : String(model.output_cost_per_million));
  const [busy, setBusy] = useState(false);

  async function save() {
    setBusy(true);
    try {
      const m = await api<ModelRow>(`/api/gateway/models/${model.id}`, {
        method: "PATCH",
        body: JSON.stringify({ alias: alias.trim(), base_model: baseModel.trim() || null, input_cost_per_million: inCost.trim() === "" ? null : Number(inCost), output_cost_per_million: outCost.trim() === "" ? null : Number(outCost) }),
      });
      toast.success(`Saved ${m.alias}`);
      onSaved(m);
    } catch (e) { toast.error(e); setBusy(false); }
  }

  return (
    <Dialog title={`Edit ${model.alias}`} onClose={onClose} width={560}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!alias.trim()} onClick={save}>Save</Button></>}>
      <div className="space-y-4">
        <Field label="Endpoint name" hint="Renaming updates routes, the default, virtual keys, permissions and pinned Vyx spaces. Apps that call the old name will break.">
          <Input value={alias} onChange={(e) => setAlias(e.target.value)} wrapperClassName="w-full" />
        </Field>
        {model.provider_kind === "azure_openai" && (
          <Field label="Base model" hint="The Azure model behind this deployment, for example gpt-4o. Lets spend tracking find a price.">
            <Input value={baseModel} onChange={(e) => setBaseModel(e.target.value)} placeholder="gpt-4o" wrapperClassName="w-full" />
          </Field>
        )}
        <div className="grid grid-cols-2 gap-4">
          <Field label="Input cost per 1M tokens (USD)" hint="Blank uses the built-in price list."><Input type="number" min={0} step="any" value={inCost} onChange={(e) => setInCost(e.target.value)} placeholder="Built-in" wrapperClassName="w-full" /></Field>
          <Field label="Output cost per 1M tokens (USD)"><Input type="number" min={0} step="any" value={outCost} onChange={(e) => setOutCost(e.target.value)} placeholder="Built-in" wrapperClassName="w-full" /></Field>
        </div>
      </div>
    </Dialog>
  );
}

/** Description or tags: both are free metadata on the endpoint. */
export function MetaDialog({ model, what, onClose, onSaved }: { model: ModelRow; what: "description" | "tags"; onClose: () => void; onSaved: (m: ModelRow) => void }) {
  const [description, setDescription] = useState(model.description ?? "");
  const [tags, setTags] = useState<[string, string][]>(Object.entries(model.tags).length ? Object.entries(model.tags) : [["", ""]]);
  const [busy, setBusy] = useState(false);

  async function save() {
    setBusy(true);
    const body = what === "description" ? { description } : { tags: Object.fromEntries(tags.filter(([k]) => k.trim()).map(([k, v]) => [k.trim(), v.trim()])) };
    try {
      const m = await api<ModelRow>(`/api/gateway/models/${model.id}`, { method: "PATCH", body: JSON.stringify(body) });
      toast.success(what === "description" ? "Description saved" : "Tags saved");
      onSaved(m);
    } catch (e) { toast.error(e); setBusy(false); }
  }

  return (
    <Dialog title={what === "description" ? "Edit description" : "Edit tags"} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} onClick={save}>Save</Button></>}>
      <div className="space-y-3">
        {what === "description" ? (
          <TextArea autoFocus rows={4} maxLength={500} value={description} onChange={(e) => setDescription(e.target.value)} placeholder="What this endpoint is for" />
        ) : (
          <>
            {tags.map(([k, v], i) => (
              <div key={i} className="flex items-center gap-2">
                <Input aria-label="Tag key" value={k} onChange={(e) => setTags(tags.map((t, j) => (j === i ? [e.target.value, t[1]] : t)))} placeholder="Key" wrapperClassName="flex-1" />
                <Input aria-label="Tag value" value={v} onChange={(e) => setTags(tags.map((t, j) => (j === i ? [t[0], e.target.value] : t)))} placeholder="Value" wrapperClassName="flex-1" />
                <IconButton label="Remove tag" icon={<Trash2 />} onClick={() => setTags(tags.filter((_, j) => j !== i))} />
              </div>
            ))}
            <Button icon={<Plus />} onClick={() => setTags([...tags, ["", ""]])}>Add tag</Button>
          </>
        )}
      </div>
    </Dialog>
  );
}

type Pair = { rpm: string; tpm: string };
const toPair = (l?: Limit): Pair => ({ rpm: l?.rpm ? String(l.rpm) : "", tpm: l?.tpm ? String(l.tpm) : "" });
const fromPair = (p: Pair) => ({ rpm: p.rpm ? Number(p.rpm) : null, tpm: p.tpm ? Number(p.tpm) : null });

function LimitInputs({ value, onChange, label }: { value: Pair; onChange: (p: Pair) => void; label: string }) {
  return (
    <>
      <Input type="number" min={1} aria-label={`${label} requests per minute`} placeholder="No limit" value={value.rpm} onChange={(e) => onChange({ ...value, rpm: e.target.value })} wrapperClassName="w-[130px]" />
      <Input type="number" min={1} aria-label={`${label} tokens per minute`} placeholder="No limit" value={value.tpm} onChange={(e) => onChange({ ...value, tpm: e.target.value })} wrapperClassName="w-[130px]" />
      <span className="text-[var(--muted)]">per minute</span>
    </>
  );
}

/** Loads the current limits, then opens the editor. Mount it only while it is open so it always shows fresh values. */
export function RateLimitsEditor({ model, onClose, onSaved }: { model: ModelRow; onClose: () => void; onSaved: () => void }) {
  const { data, error } = useFetch<RateLimitState>(`/api/gateway/models/${model.id}/rate-limits`);
  if (data) return <RateLimitsDialog model={model} state={data} onClose={onClose} onSaved={onSaved} />;
  return (
    <Dialog title="Set up rate limits" onClose={onClose}>
      {error ? <ErrorBox>{error}</ErrorBox> : <div className="flex items-center gap-2 text-[var(--muted)]"><Spinner size={16} />Loading...</div>}
    </Dialog>
  );
}

/** Endpoint-wide and per-user request and token limits, enforced by the gateway on every call. */
function RateLimitsDialog({ model, state, onClose, onSaved }: { model: ModelRow; state: RateLimitState; onClose: () => void; onSaved: () => void }) {
  const [endpoint, setEndpoint] = useState(toPair(state.limits.endpoint));
  const [dflt, setDflt] = useState(toPair(state.limits.default_user));
  const [users, setUsers] = useState<[string, Pair][]>(Object.entries(state.limits.users).map(([u, l]) => [u, toPair(l)]));
  const [busy, setBusy] = useState(false);

  async function save() {
    setBusy(true);
    try {
      await api(`/api/gateway/models/${model.id}/rate-limits`, { method: "PUT", body: JSON.stringify({
        endpoint: fromPair(endpoint), default_user: fromPair(dflt), users: Object.fromEntries(users.map(([u, p]) => [u, fromPair(p)])) }) });
      toast.success("Rate limits saved");
      onSaved();
    } catch (e) { toast.error(e); setBusy(false); }
  }

  return (
    <Dialog title="Set up rate limits" width={760} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} onClick={save}>Save</Button></>}>
      <div className="space-y-4">
        <div className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)]">
          <div className="flex justify-end gap-2 px-4 pt-3 text-[var(--muted)]"><span className="w-[130px]">Requests</span><span className="w-[130px]">Tokens</span><span className="w-[66px]" /></div>
          <div className="grid grid-cols-[1fr_auto] items-center gap-4 border-b border-[var(--divider)] px-4 pb-4 pt-1">
            <div><div className="font-semibold">Endpoint</div><div className="text-[var(--muted)]">All requests to {model.alias}</div></div>
            <div className="flex items-center gap-2"><LimitInputs label="Endpoint" value={endpoint} onChange={setEndpoint} /></div>
          </div>
          <div className="p-4">
            <div className="mb-3 font-semibold">Per user</div>
            <div className="grid grid-cols-[1fr_auto] items-center gap-4">
              <div><div>Default</div><div className="text-[12px] text-[var(--muted)]">Applies to every user with a virtual key unless overridden</div></div>
              <div className="flex items-center gap-2"><LimitInputs label="Default user" value={dflt} onChange={setDflt} /></div>
              {users.map(([u, p], i) => (
                <div key={u} className="contents">
                  <div className="flex items-center gap-1 truncate">{u}</div>
                  <div className="flex items-center gap-2">
                    <LimitInputs label={u} value={p} onChange={(np) => setUsers(users.map((x, j) => (j === i ? [u, np] : x)))} />
                    <IconButton label={`Remove ${u}`} icon={<Trash2 />} onClick={() => setUsers(users.filter((_, j) => j !== i))} />
                  </div>
                </div>
              ))}
            </div>
            <div className="mt-3">
              <div className="w-[260px]">
                <DirectoryPicker kinds={["user"]} label="Add user" placeholder="Add a user: type to find a person"
                  onPick={(e) => { if (e.username && !users.some(([u]) => u === e.username)) setUsers([...users, [e.username, { rpm: "", tpm: "" }]]); }} />
              </div>
            </div>
          </div>
        </div>
        <p className="text-[12px] text-[var(--muted)]">
          Limits apply to every call through the gateway. Requests are counted in a sliding minute. Tokens are summed over the last minute, so a call is turned away once the minute&apos;s tokens have reached the limit. Per-user limits apply to calls made with that user&apos;s virtual keys. The daily token and spend quotas in Settings, Quotas apply to those calls too.
        </p>
      </div>
    </Dialog>
  );
}
