// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Plus, Trash2 } from "lucide-react";
import { Button, toast } from "@/components/shell";
import { CodeView } from "@/components/git/Monaco";
import type { Facts } from "../types";

/** The samples a JSON text holds: one facts object or an array of them. `error` says what is wrong with the text. */
export function parseFacts(text: string): { samples: Record<string, unknown>[]; error: string | null } {
  if (text.trim() === "") return { samples: [], error: null };
  try {
    const value: unknown = JSON.parse(text);
    const list = Array.isArray(value) ? value : [value];
    if (!list.every((x) => x !== null && typeof x === "object" && !Array.isArray(x))) return { samples: [], error: "Every sample must be a JSON object of facts." };
    return { samples: list as Record<string, unknown>[], error: null };
  } catch (e) {
    return { samples: [], error: (e as Error).message };
  }
}

/** A JSON editor for hand written facts: what a document's classification and extraction would hand to the policy. */
export function FactsSamples({ text, onChange, template, modelKey, parseError }: { text: string; onChange: (next: string) => void; template: Facts; modelKey: string; parseError: string | null }) {
  const add = () => {
    const parsed = parseFacts(text);
    if (parsed.error) { toast.error("Fix the JSON before adding a sample", { description: parsed.error }); return; }
    onChange(JSON.stringify([...parsed.samples, template], null, 2));
  };
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" icon={<Plus />} onClick={add}>Add a sample from the template</Button>
        <Button size="sm" variant="ghost" icon={<Trash2 />} disabled={text.trim() === ""} onClick={() => onChange("")}>Clear</Button>
        <span className="text-[12px] text-[var(--muted)]">One object of facts, or a list of them. Fields you leave out count as empty.</span>
      </div>
      <div className="h-[240px] overflow-hidden rounded-lg border border-[var(--line)]" role="group" aria-label="Facts samples as JSON">
        <CodeView path="facts.json" modelKey={modelKey} value={text} language="json" onChange={onChange} />
      </div>
      {parseError && <p role="alert" className="text-[12px] text-[var(--err)]">{parseError}</p>}
    </div>
  );
}
