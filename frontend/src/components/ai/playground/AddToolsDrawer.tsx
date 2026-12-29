// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { ChevronDown, Search, Wrench, X } from "lucide-react";
import { Button, IconButton, Menu, Tabs, cx } from "@/components/shell";
import { MAX_TOOLS, toolGroup, toolName, type BuiltinTool, type FunctionDef, type ToolRef } from "./types";

export type DrawerTab = "builtin" | "function";

export const EXAMPLE_FUNCTIONS: { label: string; def: FunctionDef }[] = [
  {
    label: "get_distance_between_locations",
    def: {
      name: "get_distance_between_locations",
      description: "Get the distance in miles between two locations",
      parameters: {
        type: "object",
        properties: {
          origin: { type: "string", description: "The starting city and state, for example San Francisco, CA" },
          destination: { type: "string", description: "The destination city and state, for example New York, NY" },
        },
        required: ["origin", "destination"],
      },
    },
  },
  {
    label: "get_current_weather",
    def: {
      name: "get_current_weather",
      description: "Get the current weather in a given location",
      parameters: {
        type: "object",
        properties: {
          location: { type: "string", description: "The city and state, for example San Francisco, CA" },
          unit: { type: "string", enum: ["celsius", "fahrenheit"] },
        },
        required: ["location"],
      },
    },
  },
];

/** Returns the parsed function definition or a message that says what is wrong with the JSON. */
function parseFunction(text: string): { def: FunctionDef } | { error: string } {
  let v: unknown;
  try { v = JSON.parse(text); } catch (e) { return { error: `Not valid JSON: ${(e as Error).message}` }; }
  if (!v || typeof v !== "object" || Array.isArray(v)) return { error: "The definition must be a JSON object." };
  const o = v as Record<string, unknown>;
  if (typeof o.name !== "string" || !/^[a-zA-Z0-9_-]{1,64}$/.test(o.name)) return { error: 'Set "name" to up to 64 letters, digits, underscores or dashes.' };
  if (o.description !== undefined && typeof o.description !== "string") return { error: '"description" must be a string.' };
  const parameters = o.parameters ?? { type: "object", properties: {} };
  if (!parameters || typeof parameters !== "object" || Array.isArray(parameters)) return { error: '"parameters" must be a JSON schema object.' };
  return { def: { name: o.name, description: (o.description as string | undefined) ?? "", parameters: parameters as Record<string, unknown> } };
}

/** Tools grouped by their `group`, in first-seen order, keeping only those that match the search text. */
function groupTools(builtins: BuiltinTool[], query: string): [string, BuiltinTool[]][] {
  const needle = query.trim().toLowerCase();
  const groups = new Map<string, BuiltinTool[]>();
  for (const b of builtins) {
    if (needle && !`${b.name} ${b.description} ${toolGroup(b)}`.toLowerCase().includes(needle)) continue;
    const g = toolGroup(b);
    groups.set(g, [...(groups.get(g) ?? []), b]);
  }
  return [...groups];
}

/** Side drawer for tools: pick workspace tools (built in, MCP, agents, skills), or paste a function definition the model may call. */
export default function AddToolsDrawer({ initialTab, builtins, tools, onSave, onClose }:
  { initialTab: DrawerTab; builtins: BuiltinTool[]; tools: ToolRef[]; onSave: (tools: ToolRef[]) => void; onClose: () => void }) {
  const [tab, setTab] = useState<DrawerTab>(initialTab);
  const [selected, setSelected] = useState<string[]>(() => tools.filter((t) => t.kind === "builtin").map(toolName));
  const [query, setQuery] = useState("");
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const functions = tools.filter((t): t is Extract<ToolRef, { kind: "function" }> => t.kind === "function");
  const lines = useMemo(() => Math.max(text.split("\n").length, 12), [text]);
  const groups = useMemo(() => groupTools(builtins, query), [builtins, query]);

  function toggleGroup(names: string[], all: boolean) {
    setSelected((s) => (all ? s.filter((n) => !names.includes(n)) : [...s, ...names.filter((n) => !s.includes(n))]));
  }

  useEffect(() => {
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [onClose]);

  function save() {
    const next: ToolRef[] = [...selected.map((name) => ({ kind: "builtin", name }) as ToolRef), ...functions];
    if (text.trim()) {
      const parsed = parseFunction(text);
      if ("error" in parsed) { setTab("function"); setError(parsed.error); return; }
      if (next.some((t) => toolName(t) === parsed.def.name)) { setTab("function"); setError(`A tool named ${parsed.def.name} already exists.`); return; }
      next.push({ kind: "function", definition: parsed.def });
    }
    if (next.length > MAX_TOOLS) { setError(`You can add up to ${MAX_TOOLS} tools.`); return; }
    onSave(next);
    onClose();
  }

  if (typeof document === "undefined") return null;
  return createPortal(
    <div className="ls-fade fixed inset-0 z-[70] flex justify-end bg-[var(--overlay)] backdrop-blur-[4px]" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <aside role="dialog" aria-label="Add tools" className="flex h-full w-[940px] max-w-full flex-col gap-4 border-l border-[var(--line-strong)] bg-[var(--bg)] p-4 shadow-[var(--shadow-menu)]">
        <div className="flex items-center justify-between">
          <h2 className="text-[20px] font-semibold leading-8 tracking-[-0.01em]">Add tools</h2>
          <IconButton label="Close" icon={<X />} onClick={onClose} />
        </div>
        <Tabs<DrawerTab> value={tab} onChange={(t) => { setTab(t); setError(null); }} tabs={[{ value: "builtin", label: "Tools" }, { value: "function", label: "Function definition" }]} />
        <div className="min-h-0 flex-1 overflow-auto">
          {tab === "builtin" ? (
            <div className="flex flex-col gap-3">
              <p className="text-[var(--muted)]">These tools run inside Lakehouse Studio: built-in tools read your own tables with the same read-only SQL checks as Vyx, and MCP servers, agents and skills come from the AI Gateway. When the model calls one, the result goes straight back to it.</p>
              <label className="flex h-8 items-center gap-2 rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-3 text-[var(--muted)] transition-[border-color,box-shadow] focus-within:border-[var(--accent)] focus-within:shadow-[0_0_0_3px_var(--ring)] [&_svg]:size-4">
                <Search />
                <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search tools" aria-label="Search tools" className="h-full min-w-0 flex-1 bg-transparent text-[13px] text-[var(--text)] outline-none placeholder:text-[var(--muted)]" />
              </label>
              {groups.length === 0 && <div className="py-6 text-center text-[var(--muted)]">{builtins.length === 0 ? "No tools are available." : "No tools match the search."}</div>}
              {groups.map(([group, items]) => {
                const names = items.map((b) => b.name);
                const count = names.filter((n) => selected.includes(n)).length;
                const all = count === names.length;
                return (
                  <section key={group} className="flex flex-col gap-2">
                    <label className="flex cursor-pointer items-center gap-3 text-[13px] font-semibold">
                      <input type="checkbox" checked={all} ref={(el) => { if (el) el.indeterminate = count > 0 && !all; }} aria-label={`Select all tools in ${group}`}
                        className="size-4 accent-[var(--accent)]" onChange={() => toggleGroup(names, all)} />
                      {group}
                      <span className="font-normal text-[var(--muted)]">{count} of {names.length} selected</span>
                    </label>
                    {items.map((b) => {
                      const on = selected.includes(b.name);
                      return (
                        <label key={b.name} className={cx("flex cursor-pointer items-start gap-3 rounded-lg border p-4 transition-colors", on ? "border-[var(--accent-line)] bg-[var(--accent-bg)]" : "border-[var(--line)] bg-[var(--surface-1)] hover:border-[var(--line-strong)]")}>
                          <input type="checkbox" checked={on} className="mt-0.5 size-4 accent-[var(--accent)]" onChange={() => setSelected((s) => (on ? s.filter((n) => n !== b.name) : [...s, b.name]))} />
                          <span className="min-w-0 flex-1">
                            <span className="flex items-center gap-2 font-semibold"><Wrench size={14} className="text-[var(--accent-2)]" /><span className="mono rounded bg-[var(--tag-bg)] px-1">{b.name}</span></span>
                            <span className="mt-1 block text-[var(--muted)]">{b.description}</span>
                          </span>
                        </label>
                      );
                    })}
                  </section>
                );
              })}
            </div>
          ) : (
            <div className="flex flex-col gap-3">
              <p className="text-[var(--muted)]">
                Specify the function name in the JSON, and the parameters, including their types and descriptions. Use the examples for inspiration. The model can then call
                the function, but Lakehouse Studio does not run it: when the model calls it you type the result and the conversation continues.
              </p>
              <div>
                <Menu align="start" trigger={<Button iconRight={<ChevronDown />}>Examples</Button>}
                  items={EXAMPLE_FUNCTIONS.map((x) => ({ label: x.label, onSelect: () => { setText(JSON.stringify(x.def, null, 2)); setError(null); } }))} />
              </div>
              <div className="flex overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
                <div aria-hidden className="mono select-none whitespace-pre px-3 py-2 text-right text-[12px] leading-[18px] text-[var(--muted)]">{Array.from({ length: lines }, (_, i) => i + 1).join("\n")}</div>
                <textarea aria-label="Function definition" spellCheck={false} value={text} onChange={(e) => { setText(e.target.value); setError(null); }} rows={lines}
                  placeholder={'{\n  "name": "my_function",\n  "description": "What it does",\n  "parameters": { "type": "object", "properties": {} }\n}'}
                  className="mono min-h-[300px] flex-1 resize-none bg-transparent py-2 pr-3 text-[12px] leading-[18px] outline-none placeholder:text-[var(--faint)]" />
              </div>
              {error && <div className="text-[var(--err)]">{error}</div>}
              {functions.length > 0 && <div className="text-[var(--muted)]">Already added: {functions.map((f) => f.definition.name).join(", ")}</div>}
            </div>
          )}
        </div>
        {error && tab === "builtin" && <div className="text-[var(--err)]">{error}</div>}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={save}>Save</Button>
        </div>
      </aside>
    </div>,
    document.body,
  );
}
