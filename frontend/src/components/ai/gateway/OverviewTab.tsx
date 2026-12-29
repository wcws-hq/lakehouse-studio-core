// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { useHasPermission } from "@/components/auth/session";
import { Activity, Gauge, KeyRound, Pencil, Route, ShieldCheck } from "lucide-react";
import { Badge, Button, IconButton, IconTile, Select, Tabs, type Hue } from "@/components/shell";
import type { ModelRow, Overview } from "../types";
import { KeyForm, NewKeyDialog, type CreatedKey } from "./KeysTab";
import { MetaDialog, QueryDialog, RateLimitsEditor } from "./EndpointDialogs";
import { FORMATS, snippet, type SnippetFormat, type SnippetLang } from "./snippets";
import { Card, CodeSnippet, CopyField, fmtAgo } from "./ui";

function Step({ n, title, children }: { n: number; title: string; children: ReactNode }) {
  return (
    <div>
      <div className="mb-2 flex items-center gap-2">
        <span className="flex size-5 items-center justify-center rounded-full bg-[image:var(--grad-primary)] text-[12px] font-semibold text-[var(--on-grad)] shadow-[var(--glow-soft)]">{n}</span>
        <span className="font-semibold">{title}</span>
      </div>
      {children}
    </div>
  );
}

function Task({ done, icon, hue, title, description, action }: { done: boolean; icon: ReactNode; hue: Hue; title: string; description: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex items-start gap-3 py-2">
      <IconTile icon={icon} hue={done ? "emerald" : hue} size="sm" className="mt-0.5" />
      <div className="min-w-0 flex-1"><div className="flex items-center gap-2 font-semibold">{title}{done && <Badge tone="ok">Done</Badge>}</div><div className="text-[var(--muted)]">{description}</div></div>
      {action}
    </div>
  );
}

export default function OverviewTab({ data, model, restricted, goTab, onChanged }: {
  data: Overview; model: ModelRow; restricted: boolean; goTab: (t: string) => void; onChanged: (m?: ModelRow) => void;
}) {
  const isAdmin = useHasPermission("admin.manage"); // keys, descriptions, tags and limits are changed by administrators; the server answers 403 otherwise
  const [format, setFormat] = useState<SnippetFormat>(model.kind === "embedding" ? "embeddings" : "chat");
  const [lang, setLang] = useState<SnippetLang>("curl");
  const [keyForm, setKeyForm] = useState(false);
  const [created, setCreated] = useState<CreatedKey | null>(null);
  const [querying, setQuerying] = useState(false);
  const [meta, setMeta] = useState<"description" | "tags" | null>(null);
  const [limitsOpen, setLimitsOpen] = useState(false);

  const formats = FORMATS.filter((f) => f.kinds.includes(model.kind));
  const tasks = [true, model.has_rate_limits, model.has_fallbacks, restricted];
  const done = tasks.filter(Boolean).length;
  const tags = Object.entries(model.tags);
  const usable = model.enabled && model.provider_enabled;

  return (
    <div className="grid grid-cols-[minmax(0,1fr)_300px] items-start gap-4">
      <Card title="Get started" hint="Call this endpoint from any OpenAI client."
        actions={formats.length > 1 ? <Select aria-label="Request format" value={format} onChange={setFormat} options={formats} className="w-[220px]" /> : <Badge>{formats[0].label}</Badge>}>
        <div className="space-y-5">
          {!usable && <div className="rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2 text-[var(--warn)]">This endpoint is {model.enabled ? "served by a provider that is turned off" : "turned off"}, so calls to it fail until you turn it on.</div>}
          <Step n={1} title="Get your access key">
            {!data.direct_access ? (
              <span className="text-[var(--muted)]">Direct model access is turned off for this workspace, so virtual keys are refused. Use Try in browser or the Playground to call this endpoint.{isAdmin && <> Turn it on in <Link href="/settings/workspace/security" className="text-[var(--link)] hover:underline">Security settings</Link>.</>}</span>
            ) : isAdmin ? (
              <>
                <Button variant="primary" size="sm" icon={<KeyRound />} onClick={() => setKeyForm(true)}>Create virtual key</Button>
                <span className="ml-3 text-[var(--muted)]">Send it as the bearer token. Manage keys in the <Link href="/ai-gateway?tab=keys" className="text-[var(--link)] hover:underline">Virtual keys</Link> tab.</span>
              </>
            ) : (
              <span className="text-[var(--muted)]">Virtual keys are issued by a workspace administrator. Ask one for a key, or use Try in browser to call this endpoint now.</span>
            )}
          </Step>
          <Step n={2} title="Make your first request">
            <Tabs value={lang} onChange={setLang} tabs={[{ value: "curl", label: "cURL" }, { value: "python", label: "Python" }, { value: "javascript", label: "JavaScript" }]} />
            <div className="mt-4"><CodeSnippet text={snippet(lang, format, data.gateway.base_url, model.alias)} /></div>
          </Step>
        </div>
        <div className="mt-4 flex justify-end"><Button disabled={!usable} onClick={() => setQuerying(true)}>Try in browser</Button></div>
      </Card>

      <aside className="flex min-w-0 flex-col gap-4 text-[13px]">
        <Card title="About this endpoint">
          <dl className="grid grid-cols-[88px_minmax(0,1fr)] gap-x-3 leading-6">
            {isAdmin && <><dt className="text-[var(--muted)]">Owner</dt><dd className="truncate">{model.created_by ?? "-"}</dd>
            <dt className="text-[var(--muted)]">Last updated</dt><dd>{fmtAgo(model.updated_at)}</dd></>}
            <dt className="text-[var(--muted)]">Provider</dt><dd className="truncate">{model.provider_name}</dd>
            {isAdmin && <><dt className="text-[var(--muted)]">Model</dt><dd className="mono truncate text-[12px] leading-6" title={model.upstream}>{model.upstream}</dd></>}
            <dt className="text-[var(--muted)]">Type</dt><dd>{model.kind === "chat" ? "Chat" : "Embedding"}{data.default_model === model.alias && <span className="ml-2"><Badge tone="info">Default</Badge></span>}</dd>
            <dt className="text-[var(--muted)]">Description</dt>
            <dd className="min-w-0">{model.description
              ? <span className="inline-flex items-start gap-1"><span className="break-words">{model.description}</span>{isAdmin && <IconButton label="Edit description" size="sm" icon={<Pencil />} onClick={() => setMeta("description")} />}</span>
              : isAdmin ? <button type="button" className="cursor-pointer text-[var(--link)] hover:underline" onClick={() => setMeta("description")}>Add description</button> : <span className="text-[var(--muted)]">None</span>}</dd>
          </dl>
          <div className="mt-3"><div className="mb-1 text-[var(--muted)]">Base URL</div><CopyField text={data.gateway.base_url} label="Copy base URL" what="URL" /></div>
        </Card>
        {isAdmin && (
          <Card title="Governance setup" hint={`${done} of 4 tasks done`}>
            <div className="mb-2 h-2 overflow-hidden rounded-full bg-[var(--surface-4)]"><div className="h-full rounded-full bg-[image:var(--grad-primary)] shadow-[0_0_10px_var(--accent)] transition-[width]" style={{ width: `${(done / 4) * 100}%` }} /></div>
            <Task done icon={<Activity />} hue="cyan" title="Usage tracking" description={<>Requests, tokens, latency and cost are recorded. <button type="button" className="cursor-pointer text-[var(--link)] hover:underline" onClick={() => goTab("metrics")}>View metrics</button></>} />
            <Task done={model.has_rate_limits} icon={<Gauge />} hue="amber" title="Rate limits" description="Limit requests and tokens per minute." action={<Button size="sm" onClick={() => setLimitsOpen(true)}>{model.has_rate_limits ? "Edit" : "Set up"}</Button>} />
            <Task done={model.has_fallbacks} icon={<Route />} hue="violet" title="Fallbacks and retries" description="Fail over to another endpoint." action={<Button size="sm" onClick={() => goTab("routing")}>{model.has_fallbacks ? "Edit" : "Set up"}</Button>} />
            <Task done={restricted} icon={<ShieldCheck />} hue="rose" title="Permissions" description="Restrict who can query this endpoint." action={<Button size="sm" onClick={() => goTab("permissions")}>{restricted ? "Edit" : "Set up"}</Button>} />
          </Card>
        )}
        {(isAdmin || tags.length > 0) && (
          <Card title="Tags">
            <div className="flex flex-wrap items-center gap-1.5">
              {tags.map(([k, v]) => <Badge key={k} className="max-w-full"><span className="truncate"><b className="font-semibold">{k}</b>{v ? `: ${v}` : ""}</span></Badge>)}
              {isAdmin && tags.length === 0 && <button type="button" className="cursor-pointer text-[var(--link)] hover:underline" onClick={() => setMeta("tags")}>Add tags</button>}
              {isAdmin && tags.length > 0 && <IconButton label="Edit tags" size="sm" icon={<Pencil />} onClick={() => setMeta("tags")} />}
            </div>
          </Card>
        )}
      </aside>

      {keyForm && <KeyForm data={data} existing={null} presetModels={[model.alias]} onClose={() => setKeyForm(false)} onSaved={(c) => { setKeyForm(false); if (c) setCreated(c); }} />}
      {created && <NewKeyDialog created={created} baseUrl={data.gateway.base_url} onClose={() => setCreated(null)} />}
      {querying && <QueryDialog model={model} onClose={() => setQuerying(false)} />}
      {meta && <MetaDialog model={model} what={meta} onClose={() => setMeta(null)} onSaved={(m) => { setMeta(null); onChanged(m); }} />}
      {limitsOpen && <RateLimitsEditor model={model} onClose={() => setLimitsOpen(false)} onSaved={() => { setLimitsOpen(false); onChanged(); }} />}
    </div>
  );
}
