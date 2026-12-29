// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Cpu, Database, FileSearch, Gauge, Lock, Plus, RotateCcw, Save, ShieldCheck, Sliders, Trash2 } from "lucide-react";
import { Button, Field, Input, Select, TextArea, toast } from "@/components/shell";
import { Toggle } from "@/components/admin/ui";
import { useWorkspaceSettings } from "@/components/admin/useWorkspaceSettings";
import { LearnMore } from "@/components/help/LearnMore";
import { send, useDocAccess, useFetch } from "../api";
import { useProjectCtx } from "../ProjectShell";
import { Card, LoadError, Notice, PaneSkeleton, fmtBytes, fmtNum } from "../ui";
import type { ClassifyOptions, ConfigRef, DocMeta, ExtractOptions, Page, ParseOptions, ProjectRecord, ProjectSettings, ProjectStats, QueueRecord } from "../types";
import { DeleteProjectDialog } from "../projects/DeleteProjectDialog";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { RetentionSection } from "./RetentionSection";
import { WatchersSection } from "./WatchersSection";
import { ConfigRefPicker } from "../ConfigRefPicker";
import { SettingRow } from "./parts";

const STRATEGIES = [
  { value: "auto", label: "Automatic" }, { value: "fast", label: "Fast (text layer only)" }, { value: "layout", label: "Layout analysis" }, { value: "ocr", label: "OCR every page" },
];
const ENGINES = [{ value: "auto", label: "Automatic" }, { value: "rules", label: "Rules only" }, { value: "llm", label: "Model only" }, { value: "hybrid", label: "Rules and model" }];
const SECOND_PASS = [{ value: "off", label: "Off" }, { value: "auto", label: "When unsure" }, { value: "always", label: "Always" }];
const ENCRYPT = [{ value: "workspace", label: "Workspace setting" }, { value: "on", label: "Always encrypt" }, { value: "off", label: "Never encrypt" }];

type ClassRow = { key: number; label: string; ref: ConfigRef | null };
const toRows = (m: Record<string, ConfigRef>): ClassRow[] => Object.entries(m).map(([label, ref], key) => ({ key, label, ref }));
const fromRows = (rows: ClassRow[]): Record<string, ConfigRef> => Object.fromEntries(rows.filter((r) => r.label.trim() && r.ref?.id).map((r) => [r.label.trim(), r.ref as ConfigRef]));

const numOrNull = (v: string): number | null => (v.trim() === "" || Number.isNaN(Number(v)) ? null : Number(v));

/** The Settings tab: defaults, how documents are read, privacy and the external-model gate, limits, retention, quotas, folder watchers and the danger zone. */
export function ProjectSettingsPage() {
  const { project, reload } = useProjectCtx();
  const router = useRouter();
  const access = useDocAccess();
  const meta = useFetch<DocMeta>("/api/docintel/meta");
  const queues = useFetch<Page<QueueRecord>>(`/api/docintel/queues?project_id=${encodeURIComponent(project.id)}`);
  const stats = useFetch<ProjectStats>(`/api/docintel/stats?project_id=${encodeURIComponent(project.id)}&days=1`);
  const workspace = useWorkspaceSettings();
  const isAdmin = !!access?.admin;

  const [name, setName] = useState(project.name);
  const [description, setDescription] = useState(project.description);
  const [settings, setSettings] = useState<ProjectSettings>(project.settings);
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState<ProjectRecord | null>(null);
  const [sharing, setSharing] = useState(false);
  const [languages, setLanguages] = useState(project.settings.languages.join(", "));
  const [classRows, setClassRows] = useState<ClassRow[]>(() => toRows(project.settings.label_schemas));
  const effective: ProjectSettings = useMemo(() => ({ ...settings, languages: languages.split(",").map((l) => l.trim()).filter(Boolean), label_schemas: fromRows(classRows) }), [settings, languages, classRows]);

  const dirty = name !== project.name || description !== project.description || JSON.stringify(effective) !== JSON.stringify(project.settings);
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const readOnly = !access?.manage;
  const set = <K extends keyof ProjectSettings>(key: K, value: ProjectSettings[K]) => setSettings((s) => ({ ...s, [key]: value }));
  const setParse = (patch: Partial<ParseOptions>) => setSettings((s) => ({ ...s, parse: { ...s.parse, ...patch } }));
  const setExtract = (patch: Partial<ExtractOptions>) => setSettings((s) => ({ ...s, extract: { ...s.extract, ...patch } }));
  const setClassify = (patch: Partial<ClassifyOptions>) => setSettings((s) => ({ ...s, classify: { ...s.classify, ...patch } }));
  const patchRow = (key: number, patch: Partial<ClassRow>) => setClassRows((rows) => rows.map((r) => (r.key === key ? { ...r, ...patch } : r)));

  const ocrOptions = useMemo(() => [{ value: "auto", label: "Automatic" }, ...(meta.data?.engines.ocr ?? []).map((o) => ({ value: o.id, label: o.available === false ? `${o.label} (not installed)` : o.label }))], [meta.data]);
  const queueOptions = useMemo(() => [{ value: "", label: "None" }, ...(queues.data?.items ?? []).map((q) => ({ value: q.id, label: q.name }))], [queues.data]);

  async function save() {
    setSaving(true);
    try {
      const saved = await send<ProjectRecord>("PUT", `/api/docintel/projects/${encodeURIComponent(project.id)}`, { name: name.trim(), description, settings: effective });
      toast.success("Project settings saved");
      setName(saved.name);
      setDescription(saved.description);
      setSettings(saved.settings);
      setLanguages(saved.settings.languages.join(", "));
      setClassRows(toRows(saved.settings.label_schemas));
      reload();
    } catch { /* the toast already says why */ } finally { setSaving(false); }
  }
  function discard() {
    setName(project.name);
    setDescription(project.description);
    setSettings(project.settings);
    setLanguages(project.settings.languages.join(", "));
    setClassRows(toRows(project.settings.label_schemas));
  }

  const limits = meta.data?.limits;
  const external = meta.data?.models.allow_external ?? false;
  const quota = stats.data?.quota;

  return (
    <div className="flex flex-col gap-4 pb-16">
      <div className="flex items-center justify-between gap-3">
        <p className="text-[var(--muted)]">Defaults and limits for this project. Workspace administrators set the ceilings.</p>
        <LearnMore doc="docintel" anchor="settings-and-privacy" />
      </div>
      {readOnly && access && <Notice tone="info">Your role can read these settings but not change them.</Notice>}

      <Card title="General" icon={<Sliders />} hue="blue">
        <div className="grid grid-cols-2 gap-4 max-md:grid-cols-1">
          <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} disabled={readOnly} /></Field>
          <Field label="Description"><TextArea value={description} onChange={(e) => setDescription(e.target.value)} rows={2} maxLength={1000} disabled={readOnly} /></Field>
        </div>
      </Card>

      <Card title="Processing defaults" hint="What runs when a document is processed without choosing anything." icon={<Cpu />} hue="violet">
        <SettingRow label="Schema" hint="The fields to extract. Pin a version to keep results reproducible, or follow the latest.">
          <ConfigRefPicker hideLabel label="Default schema" noneLabel="None" kind="schema" projectId={project.id} value={settings.default_schema} onChange={(r) => set("default_schema", r)} disabled={readOnly} />
        </SettingRow>
        <SettingRow label="Taxonomy" hint="The classes a document can receive.">
          <ConfigRefPicker hideLabel label="Default taxonomy" noneLabel="None" kind="taxonomy" projectId={project.id} value={settings.default_taxonomy} onChange={(r) => set("default_taxonomy", r)} disabled={readOnly} />
        </SettingRow>
        <SettingRow label="Decision policy" hint="The rules that approve, route or send a result to review.">
          <ConfigRefPicker hideLabel label="Default decision policy" noneLabel="None" kind="policy" projectId={project.id} value={settings.default_policy} onChange={(r) => set("default_policy", r)} disabled={readOnly} />
        </SettingRow>
        <SettingRow label="Default review queue" hint="Where results go when a rule flags them without naming a queue.">
          <Select value={settings.default_queue ?? ""} onChange={(v) => set("default_queue", v || null)} options={queueOptions} disabled={readOnly} className="w-[200px]" aria-label="Default review queue" />
        </SettingRow>
        <SettingRow label="Schema per class" hint="Use a different schema for documents of a class, for example the invoice schema for invoices. Classes not listed use the default schema.">
          <div className="flex flex-col items-end gap-2">
            {classRows.map((r) => (
              <div key={r.key} className="flex items-center gap-2">
                <Input value={r.label} aria-label="Class label" wrapperClassName="w-[160px]" disabled={readOnly} onChange={(e) => patchRow(r.key, { label: e.target.value })} placeholder="finance/invoice" />
                <ConfigRefPicker hideLabel label="Schema for this class" noneLabel="None" kind="schema" projectId={project.id} value={r.ref} onChange={(ref) => patchRow(r.key, { ref })} disabled={readOnly} />
                <Button size="sm" variant="ghost" icon={<Trash2 />} aria-label={`Remove the schema for ${r.label || "this class"}`} disabled={readOnly} onClick={() => setClassRows((rows) => rows.filter((x) => x.key !== r.key))} />
              </div>
            ))}
            <Button size="sm" icon={<Plus />} disabled={readOnly} onClick={() => setClassRows((rows) => [...rows, { key: Math.max(-1, ...rows.map((x) => x.key)) + 1, label: "", ref: null }])}>Add class</Button>
            {classRows.some((r) => !r.label.trim() || !r.ref?.id) && <span className="text-[12px] text-[var(--muted)]">Rows without both a class and a schema are not saved.</span>}
          </div>
        </SettingRow>
        <SettingRow label="Write results to a table" hint="Every processed document adds a row to a Delta table you can query in SQL and see in the Catalog. The default name is docintel.<project name>.">
          <Toggle checked={settings.write_results} onChange={(v) => set("write_results", v)} label="Write results to a table" disabled={readOnly} />
        </SettingRow>
        <SettingRow label="Results table" hint="catalog.schema.table. Leave empty for the default.">
          <Input value={settings.results_table ?? ""} onChange={(e) => set("results_table", e.target.value.trim() || null)} placeholder={project.results_table ?? "catalog.docintel.project_name"} wrapperClassName="w-[280px]" aria-label="Results table" disabled={readOnly || !settings.write_results} />
        </SettingRow>
      </Card>

      <Card title="Reading documents" hint="How files are turned into text, tables and page images." icon={<FileSearch />} hue="cyan">
        <SettingRow label="Parsing strategy" hint="Automatic reads the text layer when there is one and falls back to OCR for scans.">
          <Select value={settings.parse.strategy ?? "auto"} onChange={(v) => setParse({ strategy: v as ParseOptions["strategy"] })} options={STRATEGIES} disabled={readOnly} className="w-[220px]" aria-label="Parsing strategy" />
        </SettingRow>
        <SettingRow label="OCR engine">
          <Select value={settings.parse.ocr_engine ?? "auto"} onChange={(v) => setParse({ ocr_engine: v })} options={ocrOptions} disabled={readOnly} className="w-[220px]" aria-label="OCR engine" />
        </SettingRow>
        <SettingRow label="Document languages" hint="Language hints for OCR, as two letter codes separated by commas (en, de). Empty detects the language.">
          <Input value={languages} onChange={(e) => setLanguages(e.target.value)} placeholder="en, de" wrapperClassName="w-[220px]" aria-label="Document languages" disabled={readOnly} />
        </SettingRow>
        <SettingRow label="Find tables"><Toggle checked={settings.parse.tables ?? true} onChange={(v) => setParse({ tables: v })} label="Find tables" disabled={readOnly} /></SettingRow>
        <SettingRow label="Render page images" hint="Needed for the viewer and its overlays."><Toggle checked={settings.parse.images ?? true} onChange={(v) => setParse({ images: v })} label="Render page images" disabled={readOnly} /></SettingRow>
        <SettingRow label="Describe figures with a model" hint="Sends figure images to a model. Off sends nothing."><Toggle checked={settings.parse.figure_descriptions ?? false} onChange={(v) => setParse({ figure_descriptions: v })} label="Describe figures with a model" disabled={readOnly} /></SettingRow>
        <SettingRow label="Recompute reading order" hint="Column aware ordering for multi-column pages."><Toggle checked={settings.parse.reorder ?? true} onChange={(v) => setParse({ reorder: v })} label="Recompute reading order" disabled={readOnly} /></SettingRow>
      </Card>

      <Card title="Extraction and classification" icon={<Gauge />} hue="amber">
        <SettingRow label="Extraction engine" hint="Rules are deterministic and free. The model reads what rules cannot. Automatic uses both when a model is available.">
          <Select value={settings.extract.engine ?? "auto"} onChange={(v) => setExtract({ engine: v as ExtractOptions["engine"] })} options={ENGINES} disabled={readOnly} className="w-[200px]" aria-label="Extraction engine" />
        </SettingRow>
        <SettingRow label="Second pass" hint="Ask the model again about fields it was unsure of.">
          <Select value={settings.extract.second_pass ?? "auto"} onChange={(v) => setExtract({ second_pass: v as ExtractOptions["second_pass"] })} options={SECOND_PASS} disabled={readOnly} className="w-[200px]" aria-label="Second pass" />
        </SettingRow>
        <SettingRow label="Check quotes against the text" hint="Every value must be found in the document. Values that are not lose confidence."><Toggle checked={settings.extract.ground ?? true} onChange={(v) => setExtract({ ground: v })} label="Check quotes against the text" disabled={readOnly} /></SettingRow>
        <SettingRow label="Explain classifications" hint="Ask for a short rationale with each label."><Toggle checked={settings.classify.rationale ?? false} onChange={(v) => setClassify({ rationale: v })} label="Explain classifications" disabled={readOnly} /></SettingRow>
      </Card>

      <Card title="Privacy and models" hint="Which models may read your documents, and what is removed first." icon={<ShieldCheck />} hue="emerald">
        <SettingRow label="Allow external models" hint={<>Workspace setting. Off: document text only goes to models that run on this machine{meta.data?.models.chat.length ? ` (now: ${meta.data.models.chat.join(", ")})` : ""}. On: cloud providers and remote servers of the AI gateway can receive document text. {isAdmin ? "" : "Only an administrator can change it."}</>}>
          {workspace.values && meta.data ? (
            <Toggle checked={external} disabled={!isAdmin} label="Allow external models"
              onChange={(v) => { void workspace.save("docintel.allow_external_models", v, v ? "External models are allowed" : "Only local models are used").then(meta.reload).catch(() => undefined); }} />
          ) : <span className="w-24"><PaneSkeleton rows={1} /></span>}
        </SettingRow>
        <SettingRow label="Redact personal data before a model sees it" hint="Names, emails, numbers and similar items are replaced by placeholders in the text sent to a model. The original is kept.">
          <Toggle checked={(settings.extract.redact_before_model ?? false) && (settings.classify.redact_before_model ?? false)} label="Redact personal data before a model sees it" disabled={readOnly}
            onChange={(v) => { setExtract({ redact_before_model: v }); setClassify({ redact_before_model: v }); }} />
        </SettingRow>
        <SettingRow label="Redact personal data in stored text" hint="The parsed text and Markdown of every document are stored with personal data removed. Changes how documents are parsed, so existing ones are read again."><Toggle checked={settings.parse.redact_pii ?? false} onChange={(v) => setParse({ redact_pii: v })} label="Redact personal data in parsed text" disabled={readOnly} /></SettingRow>
        <SettingRow label="Keep only redacted text" hint="Store the redacted text and Markdown, never the original text."><Toggle checked={settings.store_redacted_text} onChange={(v) => set("store_redacted_text", v)} label="Keep only redacted text" disabled={readOnly} /></SettingRow>
        <SettingRow label="Encrypt stored documents" hint="Files and parsed text are encrypted with this environment's key. Applies to documents stored after the change.">
          <Select value={settings.encrypt_at_rest == null ? "workspace" : settings.encrypt_at_rest ? "on" : "off"} onChange={(v) => set("encrypt_at_rest", v === "workspace" ? null : v === "on")} options={ENCRYPT} disabled={readOnly} className="w-[200px]" aria-label="Encrypt stored documents" />
        </SettingRow>
      </Card>

      <Card title="Limits and quotas" hint="Per project limits can lower or raise the workspace limits up to a hard ceiling." icon={<Lock />} hue="rose">
        <SettingRow label="Largest file (MB)" hint={limits ? `Workspace limit ${fmtBytes(limits.max_file_bytes)}. Empty uses the workspace limit.` : undefined}>
          <Input type="number" min={1} max={1024} value={settings.max_file_mb ?? ""} onChange={(e) => set("max_file_mb", numOrNull(e.target.value))} placeholder={limits ? String(Math.round(limits.max_file_bytes / 1048576)) : undefined} wrapperClassName="w-[120px]" aria-label="Largest file in megabytes" disabled={readOnly} />
        </SettingRow>
        <SettingRow label="Most pages per document" hint={limits ? `Workspace limit ${fmtNum(limits.max_pages)} pages. Larger documents are refused before parsing.` : undefined}>
          <Input type="number" min={1} max={5000} value={settings.max_pages ?? ""} onChange={(e) => set("max_pages", numOrNull(e.target.value))} placeholder={limits ? String(limits.max_pages) : undefined} wrapperClassName="w-[120px]" aria-label="Most pages per document" disabled={readOnly} />
        </SettingRow>
        <SettingRow label="Quota use today" hint={<>Workspace and per person limits are set under <Link href="/settings/quotas" className="text-[var(--accent-text)] underline">Settings, Quotas</Link>.</>}>
          <span className="tabular-nums text-[13px] text-[var(--muted)]">
            {stats.data ? `${fmtNum(quota?.pages_today ?? 0)} pages${quota?.pages_limit ? ` of ${fmtNum(quota.pages_limit)}` : ""}, ${fmtNum(quota?.tokens_today ?? 0)} tokens${quota?.tokens_limit ? ` of ${fmtNum(quota.tokens_limit)}` : ""}` : "Loading"}
          </span>
        </SettingRow>
      </Card>

      <WatchersSection project={project} canEdit={!readOnly} />
      <RetentionSection project={project} settings={settings} onChange={(days) => set("retention_days", days)} readOnly={readOnly} onPurged={reload} />

      <Card title="Access" hint="Who can open this project. With nobody listed it is open to everyone whose role allows Document Intelligence. Schemas, taxonomies, policies and queues have their own lists." icon={<ShieldCheck />} hue="amber">
        <Button icon={<ShieldCheck />} onClick={() => setSharing(true)}>Manage access</Button>
      </Card>

      <Card title="Delete project" hint="Removes the project with its documents, results and configurations." icon={<Database />} hue="rose">
        <Button variant="danger" icon={<Trash2 />} disabled={readOnly} onClick={() => setDeleting(project)}>Delete project</Button>
      </Card>

      {(meta.error || queues.error) && <LoadError compact title="Some choices could not be loaded" message={(meta.error ?? queues.error) as string} onRetry={() => { meta.reload(); queues.reload(); }} />}

      {dirty && (
        <div role="region" aria-label="Unsaved changes" className="ls-glass sticky bottom-2 z-10 flex items-center gap-3 self-center rounded-xl border border-[var(--line-strong)] px-4 py-2.5 shadow-[var(--shadow-menu)]">
          <span>You have unsaved changes.</span>
          <Button icon={<RotateCcw />} onClick={discard} disabled={saving}>Discard</Button>
          <Button variant="primary" icon={<Save />} loading={saving} disabled={!name.trim() || readOnly} onClick={save}>Save settings</Button>
        </div>
      )}
      {deleting && <DeleteProjectDialog project={deleting} onClose={() => setDeleting(null)} onDeleted={() => router.push("/docintel")} />}
      {sharing && <ObjectAccessDialog open kind="docintel-project" objectId={project.id} title={project.name} onClose={() => setSharing(false)} />}
    </div>
  );
}
