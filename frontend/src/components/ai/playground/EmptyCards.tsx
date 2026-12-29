// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { ChevronDown, FileText, MessageSquareText, SquareFunction, Wrench } from "lucide-react";
import { Badge, Button, IconTile, Menu, type Hue } from "@/components/shell";
import { EXAMPLE_FUNCTIONS } from "./AddToolsDrawer";
import type { BuiltinTool, ToolRef } from "./types";

export type Example = { system?: string; prompt: string; tool?: ToolRef };

const DOCUMENT = `A lakehouse keeps all of an organization's data in open file formats on low-cost object storage and layers a table format and a catalog on top. The table layer adds transactions, schema enforcement and time travel, so the same data can serve dashboards, SQL analysts and machine learning jobs without copies. Teams that used to maintain a separate warehouse and data lake can run both workloads on one copy of the data, which removes duplicate pipelines and the delays between them. Governance is handled once, in the catalog, where access rules, lineage and audit logs apply to every engine that reads the tables.`;

const FUNCTION_EXAMPLE = EXAMPLE_FUNCTIONS[0].def;

const EXAMPLES = {
  function: { prompt: "What is the distance in miles between San Francisco and New York?", tool: { kind: "function", definition: FUNCTION_EXAMPLE } } satisfies Example,
  summarize: { system: "You will be provided with a document and asked to summarize it.", prompt: `Summarize this document in two sentences.\n\n${DOCUMENT}` } satisfies Example,
  qa: { system: "You will be provided with a document and asked a question about it.", prompt: `Document:\n${DOCUMENT}\n\nQuestion: Where is governance handled in a lakehouse?` } satisfies Example,
};

function Row({ icon, hue, title, desc, children, extra }: { icon: ReactNode; hue: Hue; title: ReactNode; desc: ReactNode; children?: ReactNode; extra?: ReactNode }) {
  return (
    <div className="flex gap-3">
      <IconTile icon={icon} hue={hue} size="md" className="mt-0.5" />
      <div className="flex min-w-0 flex-1 flex-col gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <div className="min-w-[160px] flex-1"><div className="font-medium leading-5">{title}</div><div className="text-[12px] leading-4 text-[var(--muted)] [overflow-wrap:anywhere]">{desc}</div></div>
          {children}
        </div>
        {extra}
      </div>
    </div>
  );
}

const CARD = "flex flex-col gap-4 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 shadow-[var(--shadow-card)]";
const HEADING = "text-[12px] font-semibold uppercase tracking-wider text-[var(--muted)]";

/** The centered cards of an empty panel: tools that can be added and examples that fill the prompt. */
export default function EmptyCards({ toolsAvailable, builtins, tools, onAddBuiltin, onOpenDrawer, onTry }:
  { toolsAvailable: boolean; builtins: BuiltinTool[]; tools: ToolRef[]; onAddBuiltin: (name: string) => void; onOpenDrawer: () => void; onTry: (e: Example) => void }) {
  const [chosen, setChosen] = useState(0);
  const pick = builtins[chosen] ?? builtins[0];
  const added = tools.some((t) => t.kind === "builtin" && t.name === pick?.name);
  return (
    <div className="mx-auto flex w-full max-w-[920px] flex-col gap-3">
      <div className="mb-1 flex flex-col items-center gap-1 text-center">
        <IconTile icon={<MessageSquareText />} hue="violet" size="lg" glow />
        <h2 className="mt-2 text-[18px] font-semibold tracking-[-0.01em]">What do you want to try?</h2>
        <p className="text-[var(--muted)]">Pick an example below, or type a message to talk to the model.</p>
      </div>
      {toolsAvailable && pick && (
        <div className={CARD}>
          <h3 className={HEADING}>Prototype an agent</h3>
          <Row icon={<Wrench />} hue="violet" title={<>Add a built-in tool from <b>Lakehouse Studio</b></>} desc="Ready to use tools that read your own tables. The model calls them and gets the result back automatically.">
            <Menu align="end" trigger={<Button size="sm" iconRight={<ChevronDown />}>Choose</Button>}
              items={builtins.map((b, i) => ({ label: b.name, onSelect: () => setChosen(i) }))} />
          </Row>
          <div className="-mt-1 ml-11 flex flex-wrap items-center gap-2 rounded-lg border border-[var(--line)] bg-[var(--bg)] p-2.5">
            <span className="min-w-0 flex-1 text-[12px] text-[var(--muted)]">{pick.description}</span>
            <Badge tone="violet" className="mono">{pick.name}</Badge>
            <Button size="sm" disabled={added} aria-label={`Add the built-in tool ${pick.name}`} onClick={() => onAddBuiltin(pick.name)}>{added ? "Added" : "Add"}</Button>
          </div>
          <Row icon={<Wrench />} hue="cyan" title="Add your own tool" desc="Describe a function in JSON. The model can call it, and you type the result it gets back.">
            <Button size="sm" iconRight={<ChevronDown />} onClick={onOpenDrawer}>Add</Button>
          </Row>
        </div>
      )}
      <div className={CARD}>
        <h3 className={HEADING}>Start with an example</h3>
        {toolsAvailable && (
          <Row icon={<SquareFunction />} hue="cyan" title="Function calling" desc={EXAMPLES.function.prompt}
            extra={<div className="flex"><Badge tone="info" className="mono">get_distance_between_locations</Badge></div>}>
            <Button size="sm" aria-label='Try an example with "Function calling"' onClick={() => onTry(EXAMPLES.function)}>Try</Button>
          </Row>
        )}
        <Row icon={<FileText />} hue="blue" title="Summarization" desc="You will be provided with a document and asked to summarize it.">
          <Button size="sm" aria-label='Try an example with "Summarization"' onClick={() => onTry(EXAMPLES.summarize)}>Try</Button>
        </Row>
        <Row icon={<FileText />} hue="emerald" title="Document Q&A" desc="You will be provided with a document and asked a question about it.">
          <Button size="sm" aria-label='Try an example with "Document Q&A"' onClick={() => onTry(EXAMPLES.qa)}>Try</Button>
        </Row>
      </div>
    </div>
  );
}
