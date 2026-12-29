// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import dynamic from "next/dynamic";
import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { Code, FileText, Play, Save, Sparkles, Wrench } from "lucide-react";
import { api } from "@/app/lib";
import { Banner, ErrorBox, Field, useFetch } from "@/components/ml/ui";
import { Button, Input, Page, PageHeader, TextArea, toast } from "@/components/shell";
import { Card, PageSkeleton } from "@/components/ai/gateway/ui";
import ToolCallDialog from "../mcp/ToolCallDialog";
import ToolPicker from "./ToolPicker";
import VersionsPanel from "./VersionsPanel";
import { SKILL_NAME, skillHref, type Catalog, type Skill, type SkillCallResult, type SkillTool } from "./types";

// Monaco needs the browser, so it loads on demand. The same Python-capable editor the Apps source tab uses.
const CodeEditor = dynamic(() => import("@/components/apps/CodeEditor"), {
  ssr: false,
  loading: () => <div className="grid h-full place-items-center text-[var(--muted)]">Loading editor...</div>,
});

const EXAMPLE = `def word_count(text: str) -> int:
    """Count the words in a piece of text."""
    return len(text.split())
`;

const sameSet = (a: string[], b: string[]) => a.length === b.length && a.every((x) => b.includes(x));

function ParamSummary({ schema }: { schema: Record<string, unknown> }) {
  const props = Object.entries((schema as { properties?: Record<string, { type?: string }> }).properties ?? {});
  if (!props.length) return <span className="text-[var(--muted)]">No arguments</span>;
  return <span className="mono text-[12px]">{props.map(([k, v]) => `${k}: ${v.type ?? "any"}`).join(", ")}</span>;
}

function SkillForm({ skill, catalog, onSaved }: {
  skill: Skill | null;
  catalog: { data: Catalog | null; loading: boolean; error: string | null };
  onSaved: (s: Skill) => void;
}) {
  const router = useRouter();
  const [name, setName] = useState("");
  const [description, setDescription] = useState(skill?.description ?? "");
  const [instructions, setInstructions] = useState(skill?.instructions ?? "");
  const [allowed, setAllowed] = useState<string[]>(skill?.allowed_tools ?? []);
  const [code, setCode] = useState(skill?.python_code ?? "");
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState<SkillTool | null>(null);

  const dirty = !skill || description !== skill.description || instructions !== skill.instructions || !sameSet(allowed, skill.allowed_tools) || code !== (skill.python_code ?? "");
  const nameOk = !!skill || SKILL_NAME.test(name);
  const hidden = !!skill?.code_hidden;
  const valid = nameOk && !hidden && !!description.trim() && !!instructions.trim();

  async function save() {
    if (busy || !valid || !dirty) return;
    setBusy(true);
    const body = { description: description.trim(), instructions, allowed_tools: allowed, python_code: code.trim() ? code : null };
    try {
      if (skill) {
        const s = await api<Skill>(`/api/skills/${encodeURIComponent(skill.name)}`, { method: "PUT", body: JSON.stringify(body) });
        toast.success(`Saved version ${s.version}`);
        onSaved(s);
      } else {
        const k = await api<Skill>("/api/skills", { method: "POST", body: JSON.stringify({ name, ...body }) });
        toast.success(`Created ${k.name}`);
        router.replace(skillHref(k.name));
      }
    } catch (e) { toast.error(e); setBusy(false); }
  }

  return (
    <>
      <PageHeader
        breadcrumb={[{ label: "AI Gateway", href: "/ai-gateway" }, { label: "Skills", href: "/ai-gateway?tab=skills" }, { label: skill?.name ?? "New skill" }]}
        icon={<Sparkles />} iconHue="amber"
        title={skill?.name ?? "New skill"}
        description={skill ? `Version ${skill.version}, updated by ${skill.updated_by}` : "A skill bundles instructions, the tools it may use and an optional Python module."}
        actions={<Button variant="primary" icon={<Save />} disabled={!valid || !dirty} loading={busy} onClick={save}>{skill ? "Save new version" : "Create skill"}</Button>} />

      <div className={skill ? "grid grid-cols-[minmax(0,1fr)_300px] items-start gap-4" : "max-w-[900px]"}>
        <div className="min-w-0 space-y-4">
          <Banner>
            Skills are exposed over this workspace&apos;s MCP server (as tools and prompts) and can be added to agents as tools. Saving creates a new version.
          </Banner>

          {hidden && <Banner>Only the skill&apos;s creator or an admin can change this skill or read its Python code. You can still see its tools below.</Banner>}
          <Card title="Details" icon={<FileText />} hue="blue">
            <div className="space-y-4">
              {!skill && (
                <Field label="Name" hint="Lowercase letters, digits, dashes and underscores, 2 to 63 characters. It cannot be changed later.">
                  <Input value={name} onChange={(e) => setName(e.target.value.trim())} invalid={!!name && !nameOk} placeholder="sales-analyst" wrapperClassName="w-full max-w-[420px]" className="mono" />
                </Field>
              )}
              <Field label="Description" hint="What the skill does and when to use it. Agents and MCP clients read this.">
                <Input value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Answer revenue questions from the sales tables" wrapperClassName="w-full" />
              </Field>
              <Field label="Instructions" hint="Plain text guidance the model follows when it uses this skill.">
                <TextArea value={instructions} onChange={(e) => setInstructions(e.target.value)} rows={10} placeholder="Step by step guidance for the model" />
              </Field>
            </div>
          </Card>

          <Card title="Allowed tools" icon={<Wrench />} hue="emerald" hint="Tools this skill may call besides its own Python functions.">
            <ToolPicker catalog={catalog.data} loading={catalog.loading} error={catalog.error} value={allowed} onChange={setAllowed} />
          </Card>

          <Card title="Python tools" icon={<Code />} hue="amber" actions={!code.trim() ? <Button size="sm" onClick={() => setCode(EXAMPLE)}>Insert example</Button> : undefined}
            hint="Every public top-level function with type hints and a docstring becomes a tool.">
            <div className="mb-3 text-[12px] text-[var(--muted)]">
              Functions whose name starts with an underscore stay private.
              Python tools run in a restricted subprocess: imports come from an allow-list, file and network access are blocked where the OS allows it, and a call is stopped after 15 seconds.
              This is a guard rail, not a hard sandbox, so only run code you trust.
            </div>
            {hidden ? (
              <div className="rounded-lg border border-[var(--line)] p-3 text-[var(--muted)]">The Python code is hidden from you.</div>
            ) : (
              <div className="h-[380px] overflow-hidden rounded-lg border border-[var(--line)]">
                <CodeEditor path="skill_module.py" value={code} onChange={setCode} onSave={save} />
              </div>
            )}
          </Card>

          {skill ? (
            <Card title="Tools in the saved module" icon={<Play />} hue="cyan">
              {skill.tools_error && <div className="mb-2"><ErrorBox><span className="whitespace-pre-wrap break-words">{skill.tools_error}</span></ErrorBox></div>}
              {skill.tools.length === 0 && !skill.tools_error && <div className="text-[var(--muted)]">{skill.python_code || hidden ? "The module defines no public functions." : "This skill has no Python module."}</div>}
              {skill.tools.length > 0 && (
                <ul className="divide-y divide-[var(--divider)] rounded-lg border border-[var(--line)] bg-[var(--surface-2)]">
                  {skill.tools.map((t) => (
                    <li key={t.name} className="flex items-center gap-3 px-3 py-2">
                      <div className="min-w-0 flex-1">
                        <div className="mono text-[12px] font-semibold">{t.name}</div>
                        {t.description && <div className="truncate text-[12px] text-[var(--muted)]" title={t.description}>{t.description}</div>}
                        <ParamSummary schema={t.input_schema} />
                      </div>
                      <Button size="sm" icon={<Play />} onClick={() => setTesting(t)}>Test</Button>
                    </li>
                  ))}
                </ul>
              )}
              {dirty && skill.tools.length > 0 && <div className="mt-1 text-[12px] text-[var(--muted)]">Test calls run the saved version (v{skill.version}), not your unsaved edits.</div>}
            </Card>
          ) : <div className="text-[12px] text-[var(--muted)]">Tools found in the module are listed here after you create the skill.</div>}
        </div>
        {skill && <VersionsPanel key={skill.version} name={skill.name} current={skill.version} onRestored={onSaved} />}
      </div>

      {skill && testing && (
        <ToolCallDialog title={`Test ${testing.name}`} description={testing.description || undefined} schema={testing.input_schema} onClose={() => setTesting(null)}
          run={async (args) => {
            const r = await api<SkillCallResult>(`/api/skills/${encodeURIComponent(skill.name)}/tools/${encodeURIComponent(testing.name)}/call`, { method: "POST", quiet: true, body: JSON.stringify({ arguments: args }) });
            return { ok: r.ok, error: r.error, duration_ms: r.duration_ms, sections: [{ label: "Result", value: r.result }, { label: "Output (stdout)", value: r.stdout }] };
          }} />
      )}
    </>
  );
}

export default function SkillEditor({ name }: { name?: string }) {
  const catalog = useFetch<Catalog>("/api/agents/catalog");
  const [skill, setSkill] = useState<Skill | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    if (!name) return;
    let alive = true;
    api<Skill>(`/api/skills/${encodeURIComponent(name)}`).then((s) => { if (alive) setSkill(s); }).catch((e: Error) => { if (alive) setLoadError(e.message); });
    return () => { alive = false; };
  }, [name]);

  const crumbs = [{ label: "AI Gateway", href: "/ai-gateway" }, { label: "Skills", href: "/ai-gateway?tab=skills" }, { label: name ?? "New skill" }];
  const picker = { data: catalog.data, loading: !catalog.data && !catalog.error, error: catalog.error };

  if (name && loadError) return <Page><PageHeader breadcrumb={crumbs} icon={<Sparkles />} iconHue="amber" title={name} /><ErrorBox>{loadError}</ErrorBox></Page>;
  if (name && !skill) return <Page><PageHeader breadcrumb={crumbs} icon={<Sparkles />} iconHue="amber" title={name} /><PageSkeleton /></Page>;

  return (
    <Page>
      <SkillForm key={skill?.version ?? "new"} skill={skill} catalog={picker} onSaved={setSkill} />
    </Page>
  );
}
