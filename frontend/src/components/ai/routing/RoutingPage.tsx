// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { ArrowDown, ArrowUp, Binary, Bot, Code, MessagesSquare, Plus, Route, ScrollText, Sparkles, Trash2, X, CircleAlert, CircleCheck, Play, Save, Zap } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, IconButton, IconTile, Input, Page, PageHeader, Select, Skeleton, cx, toast, type Hue } from "@/components/shell";
import { ErrorBox, useFetch } from "@/components/ml/ui";
import { fmtMs } from "../gateway/ui";
import type { FailedAttempt, ModelRow, Overview, Purpose, RouteMember } from "../types";

type RouteTest = { ok: boolean; model?: string; via?: string; reply?: string; error?: string; failed: FailedAttempt[]; latency_ms: number };

const VIA: Record<string, string> = { route: "the configured route", default: "the workspace default", explicit: "a pinned model" };
/** How each part of the workspace looks on its card. Unknown purposes fall back to the generic route icon. */
const PURPOSE_STYLE: Record<string, { icon: ReactNode; hue: Hue }> = {
  vyx: { icon: <Sparkles />, hue: "violet" },
  vyx_fast: { icon: <Zap />, hue: "amber" },
  playground: { icon: <MessagesSquare />, hue: "blue" },
  sql_assistant: { icon: <Code />, hue: "cyan" },
  summarization: { icon: <ScrollText />, hue: "emerald" },
  agents: { icon: <Bot />, hue: "amber" },
  embeddings: { icon: <Binary />, hue: "rose" },
};

function PurposeCard({ purpose, models, defaultModel, onSaved }: { purpose: Purpose; models: ModelRow[]; defaultModel: string | null; onSaved: () => void }) {
  const [steps, setSteps] = useState<RouteMember[][]>(purpose.steps);
  const [saved, setSaved] = useState(JSON.stringify(purpose.steps));
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const [test, setTest] = useState<RouteTest | null>(null);

  const usable = models.filter((m) => m.kind === purpose.kind && m.enabled && m.provider_enabled);
  const used = new Set(steps.flat().map((m) => m.model));
  const free = usable.filter((m) => !used.has(m.alias));
  const dirty = JSON.stringify(steps) !== saved;
  const style = PURPOSE_STYLE[purpose.id] ?? { icon: <Route />, hue: "blue" as Hue };

  const patch = (next: RouteMember[][]) => { setSteps(next); setTest(null); };

  async function save() {
    setBusy(true);
    try {
      await api(`/api/gateway/routing/${purpose.id}`, { method: "PUT", body: JSON.stringify({ steps }) });
      setSaved(JSON.stringify(steps));
      toast.success(`${purpose.label} route saved`);
      onSaved();
    } catch (e) { toast.error(e); } finally { setBusy(false); }
  }

  async function runTest() {
    setTesting(true);
    setTest(null);
    try { setTest(await api<RouteTest>(`/api/gateway/routing/${purpose.id}/test`, { method: "POST" })); } catch (e) { toast.error(e); } finally { setTesting(false); }
  }

  return (
    <section className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 shadow-[var(--shadow-card)]" aria-label={`${purpose.label} route`}>
      <div className="flex items-start gap-3">
        <IconTile icon={style.icon} hue={style.hue} size="md" />
        <div className="min-w-0 flex-1">
          <h2 className="flex items-center gap-2 text-[15px] font-semibold leading-6">{purpose.label}{dirty && <Badge tone="warn">Unsaved changes</Badge>}</h2>
          <p className="text-[var(--muted)]">{purpose.help}</p>
        </div>
        <div className="flex shrink-0 gap-2">
          <Button icon={<Play />} loading={testing} disabled={dirty} title={dirty ? "Save the route first, the test runs the saved route" : "Send one real request through this route"} onClick={runTest}>Test route</Button>
          <Button variant="primary" icon={<Save />} loading={busy} disabled={!dirty} onClick={save}>Save</Button>
        </div>
      </div>

      {steps.length === 0 ? (
        <p className="mt-3 rounded-lg border border-dashed border-[var(--control-border)] px-3 py-3 text-[var(--muted)]">
          {purpose.kind === "chat"
            ? `No route set. ${purpose.label} uses the workspace default${defaultModel ? ` (${defaultModel})` : ""}, or the first enabled chat model, with no fallback.`
            : `No route set. ${purpose.label} uses the first enabled embedding model, with no fallback.`}
        </p>
      ) : (
        <ol className="mt-3 space-y-2">
          {steps.map((step, si) => (
            <li key={si} className="rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-3">
              <div className="mb-2 flex items-center gap-2 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">
                <span className={cx("flex size-5 items-center justify-center rounded-full text-[11px]", si === 0 ? "bg-[image:var(--grad-primary)] text-[var(--on-grad)]" : "bg-[var(--tag-bg)] text-[var(--text)]")}>{si + 1}</span>
                <span>{si === 0 ? "Primary" : `Fallback ${si}`}</span>
                {step.length > 1 && <Badge tone="violet">Load balanced</Badge>}
                <span className="ml-auto flex gap-1">
                  <IconButton label="Move step up" size="sm" icon={<ArrowUp />} disabled={si === 0} onClick={() => patch(steps.map((_, i) => steps[i === si ? si - 1 : i === si - 1 ? si : i]))} />
                  <IconButton label="Move step down" size="sm" icon={<ArrowDown />} disabled={si === steps.length - 1} onClick={() => patch(steps.map((_, i) => steps[i === si ? si + 1 : i === si + 1 ? si : i]))} />
                  <IconButton label="Remove step" size="sm" icon={<Trash2 />} className="hover:text-[var(--err)]" onClick={() => patch(steps.filter((_, i) => i !== si))} />
                </span>
              </div>
              <div className="space-y-2">
                {step.map((m, mi) => (
                  <div key={m.model} className="flex items-center gap-2">
                    <Select aria-label="Model" className="min-w-[280px]" value={m.model} onChange={(v) => patch(steps.map((s, i) => (i === si ? s.map((x, j) => (j === mi ? { ...x, model: v } : x)) : s)))} options={usable.filter((u) => u.alias === m.model || !used.has(u.alias)).map((u) => ({ value: u.alias, label: `${u.alias} (${u.provider_name})` }))} />
                    {step.length > 1 && (
                      <label className="flex items-center gap-2 text-[var(--muted)]">
                        Weight
                        <Input type="number" min={1} max={100} aria-label="Weight" wrapperClassName="w-20" value={String(m.weight)}
                          onChange={(e) => patch(steps.map((s, i) => (i === si ? s.map((x, j) => (j === mi ? { ...x, weight: Math.max(1, Math.min(100, Math.round(Number(e.target.value)) || 1)) } : x)) : s)))} />
                      </label>
                    )}
                    <IconButton label={`Remove ${m.model}`} size="sm" icon={<X />} className="hover:text-[var(--err)]"
                      onClick={() => patch(steps.map((s, i) => (i === si ? s.filter((_, j) => j !== mi) : s)).filter((s) => s.length > 0))} />
                  </div>
                ))}
              </div>
              {free.length > 0 && step.length < 8 && (
                <Button variant="ghost" size="sm" className="mt-2" icon={<Plus />} onClick={() => patch(steps.map((s, i) => (i === si ? [...s, { model: free[0].alias, weight: 1 }] : s)))}>
                  Load balance with another model
                </Button>
              )}
            </li>
          ))}
        </ol>
      )}

      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button icon={<Plus />} disabled={free.length === 0 || steps.length >= 8} onClick={() => patch([...steps, [{ model: free[0].alias, weight: 1 }]])}>
          {steps.length === 0 ? "Set primary model" : "Add fallback"}
        </Button>
        {usable.length === 0 && <span className="text-[var(--muted)]">No enabled {purpose.kind} models yet. <Link href="/ai-gateway/create" className="text-[var(--link)] hover:underline">Add a model</Link>.</span>}
        {steps.length > 0 && <Button variant="ghost" onClick={() => patch([])}>Clear route</Button>}
      </div>

      {test && (
        <div role="status" className={cx("mt-3 flex items-start gap-2 rounded-lg border px-3 py-2", test.ok ? "border-[var(--accent-4-line)] bg-[var(--ok-bg)]" : "border-[var(--accent-6-line)] bg-[var(--err-bg)]")}>
          <span className={cx("mt-0.5 shrink-0", test.ok ? "text-[var(--ok)]" : "text-[var(--err)]")}>{test.ok ? <CircleCheck size={16} /> : <CircleAlert size={16} />}</span>
          <div className="min-w-0">
            {test.ok ? (
              <>
                <div className="font-medium text-[var(--ok)]">Answered by {test.model} in {fmtMs(test.latency_ms)} using {VIA[test.via ?? "route"]}</div>
                <div className="break-words text-[var(--muted)]">Reply: {test.reply}</div>
              </>
            ) : (
              <div className="break-words font-medium text-[var(--err)]">Every model in the route failed. {test.error}</div>
            )}
            {test.failed.map((f) => (
              <div key={f.model} className="mt-1 break-words text-[var(--err)]">Failed first: <strong>{f.model}</strong>{f.latency_ms != null ? ` after ${fmtMs(f.latency_ms)}` : ""}. {f.error.slice(0, 240)}</div>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}

export default function RoutingPage() {
  const { data, error, reload } = useFetch<Overview>("/api/gateway/overview");
  return (
    <Page>
      <PageHeader
        icon={<Route />} iconHue="violet"
        breadcrumb={[{ label: "AI Gateway", href: "/ai-gateway" }, { label: "Model routing" }]}
        title="Model routing"
        description="Choose which model each part of the workspace uses. A route is a list of steps tried in order: if every model in a step fails, the next step answers. Put several models in one step to share the load by weight."
      />
      {error && <ErrorBox>{error}</ErrorBox>}
      {!data && !error && (
        <div className="max-w-[980px] space-y-4" aria-busy>
          {Array.from({ length: 3 }, (_, i) => <Skeleton key={i} className="h-[132px] rounded-xl" />)}
        </div>
      )}
      {data && (
        <div className="max-w-[980px] space-y-4">
          {data.routing.purposes.map((p) => (
            <PurposeCard key={`${p.id}:${JSON.stringify(p.steps)}`} purpose={p} models={data.models} defaultModel={data.default_model} onSaved={reload} />
          ))}
        </div>
      )}
    </Page>
  );
}
