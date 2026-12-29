// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { TriangleAlert } from "lucide-react";
import { Field, Input, Select, TextArea } from "@/components/shell";
import { Check } from "../../gateway/ui";
import ToolPickers from "./ToolPickers";
import { TOOLS_WARNING, lacksToolSupport } from "./config";
import type { AgentConfig, Catalog } from "./types";

/** Number field that keeps what the user types and only reports values that parse; the text is restored on blur. */
function NumberInput({ value, onChange, min, max, step, placeholder, label }:
  { value: number | null; onChange: (v: number | null) => void; min: number; max: number; step: number; placeholder?: string; label: string }) {
  const [text, setText] = useState<string | null>(null);
  const shown = text ?? (value === null ? "" : String(value));
  return (
    <Input type="number" aria-label={label} value={shown} min={min} max={max} step={step} placeholder={placeholder} wrapperClassName="w-[120px]"
      onChange={(e) => {
        setText(e.target.value);
        if (e.target.value === "") { if (placeholder) onChange(null); return; }
        const n = Number(e.target.value);
        if (Number.isFinite(n) && n >= min && n <= max) onChange(n);
      }}
      onBlur={() => setText(null)} />
  );
}

function Heading({ children }: { children: ReactNode }) {
  return <h2 className="border-b border-[var(--divider)] pb-1 text-[14px] font-semibold">{children}</h2>;
}

/** Form for the agent configuration. All changes go to the parent's draft; nothing is saved from here. */
export default function AgentEditor({ draft, onChange, isNew, catalog, schemaText, onSchemaText, schemaError }:
  { draft: AgentConfig; onChange: (patch: Partial<AgentConfig>) => void; isNew: boolean; catalog: Catalog; schemaText: string; onSchemaText: (t: string) => void; schemaError: string | null }) {
  const model = catalog.models.find((m) => m.alias === draft.model);
  const modelOptions = [
    { value: "auto", label: "Routed (auto)", description: "The model that workspace routing picks for agents" },
    ...catalog.models.map((m) => ({ value: m.alias, label: m.alias, description: `${m.provider}${m.tools ? "" : ", no tool support"}` })),
    ...(draft.model !== "auto" && !model ? [{ value: draft.model, label: draft.model, description: "Not served by the gateway right now" }] : []),
  ];
  const noTools = lacksToolSupport(draft.model, draft.tools, catalog.models);

  return (
    <div className="flex flex-col gap-5">
      <Heading>Configuration</Heading>
      {isNew && (
        <Field label="Name" required hint="Used in the endpoint path and as the tool name in the Playground. Lowercase letters, digits, dashes and underscores.">
          <Input value={draft.name} onChange={(e) => onChange({ name: e.target.value })} placeholder="support-agent" autoFocus />
        </Field>
      )}
      <Field label="Description" hint="Shown in the agent list and offered to the Playground as the tool description.">
        <Input value={draft.description} onChange={(e) => onChange({ description: e.target.value })} placeholder="What this agent is for" wrapperClassName="w-full" />
      </Field>
      <Field label="Instructions" hint="The system prompt: the agent's role, how it should use its tools and how to answer.">
        <TextArea value={draft.instructions} rows={9} onChange={(e) => onChange({ instructions: e.target.value })} placeholder="You are a data analyst. Use the SQL tools to answer questions about our tables, and show the query you used." />
      </Field>
      <div className="flex flex-col gap-1">
        <span className="font-semibold">Model</span>
        <Select<string> aria-label="Model" value={draft.model} onChange={(m) => onChange({ model: m })} options={modelOptions} className="w-full" />
        <span className="text-[12px] text-[var(--muted)]">
          {draft.model === "auto"
            ? <>Routed models follow <Link href="/ai-gateway/routing" className="text-[var(--link)] hover:underline">Model routing</Link>. Agents with tools need a model that supports tool calls.</>
            : model ? (model.tools ? "This model supports tool calls." : "This model does not support tool calls.") : "This model is not in the gateway catalog."}
        </span>
        {noTools && <span className="flex items-start gap-1 text-[12px] text-[var(--warn)]"><TriangleAlert size={14} className="mt-0.5 shrink-0" />{TOOLS_WARNING}</span>}
      </div>

      <Heading>Tools</Heading>
      <ToolPickers catalog={catalog} tools={draft.tools} onChange={(tools) => onChange({ tools })} />

      <Heading>Output and limits</Heading>
      <div className="flex flex-col gap-1">
        <span className="font-semibold">Output type</span>
        <Select<"text" | "json"> aria-label="Output type" value={draft.output.type} className="w-[200px]"
          onChange={(type) => onChange({ output: { type, schema: type === "json" ? draft.output.schema : null } })}
          options={[{ value: "text", label: "Text" }, { value: "json", label: "JSON" }]} />
      </div>
      {draft.output.type === "json" && (
        <Field label="JSON schema" error={schemaError} hint="The final answer must follow this schema. Leave it empty to accept any JSON object.">
          <TextArea value={schemaText} rows={10} spellCheck={false} invalid={!!schemaError} onChange={(e) => onSchemaText(e.target.value)} className="mono text-[12px]"
            placeholder={'{\n  "type": "object",\n  "properties": { "answer": { "type": "string" } },\n  "required": ["answer"]\n}'} />
        </Field>
      )}
      <Check checked={draft.memory} onChange={(memory) => onChange({ memory })}>
        <span><span className="font-medium">Memory</span><span className="ml-2 text-[var(--muted)]">Keep the conversation history for each conversation</span></span>
      </Check>
      <Check checked={draft.share_groups} onChange={(share_groups) => onChange({ share_groups })}>
        <span><span className="font-medium">Share groups</span><span className="ml-2 text-[var(--muted)]">Tell the model which groups the person running the agent belongs to. Group names go to the model provider</span></span>
      </Check>
      <Field label="Speed" hint="Fast caps the agent at 4 model requests per run and uses the Vyx fast mode route when the workspace has one, otherwise the Agents route.">
        <Select<"balanced" | "fast"> aria-label="Speed" value={draft.speed} className="w-[200px]" onChange={(speed) => onChange({ speed })}
          options={[{ value: "balanced", label: "Balanced" }, { value: "fast", label: "Fast" }]} />
      </Field>
      <div className="flex gap-6">
        <Field label="Max steps" hint="Model requests per run, 1 to 30.">
          <NumberInput label="Max steps" value={draft.max_steps} min={1} max={30} step={1} onChange={(v) => onChange({ max_steps: v ?? draft.max_steps })} />
        </Field>
        <Field label="Temperature" hint="Empty uses the model default.">
          <NumberInput label="Temperature" value={draft.temperature} min={0} max={2} step={0.1} placeholder="Default" onChange={(temperature) => onChange({ temperature })} />
        </Field>
      </div>
    </div>
  );
}
