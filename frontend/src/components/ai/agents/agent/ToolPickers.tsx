// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { ReactNode } from "react";
import Link from "next/link";
import { Badge, Select, cx } from "@/components/shell";
import { Check, PickList } from "../../gateway/ui";
import { missingRefs } from "./config";
import type { AgentTools, Catalog, McpToolRef, SkillRef } from "./types";

function Section({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-2">
      <div>
        <div className="font-semibold">{title}</div>
        {hint && <div className="text-[12px] text-[var(--muted)]">{hint}</div>}
      </div>
      {children}
    </div>
  );
}

const NOT_AVAILABLE = "No longer available";

function McpPicker({ catalog, value, missing, onChange }: { catalog: Catalog["mcp"]; value: McpToolRef[]; missing: string[]; onChange: (v: McpToolRef[]) => void }) {
  if (catalog.length === 0 && missing.length === 0) {
    return <div className="text-[var(--muted)]">No MCP servers are registered. Add one in the <Link href="/ai-gateway?tab=mcps" className="text-[var(--link)] hover:underline">MCP servers</Link> tab.</div>;
  }
  const set = (id: string, next: McpToolRef | null) => onChange(next ? (value.some((m) => m.server_id === id) ? value.map((m) => (m.server_id === id ? next : m)) : [...value, next]) : value.filter((m) => m.server_id !== id));
  return (
    <div className="flex flex-col gap-2">
      {catalog.map((s) => {
        const ref = value.find((m) => m.server_id === s.server_id);
        const names = s.tools.map((t) => t.name);
        const chosen = ref?.tools ?? names;
        return (
          <div key={s.server_id} className={cx("rounded border p-3", ref ? "border-[var(--accent)]" : "border-[var(--divider)]")}>
            <div className="flex items-center gap-2">
              <Check checked={!!ref} disabled={!s.enabled && !ref} onChange={(on) => set(s.server_id, on ? { server_id: s.server_id, tools: null } : null)}>
                <span className="font-medium">{s.server}</span>
              </Check>
              {!s.enabled && <Badge tone="warn">Disabled</Badge>}
              <span className="ml-auto text-[12px] text-[var(--muted)]">{s.tools.length} tool{s.tools.length === 1 ? "" : "s"} allowed</span>
            </div>
            {ref && (
              <div className="mt-2 flex flex-col gap-2 pl-6">
                {s.tools.length === 0 ? <div className="text-[12px] text-[var(--muted)]">This server has no allowed tools. Allow some in the MCP servers tab.</div> : (
                  <>
                    <Check checked={ref.tools === null} onChange={(all) => set(s.server_id, { server_id: s.server_id, tools: all ? null : names })}>All allowed tools, including ones added later</Check>
                    {ref.tools !== null && (
                      <div className="flex max-h-44 flex-col gap-1 overflow-auto">
                        {s.tools.map((t) => (
                          <Check key={t.name} checked={chosen.includes(t.name)}
                            onChange={(on) => set(s.server_id, { server_id: s.server_id, tools: on ? [...chosen, t.name] : chosen.filter((n) => n !== t.name) })}>
                            <span className="mono text-[12px]">{t.name}</span>
                            {t.description && <span className="ml-2 truncate text-[12px] text-[var(--muted)]">{t.description}</span>}
                          </Check>
                        ))}
                      </div>
                    )}
                    {ref.tools !== null && ref.tools.length === 0 && <div className="text-[12px] text-[var(--warn)]">No tool is selected, so the agent gets nothing from this server.</div>}
                  </>
                )}
              </div>
            )}
          </div>
        );
      })}
      {missing.map((id) => (
        <div key={id} className="flex items-center gap-2 rounded border border-[var(--warn)] p-3">
          <Check checked onChange={() => set(id, null)}><span className="mono text-[12px]">{id}</span></Check>
          <Badge tone="warn">{NOT_AVAILABLE}</Badge>
        </div>
      ))}
    </div>
  );
}

function SkillsPicker({ catalog, value, missing, onChange }: { catalog: Catalog["skills"]; value: SkillRef[]; missing: string[]; onChange: (v: SkillRef[]) => void }) {
  if (catalog.length === 0 && missing.length === 0) {
    return <div className="text-[var(--muted)]">No skills exist yet. Create one in the <Link href="/ai-gateway?tab=skills" className="text-[var(--link)] hover:underline">Skills</Link> tab.</div>;
  }
  const set = (name: string, next: SkillRef | null) => onChange(next ? (value.some((s) => s.name === name) ? value.map((s) => (s.name === name ? next : s)) : [...value, next]) : value.filter((s) => s.name !== name));
  return (
    <div className="flex flex-col gap-2">
      {catalog.map((k) => {
        const ref = value.find((s) => s.name === k.name);
        const versions = Array.from({ length: k.version }, (_, i) => k.version - i);
        return (
          <div key={k.name} className={cx("flex items-start gap-2 rounded border p-3", ref ? "border-[var(--accent)]" : "border-[var(--divider)]")}>
            <div className="min-w-0 flex-1">
              <Check checked={!!ref} onChange={(on) => set(k.name, on ? { name: k.name, version: null } : null)}><span className="font-medium">{k.name}</span></Check>
              <div className="pl-6 text-[12px] text-[var(--muted)]">
                {k.description || "No description"}{k.tools.length > 0 && <> · tools: <span className="mono">{k.tools.join(", ")}</span></>}
              </div>
            </div>
            {ref && (
              <Select<string> aria-label={`Version of ${k.name}`} value={ref.version === null ? "latest" : String(ref.version)} className="w-[150px] min-w-0"
                onChange={(v) => set(k.name, { name: k.name, version: v === "latest" ? null : Number(v) })}
                options={[{ value: "latest", label: `Latest (v${k.version})` }, ...versions.map((v) => ({ value: String(v), label: `Pinned to v${v}` }))]} />
            )}
          </div>
        );
      })}
      {missing.map((name) => (
        <div key={name} className="flex items-center gap-2 rounded border border-[var(--warn)] p-3">
          <Check checked onChange={() => set(name, null)}><span className="mono text-[12px]">{name}</span></Check>
          <Badge tone="warn">{NOT_AVAILABLE}</Badge>
        </div>
      ))}
    </div>
  );
}

/** Pickers for every tool source an agent can use, fed by the catalog. Entries a saved config points at that no longer exist stay visible so they can be removed. */
export default function ToolPickers({ catalog, tools, onChange }: { catalog: Catalog; tools: AgentTools; onChange: (t: AgentTools) => void }) {
  const missing = missingRefs(tools, catalog);
  const engines = catalog.sql.engines;
  return (
    <div className="flex flex-col gap-5">
      <Section title="SQL" hint="Read-only tools: run_sql, list_tables and describe_table. Writes are rejected.">
        <div className="flex items-center gap-3">
          <Check checked={!!tools.sql} onChange={(on) => onChange({ ...tools, sql: on ? { engine: catalog.sql.default_engine } : null })}>Let the agent query data</Check>
          {tools.sql && (
            <Select<string> aria-label="SQL engine" value={tools.sql.engine} onChange={(engine) => onChange({ ...tools, sql: { engine } })} className="w-[200px]"
              options={(engines.includes(tools.sql.engine) ? engines : [...engines, tools.sql.engine]).map((e) => ({ value: e, label: e }))} />
          )}
        </div>
      </Section>
      <Section title="MCP servers" hint="Choose a server, then all its allowed tools or only some of them.">
        <McpPicker catalog={catalog.mcp} value={tools.mcp} missing={missing.mcp} onChange={(mcp) => onChange({ ...tools, mcp })} />
      </Section>
      <Section title="Vyx spaces" hint="The agent asks the space a question in plain language and gets the answer back.">
        <PickList placeholder="Search Vyx spaces" selected={tools.vyx} onChange={(vyx) => onChange({ ...tools, vyx })}
          items={[...catalog.vyx.map((g) => ({ id: g.id, label: g.name, sub: g.description })), ...missing.vyx.map((id) => ({ id, label: id, sub: NOT_AVAILABLE }))]} />
      </Section>
      <Section title="AI Search indexes" hint="Vector indexes the agent can search.">
        <PickList placeholder="Search indexes" selected={tools.vector} onChange={(vector) => onChange({ ...tools, vector })}
          items={[...catalog.vector.map((v) => ({ id: v.name, label: v.name, sub: `${v.status}, ${v.row_count.toLocaleString("en-US")} rows` })), ...missing.vector.map((id) => ({ id, label: id, sub: NOT_AVAILABLE }))]} />
      </Section>
      <Section title="Skills" hint="Reusable instructions and Python tools. Pin a version to keep the agent stable while the skill changes.">
        <SkillsPicker catalog={catalog.skills} value={tools.skills} missing={missing.skills} onChange={(skills) => onChange({ ...tools, skills })} />
      </Section>
    </div>
  );
}
