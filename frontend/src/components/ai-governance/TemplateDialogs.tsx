// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { FileUp } from "lucide-react";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { api, ApiError } from "@/app/lib";
import { Btn, ErrorBanner, Modal } from "@/components/admin/ui";
import { Badge, Field, Input, Select, TextArea, toast } from "@/components/shell";
import DiffList from "./DiffList";
import {
  GOV_API, GOV_BASE, MAX_DESCRIPTION_CHARS, MAX_NAME_CHARS, type ImportOut, type TemplateDetail, type TemplateRow,
} from "./types";

const BLANK = "";
const IMPORT_FILE_ACCEPT = ".yaml,.yml,.json,text/yaml,application/json";

/** New template: a name, a description and a starting point (blank, or a copy of any existing template). The template opens in the editor. */
export function NewTemplateDialog({ templates, onClose }: { templates: TemplateRow[]; onClose: () => void }) {
  const router = useRouter();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [base, setBase] = useState(BLANK);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function create() {
    setBusy(true);
    setError(null);
    try {
      const out = await api<TemplateDetail>(`${GOV_API}/templates`, {
        method: "POST", quiet: true, body: JSON.stringify({ name: name.trim(), description: description.trim(), base: base || null }),
      });
      toast.success(`Template ${out.name} created`);
      router.push(`${GOV_BASE}/templates/${out.id}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "The template could not be created.");
      setBusy(false);
    }
  }

  const options = [{ value: BLANK, label: "Blank (every control at its default)" }, ...templates.map((t) => ({ value: t.id, label: t.builtin ? `${t.name} (built-in)` : t.name }))];
  return (
    <Modal title="New template" onClose={onClose} width={520}
      footer={<><Btn onClick={onClose}>Cancel</Btn><Btn variant="primary" loading={busy} disabled={name.trim() === ""} onClick={() => void create()}>Create template</Btn></>}>
      {error && <ErrorBanner>{error}</ErrorBanner>}
      <Field label="Name" required hint="Shown in assignments and in the activity log.">
        <Input value={name} maxLength={MAX_NAME_CHARS} onChange={(e) => setName(e.target.value)} placeholder="For example Finance team" />
      </Field>
      <Field label="Description" hint="What this policy is for. Optional.">
        <TextArea value={description} maxLength={MAX_DESCRIPTION_CHARS} rows={2} onChange={(e) => setDescription(e.target.value)} />
      </Field>
      <div className="flex flex-col gap-1">
        <span className="font-medium">Start from</span>
        <Select aria-label="Start from" value={base} onChange={setBase} options={options} />
        <span className="text-[12px] text-[var(--muted)]">A copy of the current version of that template. You can change every control afterwards.</span>
      </div>
    </Modal>
  );
}

/** Copy a template (a built-in too) into a new custom template at version 1. */
export function CloneDialog({ template, onClose }: { template: TemplateRow; onClose: () => void }) {
  const router = useRouter();
  const [name, setName] = useState(`${template.name} (copy)`);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function clone() {
    setBusy(true);
    setError(null);
    try {
      const out = await api<TemplateDetail>(`${GOV_API}/templates/${encodeURIComponent(template.id)}/clone`, { method: "POST", quiet: true, body: JSON.stringify({ name: name.trim() }) });
      toast.success(`Template ${out.name} created`);
      router.push(`${GOV_BASE}/templates/${out.id}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "The template could not be cloned.");
      setBusy(false);
    }
  }

  return (
    <Modal title={`Clone ${template.name}`} onClose={onClose} width={480}
      footer={<><Btn onClick={onClose}>Cancel</Btn><Btn variant="primary" loading={busy} disabled={name.trim() === ""} onClick={() => void clone()}>Clone</Btn></>}>
      {error && <ErrorBanner>{error}</ErrorBanner>}
      <Field label="Name of the copy" required hint="The copy starts at version 1 with the current controls of this template.">
        <Input value={name} maxLength={MAX_NAME_CHARS} onChange={(e) => setName(e.target.value)} />
      </Field>
    </Modal>
  );
}

const STATUS_COPY: Record<ImportOut["status"], string> = {
  created: "This creates a new template.",
  updated: "This changes the existing template and adds a version.",
  unchanged: "Nothing changes: the document matches the template as it is.",
};

/** Import a template document (YAML or JSON): paste it or pick a file, check it with a dry run that lists the changes, then apply. */
export function ImportDialog({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const router = useRouter();
  const file = useRef<HTMLInputElement>(null);
  const [text, setText] = useState("");
  const [checked, setChecked] = useState<{ text: string; out: ImportOut } | null>(null);
  const [busy, setBusy] = useState<"check" | "apply" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const result = checked && checked.text === text ? checked.out : null;

  async function run(dry: boolean) {
    setBusy(dry ? "check" : "apply");
    setError(null);
    try {
      const out = await api<ImportOut>(`${GOV_API}/templates/import`, { method: "POST", quiet: true, body: JSON.stringify({ text, dry_run: dry }) });
      if (dry) setChecked({ text, out });
      else {
        toast.success(`Template ${out.name} ${out.status === "created" ? "imported" : "updated"}`);
        onDone();
        if (out.template) router.push(`${GOV_BASE}/templates/${out.template.id}`);
        onClose();
      }
    } catch (e) {
      setError(e instanceof ApiError || e instanceof Error ? e.message : "The import failed.");
    }
    setBusy(null);
  }

  async function pick(f: File | undefined) {
    if (!f) return;
    try { setText(await f.text()); setError(null); } catch { setError("The file could not be read."); }
    if (file.current) file.current.value = "";
  }

  return (
    <Modal title="Import template" onClose={onClose} width={680}
      footer={<>
        <Btn onClick={onClose}>Cancel</Btn>
        <Btn loading={busy === "check"} disabled={text.trim() === "" || busy === "apply"} onClick={() => void run(true)}>Check import</Btn>
        <Btn variant="primary" loading={busy === "apply"} disabled={!result || result.status === "unchanged" || busy === "check"} onClick={() => void run(false)}>Apply import</Btn>
      </>}>
      <p className="text-[13px] text-[var(--muted)]">Paste a template document exported from this or another workspace. A template with the same name is updated as a new version; built-in templates are never changed. Check first: nothing is written until you apply.</p>
      <div className="flex items-center gap-2">
        <input ref={file} type="file" accept={IMPORT_FILE_ACCEPT} className="sr-only" aria-label="Choose a template file" tabIndex={-1} onChange={(e) => void pick(e.target.files?.[0])} />
        <Btn icon={<FileUp />} onClick={() => file.current?.click()}>Choose file</Btn>
        <span className="text-[12px] text-[var(--muted)]">YAML or JSON</span>
      </div>
      <Field label="Document">
        <TextArea value={text} rows={10} spellCheck={false} className="mono text-[12px]" placeholder={"name: Finance team\ndescription: ...\npolicy:\n  classification: confidential"}
          onChange={(e) => { setText(e.target.value); setError(null); }} />
      </Field>
      {error && <ErrorBanner>{error}</ErrorBanner>}
      {result && (
        <div role="status" className="space-y-2 rounded-lg border border-[var(--line)] p-3">
          <div className="flex flex-wrap items-center gap-2">
            <b>{result.name}</b>
            <Badge tone={result.status === "unchanged" ? "neutral" : result.status === "created" ? "ok" : "info"}>{result.status === "created" ? "New template" : result.status === "updated" ? `Update to version ${result.version}` : "No change"}</Badge>
          </div>
          <p className="text-[13px] text-[var(--muted)]">{STATUS_COPY[result.status]}{result.status === "created" ? " Changes below are against the default controls." : ""}</p>
          <DiffList changes={result.diff} emptyText="The controls are the same; only the description may differ." />
        </div>
      )}
    </Modal>
  );
}
