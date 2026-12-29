// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";
import { Check } from "@/components/admin/ui";
import { Field, Skeleton, TextArea } from "@/components/shell";
import { Group, NameChecklist, NumberField, Panel, RadioCards, SwitchRow } from "../fields";
import {
  CLASSIFICATION_LABEL, CLASSIFICATIONS, ENTITY_LABEL, MAX_CELLS_CEILING, MAX_DESCRIPTION_CHARS, MAX_PROMPT_CHARS_CEILING, MAX_RESIDENCY_CHARS, MAX_RETENTION_DAYS, MAX_ROWS_CEILING,
  PRESIDIO_ENTITIES, type AuditLevel, type Classification, type DlpApply, type DlpMode, type ExternalGate, type GatewayOverview, type ModelMode, type PolicyBody,
  type ReviewMode, type RouteConstraint, type SqlWrites, type ToolCatalog,
} from "../types";
import CustomPatterns from "./CustomPatterns";
import { setPath } from "./draft";

type Lookup<T> = { data: T | null; error: string | null };

const CLASSIFICATION_HELP: Record<Classification, string> = {
  open: "Sandbox or public data. Nothing here is sensitive.",
  internal: "Everyday company data. The default for most work.",
  confidential: "Customer, employee or financial data that must not leak.",
  regulated: "Data under law or contract, such as health or payment data.",
};
const MODE_OPTIONS: { value: ModelMode; title: string; description: string }[] = [
  { value: "local_only", title: "Local models only", description: "Only models that run on this host or network can answer. Nothing leaves your infrastructure." },
  { value: "approved_providers", title: "Local and approved providers", description: "Local models plus models from the connections you approve below." },
  { value: "any", title: "Any model", description: "Every enabled model can answer." },
];
const GATE_OPTIONS: { value: ExternalGate; title: string; description: string }[] = [
  { value: "allow", title: "Allow", description: "External models answer as the model rules above permit." },
  { value: "clean_only", title: "Clean prompts only", description: "An external model answers only when the prompt held no sensitive data." },
  { value: "deny", title: "Deny", description: "External models are never used, even from an approved provider." },
];
const DLP_OPTIONS: { value: DlpMode; title: string; description: string }[] = [
  { value: "off", title: "Off", description: "Prompts are not scanned." },
  { value: "warn", title: "Warn", description: "Findings are recorded and the prompt is sent unchanged." },
  { value: "redact", title: "Redact", description: "Sensitive values are replaced with placeholders such as <PERSON_1> before the model sees them." },
  { value: "block", title: "Block", description: "A prompt that holds sensitive data is refused." },
];
const APPLY_OPTIONS: { value: DlpApply; title: string; description: string }[] = [
  { value: "all", title: "All models", description: "Local models are scanned too." },
  { value: "external", title: "External models only", description: "Prompts to local models are sent as they are." },
];
const SQL_OPTIONS: { value: SqlWrites; title: string; description: string }[] = [
  { value: "never", title: "Never", description: "Vyx and agents never run SQL that changes data (INSERT, UPDATE, DELETE, DROP). People run such statements themselves in the SQL editor." },
  { value: "ask", title: "Ask first", description: "Vyx shows the statement and a person presses Run to confirm. Agents with nobody to ask are refused." },
  { value: "auto_read", title: "Read-only runs automatically", description: "Vyx runs read-only SQL on its own and still asks before SQL that changes data." },
];
const AUDIT_OPTIONS: { value: AuditLevel; title: string; description: string }[] = [
  { value: "metadata", title: "Metadata only", description: "Who, when, which model, how large and what the guard decided. No prompt or answer text." },
  { value: "full_sealed", title: "Full content, sealed", description: "Prompts and answers are kept encrypted. Only their owner can read them, or an administrator with a legal access grant." },
  { value: "none", title: "Nothing logged", description: "AI calls are not recorded. Reviews and the activity page show nothing for this policy." },
];
const REVIEW_OPTIONS: { value: ReviewMode; title: string; description: string }[] = [
  { value: "off", title: "Off", description: "Blocked and redacted calls are only logged." },
  { value: "queue", title: "Review queue", description: "Blocked, redacted and flagged calls wait for a reviewer on the Review tab." },
];

function PanelNote({ tone = "muted", children }: { tone?: "muted" | "warn"; children: ReactNode }) {
  return tone === "warn"
    ? <div role="note" className="flex items-start gap-2 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2.5 text-[13px]"><TriangleAlert size={16} aria-hidden className="mt-0.5 shrink-0 text-[var(--warn)]" /><div>{children}</div></div>
    : <p className="text-[13px] text-[var(--muted)]">{children}</p>;
}

/** All-or-listed picker for tools and MCP servers: `null` allows everything, a list allows exactly those names. */
function AllowList({ label, value, onChange, names, loading, allLabel, onlyLabel, emptyText, missingNote }:
  { label: string; value: string[] | null; onChange: (v: string[] | null) => void; names: { name: string; detail?: string }[]; loading: boolean; allLabel: string; onlyLabel: string; emptyText: string; missingNote: string }) {
  return (
    <Group label={label}>
      <RadioCards label={label} value={value === null ? "all" : "only"} onChange={(v) => onChange(v === "all" ? null : [])}
        options={[{ value: "all", title: allLabel, description: "No restriction." }, { value: "only", title: onlyLabel, description: "Only the names you tick can be used." }]} columns={2} />
      {value !== null && (loading ? <Skeleton className="h-16 w-full" /> : (
        <>
          <NameChecklist label={`${label}, allowed`} options={names} value={value} onChange={onChange} empty={emptyText} missingNote={missingNote} />
          {value.length === 0 && <PanelNote tone="warn">Nothing is ticked, so none of these can be used under this policy.</PanelNote>}
        </>
      ))}
    </Group>
  );
}

function RoutingRules({ body, onChange, gateway }: { body: PolicyBody; onChange: (next: Record<string, RouteConstraint>) => void; gateway: Lookup<GatewayOverview> }) {
  const purposes = gateway.data?.routing.purposes ?? [];
  const known = new Set(purposes.map((p) => p.id));
  const orphan = Object.keys(body.routing).filter((k) => !known.has(k)).map((id) => ({ id, label: id, kind: "chat", help: "This purpose no longer exists in the AI Gateway." }));
  const put = (id: string, rule: RouteConstraint) => {
    const next = { ...body.routing };
    if (!rule.local_only && rule.allowed_models === null) delete next[id];
    else next[id] = rule;
    onChange(next);
  };
  if (!gateway.data && !gateway.error) return <Skeleton className="h-24 w-full" />;
  if (purposes.length === 0) return <PanelNote>{gateway.error ? `The AI Gateway purposes could not be loaded: ${gateway.error}` : "The AI Gateway has no routing purposes."}</PanelNote>;
  return (
    <ul aria-label="Routing constraints" className="space-y-3">
      {[...purposes, ...orphan].map((p) => {
        const rule = body.routing[p.id] ?? { allowed_models: null, local_only: false };
        const models = (gateway.data?.models ?? []).filter((m) => m.kind === p.kind && m.enabled).map((m) => ({ name: m.alias, detail: m.provider_name }));
        return (
          <li key={p.id} className="space-y-2.5 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-3">
            <div>
              <div className="font-medium">{p.label}</div>
              <div className="text-[12px] text-[var(--muted)]">{p.help}</div>
            </div>
            <Check checked={rule.local_only} onChange={(v) => put(p.id, { ...rule, local_only: v })}>Local models only for {p.label}</Check>
            <Check checked={rule.allowed_models !== null} onChange={(v) => put(p.id, { ...rule, allowed_models: v ? [] : null })}>Limit to chosen models</Check>
            {rule.allowed_models !== null && (
              <NameChecklist label={`Models allowed for ${p.label}`} options={models} value={rule.allowed_models} onChange={(v) => put(p.id, { ...rule, allowed_models: v })}
                empty="No enabled models of this kind. Add one in AI Gateway." missingNote="No longer available" />
            )}
          </li>
        );
      })}
    </ul>
  );
}

export type PolicyFormProps = {
  body: PolicyBody; description: string; errors: Map<string, string>; gateway: Lookup<GatewayOverview>; catalog: Lookup<ToolCatalog>;
  onBody: (next: PolicyBody) => void; onDescription: (v: string) => void;
};

/** Every control of a policy, grouped in sections. Disable the whole form with a surrounding `<fieldset disabled>`. */
export default function PolicyForm({ body, description, errors, gateway, catalog, onBody, onDescription }: PolicyFormProps) {
  const set = (path: string, value: unknown) => onBody(setPath(body, path, value));
  const providers = (gateway.data?.providers ?? []).map((p) => ({ name: p.name, detail: p.enabled ? p.kind_label : `${p.kind_label}, disabled` }));
  const toolNames = (catalog.data?.tools ?? []).map((t) => ({ name: t.name, detail: t.description || t.source }));
  const mcpNames = (catalog.data?.mcp_servers ?? []).map((s) => ({ name: s.name, detail: s.enabled ? undefined : "disabled" }));
  const toggleEntity = (entity: string, on: boolean) => set("dlp.presidio_entities", on ? [...body.dlp.presidio_entities, entity] : body.dlp.presidio_entities.filter((e) => e !== entity));
  const pickerWait = (l: Lookup<unknown>) => !l.data && !l.error;

  return (
    <div className="space-y-5">
      <Panel id="general" title="General" description="What this policy is for and how sensitive the data it covers is.">
        <Field label="Description" hint="Shown in the template list and in assignments." error={errors.get("description")}>
          <TextArea rows={2} maxLength={MAX_DESCRIPTION_CHARS} value={description} onChange={(e) => onDescription(e.target.value)} />
        </Field>
        <Group label="Classification" hint="A label for people and reports. The controls below are what enforce the policy." error={errors.get("classification")}>
          <RadioCards label="Classification" columns={2} value={body.classification} onChange={(v) => set("classification", v)}
            options={CLASSIFICATIONS.map((c) => ({ value: c, title: CLASSIFICATION_LABEL[c], description: CLASSIFICATION_HELP[c] }))} />
        </Group>
      </Panel>

      <Panel id="models" title="Models" description="Which models may answer, and whether models outside your network may be used at all.">
        <Group label="Allowed models" error={errors.get("models.mode")}>
          <RadioCards label="Allowed models" value={body.models.mode} options={MODE_OPTIONS} onChange={(v) => set("models.mode", v)} />
        </Group>
        {body.models.mode === "approved_providers" && (
          <Group label="Approved providers" hint="Connections from AI Gateway whose models may be used in addition to local ones." error={errors.get("models.approved_providers")}>
            {pickerWait(gateway) ? <Skeleton className="h-16 w-full" /> : (
              <NameChecklist label="Approved providers" options={providers} value={body.models.approved_providers} onChange={(v) => set("models.approved_providers", v)}
                empty={gateway.error ? `The connections could not be loaded: ${gateway.error}` : "No connections yet. Add one in AI Gateway."} missingNote="No such connection" />
            )}
          </Group>
        )}
        {body.models.mode !== "local_only" && (
          <Group label="External model gate" hint="An extra rule for models that are not local." error={errors.get("models.external_gate")}>
            <RadioCards label="External model gate" columns={3} value={body.models.external_gate} options={GATE_OPTIONS} onChange={(v) => set("models.external_gate", v)} />
          </Group>
        )}
      </Panel>

      <Panel id="prompt-protection" title="Prompt protection" description="Look for sensitive values in prompts before they reach a model, and decide what happens when something is found.">
        <Group label="DLP mode" error={errors.get("dlp.mode")}>
          <RadioCards label="DLP mode" columns={2} value={body.dlp.mode} options={DLP_OPTIONS} onChange={(v) => set("dlp.mode", v)} />
        </Group>
        {body.dlp.mode !== "off" && (
          <>
            <Group label="Apply to" error={errors.get("dlp.apply_to")}>
              <RadioCards label="Apply DLP to" columns={2} value={body.dlp.apply_to} options={APPLY_OPTIONS} onChange={(v) => set("dlp.apply_to", v)} />
            </Group>
            <Group label="Personal data to look for" hint="Detected with Presidio, a language-based detector. It can miss values and can flag harmless ones." error={errors.get("dlp.presidio_entities")}>
              <div className="grid gap-x-4 gap-y-2 sm:grid-cols-2">
                {PRESIDIO_ENTITIES.map((e) => (
                  <Check key={e} checked={body.dlp.presidio_entities.includes(e)} onChange={(on) => toggleEntity(e, on)}>{ENTITY_LABEL[e]}</Check>
                ))}
              </div>
            </Group>
            <SwitchRow label="Secrets and API keys" description="Keys, tokens and passwords found by pattern. Reliable for well-known formats." checked={body.dlp.secrets} onChange={(v) => set("dlp.secrets", v)} />
            <SwitchRow label="Credit card numbers" description="Card numbers that pass the checksum, found by pattern." checked={body.dlp.credit_cards} onChange={(v) => set("dlp.credit_cards", v)} />
            <Group label="Custom patterns" hint="Regular expressions for values only your organisation uses.">
              <CustomPatterns body={body} rows={body.dlp.custom} errors={errors} onChange={(rows) => set("dlp.custom", rows)} />
            </Group>
            {body.dlp.mode === "redact" && (
              <SwitchRow label="Restore placeholders in answers" description="The model never sees the value; the reader still gets a natural answer because placeholders are replaced with the original text." checked={body.dlp.restore_placeholders} onChange={(v) => set("dlp.restore_placeholders", v)} />
            )}
          </>
        )}
        <SwitchRow label="Scan answers" description="Flag a secret or card number in a model's answer, and mask it when the mode is Redact or Block." checked={body.dlp.scan_responses} onChange={(v) => set("dlp.scan_responses", v)} />
      </Panel>

      <Panel id="data" title="Data sent to models" description="What table data may go into a prompt. A limit of 0 means no limit.">
        <SwitchRow label="Leave out pii columns" description="Values of columns tagged pii in the catalog are replaced with a marker instead of going into a prompt." checked={body.data.exclude_pii_columns} onChange={(v) => set("data.exclude_pii_columns", v)} />
        <SwitchRow label="Leave out masked columns" description="Values of columns a data policy masks for the person asking are replaced with a marker." checked={body.data.exclude_masked_columns} onChange={(v) => set("data.exclude_masked_columns", v)} />
        <div className="flex flex-wrap gap-x-8 gap-y-4">
          <NumberField label="Max rows" suffix="rows" max={MAX_ROWS_CEILING} value={body.data.max_rows} onChange={(n) => set("data.max_rows", n)} error={errors.get("data.max_rows")} hint="Table rows attached to one prompt." />
          <NumberField label="Max cells" suffix="cells" max={MAX_CELLS_CEILING} value={body.data.max_cells} onChange={(n) => set("data.max_cells", n)} error={errors.get("data.max_cells")} hint="Rows times columns." />
          <NumberField label="Max prompt size" suffix="chars" max={MAX_PROMPT_CHARS_CEILING} value={body.data.max_prompt_chars} onChange={(n) => set("data.max_prompt_chars", n)} error={errors.get("data.max_prompt_chars")} hint="A longer prompt is refused." />
        </div>
      </Panel>

      <Panel id="agents" title="Vyx and agents" description="What Vyx and agents may do on their own: change data and call tools.">
        <Group label="SQL that changes data" error={errors.get("sql_writes")}>
          <RadioCards label="SQL that changes data" value={body.sql_writes} options={SQL_OPTIONS} onChange={(v) => set("sql_writes", v)} />
        </Group>
        <AllowList label="Tools" value={body.tools.allowed_tools} onChange={(v) => set("tools.allowed_tools", v)} names={toolNames} loading={pickerWait(catalog)}
          allLabel="All tools" onlyLabel="Only these tools" missingNote="Not found" emptyText={catalog.error ? `Tools could not be loaded: ${catalog.error}` : "No tools found."} />
        <AllowList label="MCP servers" value={body.tools.allowed_mcp_servers} onChange={(v) => set("tools.allowed_mcp_servers", v)} names={mcpNames} loading={pickerWait(catalog)}
          allLabel="All MCP servers" onlyLabel="Only these servers" missingNote="Not found" emptyText={catalog.error ? `MCP servers could not be loaded: ${catalog.error}` : "No MCP servers are registered."} />
      </Panel>

      <Panel id="retention" title="Retention" description="How long AI content is kept before the nightly purge deletes it. 0 keeps it for ever.">
        <div className="flex flex-wrap gap-x-8 gap-y-4">
          <NumberField label="Chats" suffix="days" max={MAX_RETENTION_DAYS} value={body.retention.chat_days} onChange={(n) => set("retention.chat_days", n)} error={errors.get("retention.chat_days")} hint="Vyx and Playground conversations." />
          <NumberField label="Runs" suffix="days" max={MAX_RETENTION_DAYS} value={body.retention.run_days} onChange={(n) => set("retention.run_days", n)} error={errors.get("retention.run_days")} hint="Agent runs and steps." />
          <NumberField label="Traces" suffix="days" max={MAX_RETENTION_DAYS} value={body.retention.trace_days} onChange={(n) => set("retention.trace_days", n)} error={errors.get("retention.trace_days")} hint="Prompt and trace payloads." />
        </div>
        <SwitchRow label="Legal hold" description="Stops every purge of content this policy covers." checked={body.retention.legal_hold} onChange={(v) => set("retention.legal_hold", v)} />
        {body.retention.legal_hold && (
          <PanelNote tone="warn"><b>Legal hold is on.</b> Nothing is deleted, not even content older than the days above, until you turn it off. Use it only when legal counsel asks you to preserve data.</PanelNote>
        )}
      </Panel>

      <Panel id="audit" title="Audit and review" description="What is recorded about each AI call and who reviews the risky ones.">
        <Group label="Audit level" error={errors.get("audit_level")}>
          <RadioCards label="Audit level" value={body.audit_level} options={AUDIT_OPTIONS} onChange={(v) => set("audit_level", v)} />
        </Group>
        <Group label="Review" error={errors.get("review")}>
          <RadioCards label="Review" columns={2} value={body.review} options={REVIEW_OPTIONS} onChange={(v) => set("review", v)} />
        </Group>
      </Panel>

      <Panel id="exports" title="Exports" description="Whether people can take AI content out of the product.">
        <SwitchRow label="Allow download of AI content" description="Conversation and run exports. When off, downloads are refused with a message that names this policy." checked={body.allow_export} onChange={(v) => set("allow_export", v)} />
      </Panel>

      <Panel id="routing" title="Routing" description="Tighten the rules for one purpose, such as local models only for documents. These add to the model rules above.">
        <RoutingRules body={body} gateway={gateway} onChange={(next) => set("routing", next)} />
      </Panel>

      <Panel id="residency" title="Residency note" description="Where AI processing and storage may happen under this policy, for reviewers and auditors.">
        <Field label="Note" hint="Recorded with the policy and shown in summaries. It is not enforced by itself." error={errors.get("residency")}>
          <TextArea rows={2} maxLength={MAX_RESIDENCY_CHARS} value={body.residency} onChange={(e) => set("residency", e.target.value)} placeholder="For example: EU regions only" />
        </Field>
      </Panel>
    </div>
  );
}
