// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { ArrowDown, ArrowUp, Layers, Plus, RefreshCcw, Route, Trash2, Workflow } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Field, IconButton, Input, Select, toast } from "@/components/shell";
import type { ModelRow, Overview } from "../types";
import { Card, gatewayHref } from "./ui";

/** Where the endpoint sends its calls, plus the retries, timeout and fallback chain the gateway applies to it. */
export default function RoutingTab({ data, model, onChanged }: { data: Overview; model: ModelRow; onChanged: (m: ModelRow) => void }) {
  const [fallbacks, setFallbacks] = useState(model.fallbacks);
  const [retries, setRetries] = useState(String(model.num_retries));
  const [timeout, setTimeoutS] = useState(model.timeout_s ? String(model.timeout_s) : "");
  const [busy, setBusy] = useState(false);

  const candidates = data.models.filter((m) => m.kind === model.kind && m.alias !== model.alias && !fallbacks.includes(m.alias));
  const dirty = JSON.stringify(fallbacks) !== JSON.stringify(model.fallbacks) || Number(retries) !== model.num_retries || (timeout ? Number(timeout) : null) !== model.timeout_s;
  const move = (i: number, d: number) => setFallbacks((f) => { const n = [...f]; [n[i], n[i + d]] = [n[i + d], n[i]]; return n; });

  async function save() {
    setBusy(true);
    try {
      onChanged(await api<ModelRow>(`/api/gateway/models/${model.id}/route-config`, { method: "PUT", body: JSON.stringify({ fallbacks, num_retries: Number(retries), timeout_s: timeout ? Number(timeout) : null }) }));
      toast.success(data.gateway.state === "running" || data.gateway.state === "starting" ? "Routing saved. The gateway restarted to apply it." : "Routing saved. It applies when the gateway starts.");
    } catch (e) { toast.error(e); } finally { setBusy(false); }
  }

  return (
    <div className="space-y-4">
      <Card title="Model" icon={<Layers />} hue="violet">
        <div className="font-semibold text-[var(--link)]">{model.alias}</div>
        <div className="mt-1 text-[var(--muted)]">Served by <b className="font-semibold text-[var(--text)]">{model.provider_name}</b> ({model.provider_kind}) as <span className="mono text-[12px] text-[var(--text)]">{model.upstream}</span>. Create another endpoint to serve a different model.</div>
      </Card>

      <Card title="Retries, timeout and fallbacks" icon={<RefreshCcw />} hue="amber" hint="Applied by the gateway to every call for this endpoint."
        actions={<Button variant="primary" size="sm" loading={busy} disabled={!dirty} onClick={save}>Save</Button>}>
        <div className="space-y-4">
          <div className="grid max-w-[520px] grid-cols-2 gap-4">
            <Field label="Retries" hint="Extra attempts on this model before it counts as failed.">
              <Select aria-label="Retries" className="w-full" value={retries} onChange={setRetries} options={[0, 1, 2, 3, 4, 5].map((n) => ({ value: String(n), label: n === 0 ? "None" : String(n) }))} />
            </Field>
            <Field label="Timeout (seconds)" hint="Blank uses the provider default.">
              <Input type="number" min={1} max={600} value={timeout} onChange={(e) => setTimeoutS(e.target.value)} placeholder="Default" wrapperClassName="w-full" />
            </Field>
          </div>
          <div>
            <div className="mb-1 font-semibold">Fallbacks</div>
            <p className="mb-2 text-[var(--muted)]">When this endpoint fails, the gateway tries these in order, for every caller. Only {model.kind} endpoints can be used.</p>
            {fallbacks.length === 0 && <div className="mb-2 rounded-lg border border-dashed border-[var(--control-border)] px-3 py-3 text-[var(--muted)]">No fallbacks. A failure is returned to the caller.</div>}
            <ol className="mb-2 space-y-2">
              {fallbacks.map((a, i) => (
                <li key={a} className="flex items-center gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] px-3 py-1.5">
                  <span className="flex size-5 shrink-0 items-center justify-center rounded-full bg-[var(--accent-bg)] text-[12px] font-semibold text-[var(--accent-text)]">{i + 1}</span>
                  <Link href={gatewayHref(a)} className="min-w-0 flex-1 truncate text-[var(--link)] hover:underline">{a}</Link>
                  <IconButton label="Move up" size="sm" icon={<ArrowUp />} disabled={i === 0} onClick={() => move(i, -1)} />
                  <IconButton label="Move down" size="sm" icon={<ArrowDown />} disabled={i === fallbacks.length - 1} onClick={() => move(i, 1)} />
                  <IconButton label={`Remove ${a}`} size="sm" icon={<Trash2 />} onClick={() => setFallbacks(fallbacks.filter((x) => x !== a))} />
                </li>
              ))}
            </ol>
            {fallbacks.length < 5 && (
              <Select aria-label="Add fallback" value={null} placeholder="Add fallback" prefix={<Plus size={16} />} className="w-[280px]" onChange={(a) => setFallbacks([...fallbacks, a])}
                options={candidates.map((m) => ({ value: m.alias, label: m.alias, description: m.provider_name }))} />
            )}
          </div>
        </div>
      </Card>

      <Card title="Workspace routes" icon={<Workflow />} hue="cyan">
        {model.routes.length === 0 ? (
          <div className="text-[var(--muted)]">No workspace route uses this endpoint. Routes choose the models Vyx, the Playground and other features use; set them in <Link href="/ai-gateway/routing" className="text-[var(--link)] hover:underline">Model routing</Link>.</div>
        ) : (
          <ul className="space-y-1">
            {model.routes.map((r) => <li key={r.id}><b className="font-semibold">{r.label}</b> uses it {r.step === 0 ? "as the primary model" : `as fallback ${r.step}`}.</li>)}
            <li className="pt-1"><Link href="/ai-gateway/routing" className="inline-flex items-center gap-1 text-[var(--link)] hover:underline"><Route size={14} />Edit model routing</Link></li>
          </ul>
        )}
      </Card>
    </div>
  );
}
