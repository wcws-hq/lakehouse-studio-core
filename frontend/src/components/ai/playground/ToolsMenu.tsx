// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { ChevronDown, Plus, Wrench, X } from "lucide-react";
import { Button, IconButton, Popover } from "@/components/shell";
import { BUILTIN_GROUP, MAX_TOOLS, toolName, type BuiltinTool, type ToolRef } from "./types";

const FUNCTION_GROUP = "Function definitions";

/** The Tools button: lists the panel's tools by group and opens the Add tools drawer. */
export default function ToolsMenu({ tools, builtins, onRemove, onAdd }: { tools: ToolRef[]; builtins: BuiltinTool[]; onRemove: (name: string) => void; onAdd: () => void }) {
  const [open, setOpen] = useState(false);
  const btn = useRef<HTMLButtonElement>(null);
  const groups = new Map<string, ToolRef[]>();
  for (const t of tools) {
    const g = t.kind === "function" ? FUNCTION_GROUP : builtins.find((b) => b.name === t.name)?.group ?? BUILTIN_GROUP;
    groups.set(g, [...(groups.get(g) ?? []), t]);
  }
  return (
    <>
      <button ref={btn} type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)}
        className="inline-flex h-7 min-w-0 cursor-pointer items-center gap-1 rounded-md border border-[var(--line)] bg-[var(--surface-2)] px-2.5 text-[13px] font-semibold hover:border-[var(--control-border)] hover:bg-[var(--surface-3)]">
        <span className="truncate">Tools{tools.length > 0 && ` (${tools.length})`}</span><ChevronDown size={16} className="shrink-0" />
      </button>
      <Popover anchorRef={btn} open={open} onClose={() => setOpen(false)} ignore={[btn]} label="Tools" role="dialog" className="w-[400px] max-w-[calc(100vw-16px)] p-2">
        <div className="flex flex-col gap-2 p-1">
          <div className="flex items-center gap-4">
            <Button icon={<Plus />} onClick={() => { setOpen(false); onAdd(); }} disabled={tools.length >= MAX_TOOLS}>Add tool</Button>
            <span className="text-[var(--muted)]">You can add up to {MAX_TOOLS} tools</span>
          </div>
          {[...groups].map(([group, items]) => (
            <div key={group} className="flex flex-col gap-1">
              <div className="px-1 pt-1 text-[12px] font-semibold text-[var(--muted)]">{group}</div>
              {items.map((t) => (
                <div key={toolName(t)} className="flex items-center gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-2 py-1.5">
                  <Wrench size={14} className={t.kind === "builtin" ? "shrink-0 text-[var(--accent-2)]" : "shrink-0 text-[var(--accent-3)]"} />
                  <span className="min-w-0 flex-1">
                    <span className="mono block truncate">{toolName(t)}</span>
                    <span className="block text-[12px] text-[var(--muted)]">{t.kind === "builtin" ? "Runs in the workspace" : "You supply the result"}</span>
                  </span>
                  <IconButton size="sm" label={`Remove ${toolName(t)}`} icon={<X />} onClick={() => onRemove(toolName(t))} />
                </div>
              ))}
            </div>
          ))}
        </div>
      </Popover>
    </>
  );
}
