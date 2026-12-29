// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRef, useState } from "react";
import { Download, EllipsisVertical, Plus, Sparkles, Upload } from "lucide-react";
import { ApiError, api } from "@/app/lib";
import { Banner, ConfirmDialog, ErrorBox, useFetch } from "@/components/ml/ui";
import { Button, EmptyState, IconButton, IconTile, Menu, Table, toast } from "@/components/shell";
import { fmtDate } from "@/components/ai/gateway/ui";
import { skillHref, type Skill, type SkillDocument } from "./skills/types";

function download(name: string, doc: unknown) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = `${name}.skill.json`;
  a.click();
  URL.revokeObjectURL(url);
}

export default function SkillsTab() {
  const { data, error, reload } = useFetch<{ items: Skill[] }>("/api/skills");
  const [deleting, setDeleting] = useState<Skill | null>(null);
  const [overwrite, setOverwrite] = useState<SkillDocument | null>(null);
  const file = useRef<HTMLInputElement>(null);

  async function exportSkill(s: Skill) {
    try { download(s.name, await api<unknown>(`/api/skills/${encodeURIComponent(s.name)}/export`)); toast.success(`Exported ${s.name}`); } catch (e) { toast.error(e); }
  }

  /** Posts the document. A 409 means the name is taken, so the caller is asked whether to replace it. */
  async function importDoc(doc: SkillDocument, replace: boolean) {
    let k: Skill;
    try {
      k = await api<Skill>("/api/skills/import", { method: "POST", quiet: true, body: JSON.stringify({ document: doc, overwrite: replace }) });
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && !replace) { setOverwrite(doc); return; }
      throw e;
    }
    toast.success(`Imported ${k.name} as version ${k.version}`);
    reload();
  }

  async function onFile(f: File | undefined) {
    if (!f) return;
    try {
      let doc: SkillDocument;
      try { doc = JSON.parse(await f.text()); } catch { throw new Error(`${f.name} is not valid JSON.`); }
      await importDoc(doc, false);
    } catch (e) { toast.error(e); }
    if (file.current) file.current.value = "";
  }

  return (
    <div>
      <Banner>
        A skill bundles instructions, the tools it may use and an optional Python module. Skills are exposed over this workspace&apos;s MCP server (as tools and prompts) and can be added to agents as tools.
      </Banner>
      <div className="mb-4 flex items-center gap-2">
        <span className="text-[var(--muted)]">Every save creates a new version, and you can restore an older one.</span>
        <input ref={file} type="file" accept="application/json,.json" className="hidden" aria-label="Skill JSON file" onChange={(e) => onFile(e.target.files?.[0])} />
        <Button className="ml-auto" icon={<Upload />} onClick={() => file.current?.click()}>Import JSON</Button>
        <Button variant="primary" icon={<Plus />} href="/ai-gateway/skills/new">Create skill</Button>
      </div>
      {error && <ErrorBox>{error}</ErrorBox>}
      <Table
        rows={data?.items ?? []} rowKey={(s) => s.name} loading={!data && !error}
        columns={[
          { key: "name", header: "Name", width: "20%", cell: (s) => (
            <span className="flex min-w-0 items-center gap-2"><IconTile icon={<Sparkles />} hue="amber" size="sm" /><Link href={skillHref(s.name)} className="truncate font-medium text-[var(--link)] hover:underline">{s.name}</Link></span>
          ) },
          { key: "desc", header: "Description", cell: (s) => <span title={s.description}>{s.description}</span> },
          { key: "version", header: "Version", width: "9%", cell: (s) => `v${s.version}` },
          { key: "tools", header: "Python tools", width: "11%", align: "right", cell: (s) => s.tools.length },
          { key: "updated", header: "Updated", width: "17%", cell: (s) => fmtDate(s.updated_at) },
          { key: "menu", header: <span className="sr-only">Actions</span>, width: "40px", cell: (s) => (
            <Menu align="end" trigger={<IconButton label={`Actions for ${s.name}`} size="sm" icon={<EllipsisVertical />} />} items={[
              { label: "Open", href: skillHref(s.name) },
              { label: "Export", icon: <Download />, onSelect: () => exportSkill(s) },
              { type: "separator" },
              { label: "Delete", danger: true, onSelect: () => setDeleting(s) },
            ]} />
          ) },
        ]}
        empty={<EmptyState art="folder" title="No skills yet"
          description="Create a skill to package instructions and Python tools, or import one from a JSON file."
          action={<Button variant="primary" icon={<Plus />} href="/ai-gateway/skills/new">Create skill</Button>} />}
      />
      {deleting && (
        <ConfirmDialog title="Delete skill" confirmLabel="Delete" onCancel={() => setDeleting(null)}
          message={<>Delete <strong>{deleting.name}</strong> and all of its versions? Agents that use it lose it.</>}
          onConfirm={async () => { await api(`/api/skills/${encodeURIComponent(deleting.name)}`, { method: "DELETE" }); setDeleting(null); toast.success(`Deleted ${deleting.name}`); reload(); }} />
      )}
      {overwrite && (
        <ConfirmDialog title="Skill already exists" confirmLabel="Overwrite" onCancel={() => setOverwrite(null)}
          message={<>A skill named <strong>{overwrite.skill?.name}</strong> already exists. Overwriting saves the imported content as a new version.</>}
          onConfirm={async () => { await importDoc(overwrite, true); setOverwrite(null); }} />
      )}
    </div>
  );
}
