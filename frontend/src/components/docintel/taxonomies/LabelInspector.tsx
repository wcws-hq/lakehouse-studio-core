// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useId, useState, type ClipboardEvent } from "react";
import { MousePointerClick, Plus, X } from "lucide-react";
import { Button, EmptyState, Field, IconButton, Input, TextArea } from "@/components/shell";
import { CopyId, Notice } from "../ui";
import type { LabelSpec } from "../types";
import { MAX_EXAMPLE_CHARS, MAX_NAME_CHARS, countLeaves } from "./tree";

/** Splits pasted text into one entry per non-empty line. */
function lines(text: string): string[] {
  return text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
}

/** Add box of a list: Enter adds the typed entry, pasting several lines adds one entry per line. */
function AddEntry({ label, placeholder, onAdd, disabled }: { label: string; placeholder: string; onAdd: (values: string[]) => void; disabled: boolean }) {
  const [text, setText] = useState("");
  const commit = () => {
    const v = text.trim();
    if (!v) return;
    onAdd([v]);
    setText("");
  };
  const paste = (e: ClipboardEvent<HTMLInputElement>) => {
    const pasted = lines(e.clipboardData.getData("text"));
    if (pasted.length < 2) return;
    e.preventDefault();
    onAdd(pasted);
  };
  return (
    <div className="flex items-center gap-2">
      <Input value={text} onChange={(e) => setText(e.target.value)} placeholder={placeholder} aria-label={label} disabled={disabled} wrapperClassName="min-w-0 flex-1" maxLength={MAX_EXAMPLE_CHARS}
        onPaste={paste} onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); commit(); } }} />
      <Button icon={<Plus />} disabled={disabled || !text.trim()} onClick={commit}>Add</Button>
    </div>
  );
}

/**
 * The right-hand side of the label editor: everything the model reads about one label. The description is prompt text, the examples are
 * what the language model sees as few-shot samples and what the embedding engine compares against, aliases are other names that map to this label.
 */
export function LabelInspector({ node, fullPath, issues, readOnly, onRename, onPatch }: {
  node: LabelSpec | null;
  fullPath: string;
  issues: string[];
  readOnly: boolean;
  onRename: (name: string) => void;
  onPatch: (patch: Partial<LabelSpec>) => void;
}) {
  const id = useId();
  if (!node) {
    return <EmptyState compact icon={<MousePointerClick />} title="Select a label" description="Pick a label in the tree to edit its description, examples and aliases." />;
  }
  const isGroup = node.children.length > 0;
  const unusedExtras = isGroup && (node.examples.length > 0 || node.aliases.length > 0);
  return (
    <div className="flex flex-col gap-4">
      <div className="min-w-0">
        <div className="text-[12px] text-[var(--muted)]">{isGroup ? "Group" : "Label"} path in results and training data</div>
        <CopyId value={fullPath} label="label path" />
      </div>
      {issues.length > 0 && <Notice tone="err"><ul className="list-disc pl-4">{issues.map((m) => <li key={m}>{m}</li>)}</ul></Notice>}
      <Field label="Name" hint="Renaming changes the path of this label, so reviewed examples stored under the old path are no longer used for training.">
        <Input value={node.name} onChange={(e) => onRename(e.target.value)} disabled={readOnly} invalid={issues.length > 0 && !node.name.trim()} maxLength={MAX_NAME_CHARS} />
      </Field>
      <Field label="Description" hint={isGroup ? "Added as context to every label below this group." : "Prompt text: the model reads it to tell this label from the others. Say what belongs here and what does not."}>
        <TextArea value={node.description} onChange={(e) => onPatch({ description: e.target.value })} rows={4} disabled={readOnly} maxLength={2000} />
      </Field>
      {isGroup && (
        <Notice tone="info">
          This label groups {countLeaves(node)} {countLeaves(node) === 1 ? "label" : "labels"} below it. Only labels without sub-labels are assigned to documents, so a group has no examples or aliases of its own.
        </Notice>
      )}
      {(!isGroup || unusedExtras) && (
        <>
          {unusedExtras && <Notice tone="warn">The examples and aliases below are not used while this label has sub-labels. Move them to a sub-label or remove them.</Notice>}
          <section aria-labelledby={`${id}-examples`} className="flex flex-col gap-2">
            <div>
              <h3 id={`${id}-examples`} className="font-medium">Examples <span className="font-normal text-[var(--muted)]">({node.examples.length})</span></h3>
              <p className="text-[12px] text-[var(--muted)]">Short, typical excerpts. Up to {MAX_EXAMPLE_CHARS} characters each; paste several lines to add one example per line.</p>
            </div>
            {node.examples.length === 0 && <p className="text-[12px] text-[var(--faint)]">No examples yet. Without them the model relies on the description alone.</p>}
            <ul className="flex flex-col gap-1.5">
              {node.examples.map((ex, i) => (
                <li key={i} className="flex items-start gap-1.5">
                  <TextArea value={ex} rows={Math.min(4, Math.max(2, Math.ceil(ex.length / 48)))} aria-label={`Example ${i + 1}`} disabled={readOnly} maxLength={MAX_EXAMPLE_CHARS}
                    invalid={ex.length > MAX_EXAMPLE_CHARS || !ex.trim()} onChange={(e) => onPatch({ examples: node.examples.map((x, k) => (k === i ? e.target.value : x)) })} />
                  <IconButton label={`Remove example ${i + 1}`} icon={<X />} size="sm" disabled={readOnly} className="mt-1" onClick={() => onPatch({ examples: node.examples.filter((_, k) => k !== i) })} />
                </li>
              ))}
            </ul>
            <AddEntry label="New example" placeholder="Type an example and press Enter" disabled={readOnly} onAdd={(v) => onPatch({ examples: [...node.examples, ...v] })} />
          </section>
          <section aria-labelledby={`${id}-aliases`} className="flex flex-col gap-2">
            <div>
              <h3 id={`${id}-aliases`} className="font-medium">Aliases <span className="font-normal text-[var(--muted)]">({node.aliases.length})</span></h3>
              <p className="text-[12px] text-[var(--muted)]">Other names for this label. When a model answers with an alias it is mapped back to this label. Each alias may belong to one label only.</p>
            </div>
            {node.aliases.length > 0 && (
              <ul className="flex flex-wrap gap-1.5">
                {node.aliases.map((a, i) => (
                  <li key={`${a}-${i}`} className="inline-flex h-6 items-center gap-1 rounded-full border border-[var(--control-border)] bg-[var(--surface-2)] pl-2.5 pr-1 text-[12px]">
                    {a}
                    <button type="button" aria-label={`Remove alias ${a}`} disabled={readOnly} onClick={() => onPatch({ aliases: node.aliases.filter((_, k) => k !== i) })}
                      className="flex size-4 cursor-pointer items-center justify-center rounded-full text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)] disabled:cursor-not-allowed disabled:opacity-50"><X size={12} /></button>
                  </li>
                ))}
              </ul>
            )}
            <AddEntry label="New alias" placeholder="Type an alias and press Enter" disabled={readOnly} onAdd={(v) => onPatch({ aliases: [...node.aliases, ...v.filter((x) => !node.aliases.includes(x))] })} />
          </section>
        </>
      )}
    </div>
  );
}
