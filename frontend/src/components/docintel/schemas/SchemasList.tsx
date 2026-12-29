// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { FileJson, LayoutTemplate, Sparkles } from "lucide-react";
import { Dialog, IconTile, type Hue } from "@/components/shell";
import { LearnMore } from "@/components/help/LearnMore";
import { ConfigList, CreateConfigDialog } from "../ConfigList";
import { blankSchema } from "../starters";
import type { ExtractionSchema } from "../types";
import { ImportJsonSchemaDialog } from "./ImportJsonSchemaDialog";
import { SuggestDialog } from "./SuggestDialog";
import { SCHEMA_TEMPLATES } from "./templates";

type Flow = "choose" | "template" | "import" | "suggest";

const CHOICES: { flow: Exclude<Flow, "choose">; title: string; hint: string; icon: ReactNode; hue: Hue }[] = [
  { flow: "template", title: "Blank or from a template", hint: "Start empty, or from an invoice, receipt, purchase order, contract summary or resume with ready made fields and rules.", icon: <LayoutTemplate />, hue: "blue" },
  { flow: "import", title: "Import a JSON Schema", hint: "Paste a schema or choose a file. Properties, types, enums, patterns and nested objects become fields.", icon: <FileJson />, hue: "emerald" },
  { flow: "suggest", title: "Suggest from a sample document", hint: "A model reads one document and proposes the fields. You choose which to keep.", icon: <Sparkles />, hue: "violet" },
];

/** The ways to start a schema. The first dialog picks one; every path ends in the shared create dialog that names the schema and stores version 1.0.0. */
function CreateSchema({ projectId, onClose, onCreated }: { projectId: string; onClose: () => void; onCreated: (id: string) => void }) {
  const [flow, setFlow] = useState<Flow>("choose");
  const [built, setBuilt] = useState<ExtractionSchema | null>(null);

  if (built) {
    return <CreateConfigDialog kind="schema" projectId={projectId} blank={blankSchema} onClose={onClose} onCreated={onCreated}
      initial={{ body: built, name: built.name.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase()), description: built.description }} />;
  }
  if (flow === "template") return <CreateConfigDialog kind="schema" projectId={projectId} blank={blankSchema} templates={SCHEMA_TEMPLATES} onClose={onClose} onCreated={onCreated} />;
  if (flow === "import") return <ImportJsonSchemaDialog confirmLabel="Continue" onClose={onClose} onImport={(r) => setBuilt(r.schema)} />;
  if (flow === "suggest") return <SuggestDialog projectId={projectId} onClose={onClose} onAccept={setBuilt} />;

  return (
    <Dialog title="New schema" width={540} onClose={onClose} description="A schema lists the fields to extract from a document. Choose how to start.">
      <ul className="flex flex-col gap-2">
        {CHOICES.map((c) => (
          <li key={c.flow}>
            <button type="button" onClick={() => setFlow(c.flow)}
              className="flex w-full cursor-pointer items-start gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 text-left hover:border-[var(--muted)] hover:bg-[var(--hover)]">
              <IconTile icon={c.icon} hue={c.hue} size="md" />
              <span className="min-w-0 flex-1">
                <span className="block font-medium">{c.title}</span>
                <span className="block text-[12px] text-[var(--muted)]">{c.hint}</span>
              </span>
            </button>
          </li>
        ))}
      </ul>
    </Dialog>
  );
}

/** `/docintel/<project>/schemas`: the project's extraction schemas with the richer create flow. */
export function SchemasList() {
  return (
    <div className="flex flex-col gap-3">
      <div className="flex justify-end"><LearnMore doc="docintel" anchor="extraction-schemas">How schemas work</LearnMore></div>
      <ConfigList kind="schema" blank={blankSchema} templates={SCHEMA_TEMPLATES}
        intro="A schema lists the fields to extract from a document, with types, rules and instructions. Start from a template, import a JSON Schema or let a model suggest one from a sample."
        create={({ projectId, onClose, onCreated }) => <CreateSchema projectId={projectId} onClose={onClose} onCreated={onCreated} />} />
    </div>
  );
}
