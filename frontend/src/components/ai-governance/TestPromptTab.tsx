// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { FlaskConical } from "lucide-react";
import { Fragment, useMemo, useState } from "react";
import { api } from "@/app/lib";
import { ErrorBanner, useFetch } from "@/components/admin/ui";
import { Badge, Button, EmptyState, Field, Select, Skeleton, Table, TextArea, type Column } from "@/components/shell";
import {
  CLASSIFICATION_LABEL, CLASSIFICATION_TONE, DECISION_LABEL, DECISION_TONE, GOV_API, PAGE_LIMIT, SOURCE_LABEL, type Page, type PromptFinding, type PromptModelRow, type TemplateRow,
  type TestDraft, type TestPromptOut,
} from "./types";
import { useAgents, useGateway, useSpaces } from "./useLookups";

const EFFECTIVE = "effective";
const DRAFT = "draft";
const NO_MODEL = "";
const NO_PURPOSE = "";
const NO_SCOPE = "none";
const EXCERPT_CONTEXT = 24;
const MODEL_REFUSAL_CODES = ["model_not_local", "external_denied", "provider_not_approved", "route_local_only", "route_model_not_allowed"];
type ScopeChoice = "none" | "space" | "agent" | "endpoint";
type Slot = { label: string; text: string };

/** A few words around one finding with every finding of the same text replaced by its entity name, so no sensitive value shows up in the context either. */
function excerpt(text: string, same: PromptFinding[], target: PromptFinding): string {
  let masked = "";
  let at = 0;
  let from = 0;
  let to = 0;
  for (const f of [...same].sort((a, b) => a.start - b.start)) {
    if (f.start < at) continue;
    masked += text.slice(at, f.start);
    if (f === target) from = masked.length;
    masked += `[${f.entity}]`;
    if (f === target) to = masked.length;
    at = f.end;
  }
  masked += text.slice(at);
  return `${from > EXCERPT_CONTEXT ? "..." : ""}${masked.slice(Math.max(0, from - EXCERPT_CONTEXT), to + EXCERPT_CONTEXT)}${to + EXCERPT_CONTEXT < masked.length ? "..." : ""}`;
}

/** The original text with each finding highlighted. It is rendered from the text in this browser; the server never returns the prompt. */
function Highlighted({ text, findings }: { text: string; findings: PromptFinding[] }) {
  const sorted = [...findings].sort((a, b) => a.start - b.start);
  const parts: { key: string; plain: string; hit?: string }[] = [];
  let at = 0;
  for (const f of sorted) {
    if (f.start < at) continue;
    parts.push({ key: `p${at}`, plain: text.slice(at, f.start) });
    parts.push({ key: `h${f.start}`, plain: "", hit: text.slice(f.start, f.end) });
    at = f.end;
  }
  parts.push({ key: `p${at}`, plain: text.slice(at) });
  return (
    <pre className="mono whitespace-pre-wrap break-words text-[12px] leading-5">
      {parts.map((p) => (p.hit !== undefined ? <mark key={p.key} className="rounded bg-[var(--warn-bg)] px-0.5 text-[var(--warn)]">{p.hit}</mark> : <Fragment key={p.key}>{p.plain}</Fragment>))}
    </pre>
  );
}

function Results({ out, slots, stale }: { out: TestPromptOut; slots: Slot[]; stale: boolean }) {
  const refused = out.model !== null && out.reasons.some((r) => MODEL_REFUSAL_CODES.includes(r));
  const columns: Column<PromptModelRow>[] = [
    { key: "alias", header: "Model", width: "28%", cell: (m) => <span className="mono truncate" title={m.alias}>{m.alias}</span> },
    { key: "class", header: "Type", width: "100px", cell: (m) => <Badge tone={m.class === "local" ? "ok" : "info"}>{m.class === "local" ? "Local" : "External"}</Badge> },
    { key: "provider", header: "Connection", width: "20%", cell: (m) => <span className="truncate">{m.provider}</span> },
    { key: "eligible", header: "Eligible", width: "100px", cell: (m) => <Badge tone={m.eligible ? "ok" : "err"} dot>{m.eligible ? "Yes" : "No"}</Badge> },
    { key: "reason", header: "Reason", cell: (m) => <span className="block whitespace-normal break-words py-1 text-[var(--muted)]">{m.reason ?? "Allowed by this policy."}</span> },
  ];
  return (
    <div className="space-y-5" aria-live="polite">
      {stale && <p className="text-[12px] text-[var(--muted)]">You changed the inputs after this result. Run the test again to update it.</p>}
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={DECISION_TONE[out.decision]} dot>{DECISION_LABEL[out.decision]}</Badge>
        {refused && <Badge tone="err">Refused model</Badge>}
        <span className="text-[13px] text-[var(--muted)]">
          {out.decision === "allow" && "The prompt goes to the model unchanged."}
          {out.decision === "warn" && "The prompt goes to the model unchanged; the findings are recorded."}
          {out.decision === "redact" && "The prompt goes to the model with the findings replaced by placeholders."}
          {out.decision === "block" && "Nothing is sent to a model."}
        </span>
      </div>
      {out.messages.length > 0 && <ul aria-label="Why" className="list-disc space-y-1 pl-5 text-[13px]">{out.messages.map((m) => <li key={m}>{m}</li>)}</ul>}

      <section aria-label="Findings">
        <h3 className="mb-2 text-[13px] font-semibold">Findings</h3>
        {out.findings.length === 0 ? <p className="text-[13px] text-[var(--muted)]">Nothing sensitive was found with the controls of this policy.</p> : (
          <ul className="space-y-1.5">
            {out.findings.map((f, i) => (
              <li key={`${f.text_index}-${f.start}-${i}`} className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md border border-[var(--divider)] bg-[var(--surface-2)] px-3 py-2">
                <Badge tone="warn" className="mono">{f.entity}</Badge>
                <span className="tnum text-[12px] text-[var(--muted)]" title="How sure the detector is">score {f.score.toFixed(2)}</span>
                <span className="mono min-w-0 break-all text-[12px]">{excerpt(slots[f.text_index]?.text ?? "", out.findings.filter((g) => g.text_index === f.text_index), f)}</span>
                {slots.length > 1 && <span className="text-[12px] text-[var(--muted)]">in {slots[f.text_index]?.label}</span>}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-label="Original and sent text" className="grid gap-3 md:grid-cols-2">
        <div className="min-w-0 rounded-lg border border-[var(--line)] p-3">
          <h3 className="mb-1 text-[13px] font-semibold">Original</h3>
          <p className="mb-2 text-[12px] text-[var(--muted)]">Stays in this browser. Findings are highlighted.</p>
          <div className="space-y-3">{slots.map((s, i) => (
            <div key={s.label}>{slots.length > 1 && <div className="mb-1 text-[12px] font-medium text-[var(--muted)]">{s.label}</div>}<Highlighted text={s.text} findings={out.findings.filter((f) => f.text_index === i)} /></div>
          ))}</div>
        </div>
        <div className="min-w-0 rounded-lg border border-[var(--line)] p-3">
          <h3 className="mb-1 text-[13px] font-semibold">Sent to the model</h3>
          <p className="mb-2 text-[12px] text-[var(--muted)]">The prompt as the model would receive it.</p>
          {out.decision === "block" || out.redacted_texts === null ? <p className="text-[13px] text-[var(--muted)]">Blocked: nothing is sent.</p> : (
            <div className="space-y-3">{out.redacted_texts.map((t, i) => (
              <div key={slots[i]?.label ?? i}>{slots.length > 1 && <div className="mb-1 text-[12px] font-medium text-[var(--muted)]">{slots[i]?.label}</div>}<pre className="mono whitespace-pre-wrap break-words text-[12px] leading-5">{t}</pre></div>
            ))}</div>
          )}
        </div>
      </section>

      <section aria-label="Eligible models">
        <h3 className="mb-2 text-[13px] font-semibold">Models under this policy</h3>
        <Table columns={columns} rows={out.models} rowKey={(m) => m.alias} minWidth={640} empty={<EmptyState compact art="list" title="No chat models" description="Add a connection and enable a chat model in AI Gateway." />} />
      </section>

      <section aria-label="Policy applied" className="rounded-lg border border-[var(--line)] p-3">
        <div className="mb-2 flex flex-wrap items-center gap-2">
          <h3 className="text-[13px] font-semibold">{out.policy.template}{out.policy.version > 0 ? ` v${out.policy.version}` : ""}</h3>
          <Badge tone={CLASSIFICATION_TONE[out.policy.classification]}>{CLASSIFICATION_LABEL[out.policy.classification]}</Badge>
          <span className="text-[12px] text-[var(--muted)]">{SOURCE_LABEL[out.policy.source] ?? out.policy.source}</span>
        </div>
        <ul className="list-disc space-y-1 pl-5 text-[13px]">{out.policy.summary.map((s) => <li key={s}>{s}</li>)}</ul>
      </section>
    </div>
  );
}

/** The dry run: type a prompt, choose the policy (saved, draft or the one that applies to a scope), see what the guard would do. No model is called. */
export function TestPromptPanel({ draft, templateId }: { draft?: TestDraft; templateId?: string }) {
  const templates = useFetch<Page<TemplateRow>>(`${GOV_API}/templates?limit=${PAGE_LIMIT}`);
  const gateway = useGateway();
  const spaces = useSpaces();
  const agents = useAgents();
  const [text, setText] = useState("");
  const [system, setSystem] = useState("");
  const [policy, setPolicy] = useState(draft ? DRAFT : (templateId ?? EFFECTIVE));
  const [scope, setScope] = useState<ScopeChoice>(NO_SCOPE);
  const [scopeId, setScopeId] = useState("");
  const [model, setModel] = useState(NO_MODEL);
  const [purpose, setPurpose] = useState(NO_PURPOSE);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<{ out: TestPromptOut; slots: Slot[]; signature: string } | null>(null);

  const chatModels = (gateway.data?.models ?? []).filter((m) => m.kind === "chat" && m.enabled && m.provider_enabled);
  const scopeOptions: Record<Exclude<ScopeChoice, "none">, { value: string; label: string }[]> = {
    space: (spaces.data?.items ?? []).map((s) => ({ value: s.id, label: s.name })),
    agent: (agents.data?.items ?? []).map((a) => ({ value: a.name, label: a.name })),
    endpoint: chatModels.map((m) => ({ value: m.alias, label: m.alias })),
  };
  const usesScope = policy === EFFECTIVE;
  const signature = JSON.stringify([text, system, policy, scope, scopeId, model, purpose]);

  const request = useMemo(() => {
    const messages = [...(system.trim() ? [{ role: "system", content: system }] : []), { role: "user", content: text }];
    const base: Record<string, unknown> = { messages, model: model || null, purpose: purpose || null };
    if (policy === DRAFT && draft) base.body = draft.body;
    else if (policy !== EFFECTIVE) base.template_id = policy;
    else if (scope !== NO_SCOPE && scopeId) base[scope] = scopeId;
    return { messages, base };
  }, [text, system, policy, scope, scopeId, model, purpose, draft]);

  async function run() {
    setRunning(true);
    setError(null);
    try {
      const out = await api<TestPromptOut>(`${GOV_API}/test-prompt`, { method: "POST", quiet: true, body: JSON.stringify(request.base) });
      setResult({ out, signature, slots: request.messages.map((m) => ({ label: m.role === "system" ? "System message" : "Prompt", text: m.content })) });
    } catch (e) {
      setError(e instanceof Error ? e.message : "The test could not run.");
    }
    setRunning(false);
  }

  const policyOptions = [
    ...(draft ? [{ value: DRAFT, label: `Draft: ${draft.name} (unsaved)` }] : []),
    { value: EFFECTIVE, label: "The policy that applies to a scope" },
    ...(templates.data?.items ?? []).map((t) => ({ value: t.id, label: `${t.name} v${t.current_version}` })),
  ];

  return (
    <div className="space-y-5">
      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_320px]">
        <div className="space-y-4">
          <Field label="Prompt" required hint="Try a card number or an email address. The text is sent only to the test endpoint of this workspace, no model is called and nothing is stored.">
            <TextArea rows={8} value={text} onChange={(e) => setText(e.target.value)} placeholder="Summarize the complaint from jane.doe@example.com who paid with card 4111 1111 1111 1111." />
          </Field>
          <Field label="System message" hint="Optional. Scanned as well.">
            <TextArea rows={2} value={system} onChange={(e) => setSystem(e.target.value)} />
          </Field>
        </div>
        <div className="space-y-4">
          <div className="flex flex-col gap-1">
            <span className="font-medium">Policy</span>
            <Select aria-label="Policy" value={policy} onChange={setPolicy} options={policyOptions} placeholder="Loading templates" />
            {templates.error && <span role="alert" className="text-[12px] text-[var(--err)]">{templates.error}</span>}
          </div>
          {usesScope && (
            <div className="flex flex-col gap-1">
              <span className="font-medium">Scope</span>
              <Select aria-label="Scope" value={scope} onChange={(v: ScopeChoice) => { setScope(v); setScopeId(""); }}
                options={[{ value: "none", label: "Workspace" }, { value: "space", label: "Vyx space" }, { value: "agent", label: "Agent" }, { value: "endpoint", label: "Gateway endpoint" }]} />
              {scope !== NO_SCOPE && (
                <Select aria-label="Scope name" value={scopeId} onChange={setScopeId} options={scopeOptions[scope]} placeholder={`Choose a ${scope === "endpoint" ? "gateway endpoint" : scope}`} />
              )}
              <span className="text-[12px] text-[var(--muted)]">The policy is resolved the same way a real call would be.</span>
            </div>
          )}
          <div className="flex flex-col gap-1">
            <span className="font-medium">Model</span>
            <Select aria-label="Model" value={model} onChange={setModel} options={[{ value: NO_MODEL, label: "Not chosen (judged as external)" }, ...chatModels.map((m) => ({ value: m.alias, label: m.alias, description: m.provider_name }))]} />
            <span className="text-[12px] text-[var(--muted)]">Choose one to see whether the policy would refuse it.</span>
          </div>
          <div className="flex flex-col gap-1">
            <span className="font-medium">Purpose</span>
            <Select aria-label="Purpose" value={purpose} onChange={setPurpose}
              options={[{ value: NO_PURPOSE, label: "Not chosen" }, ...(gateway.data?.routing.purposes ?? []).filter((p) => p.kind === "chat").map((p) => ({ value: p.id, label: p.label }))]} />
            <span className="text-[12px] text-[var(--muted)]">Applies the routing rules of this purpose.</span>
          </div>
          <Button variant="primary" icon={<FlaskConical />} loading={running} disabled={text.trim() === "" || (usesScope && scope !== NO_SCOPE && scopeId === "")} onClick={() => void run()}>Run test</Button>
        </div>
      </div>

      {error && <ErrorBanner>{error}</ErrorBanner>}
      {running && !result && <div role="status" aria-label="Running the test" className="space-y-2"><Skeleton className="h-6 w-60" /><Skeleton className="h-32 w-full" /></div>}
      {result ? <Results out={result.out} slots={result.slots} stale={result.signature !== signature} />
        : !running && !error && <EmptyState compact art="search" title="No result yet" description="Enter a prompt and run the test to see the decision, the findings and the text a model would receive." />}
    </div>
  );
}

export default function TestPromptTab() {
  return <TestPromptPanel />;
}
