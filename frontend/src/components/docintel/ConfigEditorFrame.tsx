// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Braces, Download, Gavel, MoreVertical, Pencil, RotateCcw, Save, Share2, Tags, Trash2 } from "lucide-react";
import { Badge, Button, Dialog, Field, IconButton, Input, Menu, Page, PageHeader, Select, Skeleton, Tabs, TextArea, toast, type TabItem } from "@/components/shell";
import { LearnMore } from "@/components/help/LearnMore";
import { ConfirmDialog } from "@/components/ml/ui";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { CodeView } from "@/components/git/Monaco";
import { KIND_LABEL, KIND_SEGMENT, send, useDocAccess, useFetch } from "./api";
import { ConfigVersions } from "./ConfigVersions";
import { projectCrumbs, projectHref, useProjectCtx } from "./ProjectShell";
import { LoadError, Notice, whenShort } from "./ui";
import type { ConfigKind, ConfigRecord, ConfigVersion } from "./types";

/** What an editor receives: the working copy of the body and the means to change it. */
export type ConfigCtx<T> = {
  kind: ConfigKind;
  projectId: string;
  record: ConfigRecord;
  /** The working copy of the version being edited. */
  body: T;
  setBody: (next: T | ((b: T) => T)) => void;
  /** True for an old version or without permission: show values, offer no inputs. */
  readOnly: boolean;
  /** Messages of the server side validation of the working copy (empty when valid). */
  errors: string[];
  dirty: boolean;
  /** The version being viewed or edited. */
  version: string;
};

export type FrameTab<T> = { value: string; label: ReactNode; render: (ctx: ConfigCtx<T>) => ReactNode };

const NO_ERRORS: string[] = [];
const DOC_ANCHOR: Record<ConfigKind, string> = { schema: "extraction-schemas", taxonomy: "classification-taxonomies", policy: "decision-policies" };
const SECTION: Record<ConfigKind, { label: string; hue: "emerald" | "cyan" | "amber"; icon: ReactNode }> = {
  schema: { label: "Schemas", hue: "emerald", icon: <Braces /> }, taxonomy: { label: "Taxonomies", hue: "cyan", icon: <Tags /> }, policy: { label: "Policies", hue: "amber", icon: <Gavel /> },
};

function JsonTab<T extends object>({ ctx }: { ctx: ConfigCtx<T> }) {
  const [text, setText] = useState(() => JSON.stringify(ctx.body, null, 2));
  const [parseError, setParseError] = useState<string | null>(null);
  const { setBody } = ctx;
  const change = useCallback((v: string) => {
    setText(v);
    try {
      const parsed = JSON.parse(v);
      if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("The top level must be a JSON object.");
      setBody(parsed as T);
      setParseError(null);
    } catch (e) {
      setParseError((e as Error).message);
    }
  }, [setBody]);
  return (
    <div className="flex flex-col gap-3">
      <p className="text-[var(--muted)]">The exact JSON that is stored. Edits here and in the visual editor stay in step.</p>
      {parseError && <Notice tone="err">{parseError}</Notice>}
      <div className="h-[calc(100vh-340px)] min-h-[360px] overflow-hidden rounded-lg border border-[var(--line)]">
        <CodeView path={`${ctx.record.id}.json`} modelKey={`docintel-${ctx.record.id}-${ctx.version}`} value={text} onChange={change} readOnly={ctx.readOnly} language="json" />
      </div>
    </div>
  );
}

const CHANGELOG_HINT: Record<ConfigKind, string> = { schema: "Added a due date field", taxonomy: "Split invoices into purchase and sales", policy: "Send large invoices to the senior queue" };

function SaveDialog({ kind, latest, onClose, onSave }: { kind: ConfigKind; latest: string; onClose: () => void; onSave: (bump: string, changelog: string) => Promise<void> }) {
  const [bump, setBump] = useState("auto");
  const [changelog, setChangelog] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <Dialog title="Save as a new version" width={480} onClose={() => { if (!busy) onClose(); }}
      description={`The current version is ${latest}. Saving creates the next one; earlier versions stay available and can be restored.`}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" loading={busy} onClick={async () => { setBusy(true); try { await onSave(bump, changelog.trim()); } catch { setBusy(false); } }}>Save version</Button></>}>
      <div className="flex flex-col gap-4">
        <Field label="Version number" hint="Automatic picks major for removed or retyped items, minor for additions and patch for anything else.">
          <Select value={bump} onChange={setBump} className="w-full" aria-label="Version bump"
            options={[{ value: "auto", label: "Automatic" }, { value: "patch", label: "Patch" }, { value: "minor", label: "Minor" }, { value: "major", label: "Major" }]} />
        </Field>
        <Field label="What changed" hint="Shown in the version list and next to every result that uses this version.">
          <TextArea value={changelog} onChange={(e) => setChangelog(e.target.value)} rows={3} maxLength={2000} placeholder={CHANGELOG_HINT[kind]} />
        </Field>
      </div>
    </Dialog>
  );
}

function RenameDialog({ record, onClose, onSaved }: { record: ConfigRecord; onClose: () => void; onSaved: () => void }) {
  const [name, setName] = useState(record.name);
  const [description, setDescription] = useState(record.description);
  const [busy, setBusy] = useState(false);
  return (
    <Dialog title={`Rename ${KIND_LABEL[record.kind].toLowerCase()}`} width={460} onClose={onClose}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!name.trim()} onClick={async () => {
          setBusy(true);
          try { await send("PUT", `/api/docintel/${KIND_SEGMENT[record.kind]}/${encodeURIComponent(record.id)}`, { name: name.trim(), description }); onSaved(); onClose(); } catch { setBusy(false); }
        }}>Save</Button></>}>
      <div className="flex flex-col gap-4">
        <Field label="Name" required><Input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} /></Field>
        <Field label="Description"><TextArea value={description} onChange={(e) => setDescription(e.target.value)} rows={3} maxLength={1000} /></Field>
      </div>
    </Dialog>
  );
}

/**
 * Shared frame of the schema, taxonomy and policy builders. It loads the configuration and one of its versions, keeps the working copy
 * (`body`) with unsaved-change tracking, validates it on the server while you edit, and saves it as a new immutable version with a bump and
 * a changelog. Around the builder's own `editor` it adds the JSON view, the Versions tab (history, comparison, rollback), rename, delete,
 * access control and the builder's extra `tabs` (Try it, Simulate, Model).
 */
export function ConfigEditorFrame<T extends object>({ kind, id, editor, tabs = [], actions, exportJson }: {
  kind: ConfigKind;
  id: string;
  /** The visual editor. */
  editor: (ctx: ConfigCtx<T>) => ReactNode;
  /** Extra tabs after Editor and JSON. */
  tabs?: FrameTab<T>[];
  /** Extra header buttons (import, export, suggest). */
  actions?: (ctx: ConfigCtx<T>) => ReactNode;
  /** File name stem for "Download JSON"; default is the configuration name. */
  exportJson?: string;
}) {
  const { project, reload: reloadProject } = useProjectCtx();
  const router = useRouter();
  const path = usePathname();
  const params = useSearchParams();
  const access = useDocAccess();
  const seg = KIND_SEGMENT[kind];
  const record = useFetch<ConfigRecord>(`/api/docintel/${seg}/${encodeURIComponent(id)}`);
  const latest = record.data?.latest?.version ?? null;
  const version = params.get("v") ?? latest;
  const stored = useFetch<ConfigVersion>(version ? `/api/docintel/${seg}/${encodeURIComponent(id)}/versions/${encodeURIComponent(version)}` : null);

  const [draft, setDraft] = useState<T | null>(null);
  const [base, setBase] = useState("");
  const [checked, setChecked] = useState<{ json: string; errors: string[] }>({ json: "", errors: [] });
  const [saving, setSaving] = useState(false);
  const [dialog, setDialog] = useState<null | "save" | "rename" | "delete" | "share">(null);

  // A freshly loaded version replaces the working copy (state adjusted while rendering, not in an effect).
  const loaded = stored.data;
  const [seen, setSeen] = useState<ConfigVersion | null>(null);
  if (loaded?.body && loaded !== seen) {
    setSeen(loaded);
    setDraft(structuredClone(loaded.body) as T);
    setBase(JSON.stringify(loaded.body));
  }

  const readOnly = !access?.manage || (version !== latest);
  const draftJson = draft === null ? "" : JSON.stringify(draft);
  const dirty = draft !== null && draftJson !== base;

  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  // Server side validation of the working copy, a moment after the last edit. Results are tied to the text they were computed for.
  useEffect(() => {
    if (!dirty || readOnly) return;
    let alive = true;
    const t = setTimeout(() => {
      const json = draftJson;
      send("POST", `/api/docintel/${seg}/validate`, { body: JSON.parse(json) }, true)
        .then(() => { if (alive) setChecked({ json, errors: [] }); })
        .catch((e: Error) => { if (alive) setChecked({ json, errors: e.message.split("; ") }); });
    }, 500);
    return () => { alive = false; clearTimeout(t); };
  }, [draftJson, dirty, readOnly, seg]);
  const errors = dirty && !readOnly && checked.json === draftJson ? checked.errors : NO_ERRORS;

  const tab = params.get("tab") ?? "editor";
  const setParam = useCallback((next: Record<string, string | null>) => {
    const sp = new URLSearchParams(params.toString());
    for (const [k, v] of Object.entries(next)) { if (v) sp.set(k, v); else sp.delete(k); }
    const text = sp.toString();
    router.replace(text ? `${path}?${text}` : path);
  }, [params, path, router]);

  const setBody = useCallback((next: T | ((b: T) => T)) => {
    setDraft((cur) => (cur === null ? cur : typeof next === "function" ? (next as (b: T) => T)(cur) : next));
  }, []);

  const ctx: ConfigCtx<T> | null = useMemo(() => (record.data && draft && version && loaded?.version === version ? { kind, projectId: project.id, record: record.data, body: draft, setBody, readOnly, errors, dirty, version } : null),
    [kind, project.id, record.data, draft, setBody, readOnly, errors, dirty, version, loaded?.version]);

  const section = SECTION[kind];
  if (record.error || stored.error) {
    return <Page><LoadError title={`This ${KIND_LABEL[kind].toLowerCase()} could not be opened`} message={(record.error ?? stored.error) as string} onRetry={() => { record.reload(); stored.reload(); }} /></Page>;
  }
  if (!ctx || !record.data) {
    return (
      <Page>
        <Skeleton className="mb-3 h-3 w-56" />
        <div className="mb-5 flex items-center gap-3"><Skeleton className="size-10 rounded-[10px]" /><Skeleton className="h-6 w-64" /></div>
        <Skeleton className="mb-4 h-5 w-80" /><Skeleton className="h-[340px] rounded-xl" />
      </Page>
    );
  }

  const rec = record.data;
  const save = async (bump: string, changelog: string) => {
    setSaving(true);
    try {
      const created = await send<ConfigVersion>("POST", `/api/docintel/${seg}/${encodeURIComponent(id)}/versions`, { body: draft, bump, changelog });
      toast.success(`Saved version ${created.version}`);
      setDialog(null);
      record.reload();
      reloadProject();
      setParam({ v: null });
      stored.reload();
    } finally { setSaving(false); }
  };
  const download = () => {
    const blob = new Blob([JSON.stringify(draft, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${exportJson ?? rec.name}.${kind}.json`;
    a.click();
    URL.revokeObjectURL(a.href);
  };
  const allTabs: TabItem[] = [{ value: "editor", label: "Editor" }, { value: "json", label: "JSON" }, ...tabs.map((t) => ({ value: t.value, label: t.label })),
    { value: "versions", label: "Versions", count: rec.version_count }];
  const activeTab = allTabs.some((t) => t.value === tab) ? tab : "editor";
  const custom = tabs.find((t) => t.value === activeTab);

  return (
    <Page>
      <PageHeader icon={section.icon} iconHue={section.hue}
        breadcrumb={projectCrumbs(project, { label: section.label, segment: seg }, rec.name)}
        title={<span className="inline-flex items-center gap-2">{rec.name}<Badge tone={version === latest ? "info" : "warn"}>v{version}</Badge>{dirty && <Badge tone="warn" dot>Unsaved changes</Badge>}</span>}
        description={rec.description || `Updated ${whenShort(rec.updated_at)} by ${rec.latest?.created_by || rec.created_by}`}
        actions={<>
          <LearnMore doc="docintel" anchor={DOC_ANCHOR[kind]} />
          {actions?.(ctx)}
          <Button icon={<RotateCcw />} disabled={!dirty} onClick={() => { setDraft(JSON.parse(base) as T); }}>Discard</Button>
          <Button variant="primary" icon={<Save />} loading={saving} disabled={!dirty || readOnly || errors.length > 0} onClick={() => setDialog("save")}>Save version</Button>
          <Menu align="end" trigger={<IconButton label="More actions" icon={<MoreVertical />} />} items={[
            { label: "Rename", icon: <Pencil />, disabled: !access?.manage, onSelect: () => setDialog("rename") },
            { label: "Download JSON", icon: <Download />, onSelect: download },
            { label: "Access", icon: <Share2 />, onSelect: () => setDialog("share") },
            { type: "separator" },
            { label: "Delete", icon: <Trash2 />, danger: true, disabled: !access?.manage, onSelect: () => setDialog("delete") },
          ]} />
        </>}
        tabs={<Tabs tabs={allTabs} value={activeTab} onChange={(v) => setParam({ tab: v === "editor" ? null : v })} />} />
      {version !== latest && activeTab !== "versions" && (
        <Notice tone="info" className="mb-4">
          You are looking at version {version}, which is read only.{" "}
          <button type="button" className="cursor-pointer text-[var(--accent-text)] underline" onClick={() => setParam({ v: null })}>Open the latest version{latest ? ` (${latest})` : ""}</button>
        </Notice>
      )}
      {version === latest && !access?.manage && access && <Notice tone="info" className="mb-4">Your role can read this {KIND_LABEL[kind].toLowerCase()} but not change it.</Notice>}
      {errors.length > 0 && activeTab !== "versions" && (
        <Notice tone="err" className="mb-4"><div className="font-medium">This version cannot be saved yet</div><ul className="list-disc pl-5">{errors.map((e, i) => <li key={i}>{e}</li>)}</ul></Notice>
      )}
      {activeTab === "editor" && editor(ctx)}
      {activeTab === "json" && <JsonTab ctx={ctx} />}
      {custom && custom.render(ctx)}
      {activeTab === "versions" && (
        <ConfigVersions kind={kind} id={id} current={version as string} latest={latest} canEdit={!!access?.manage}
          onView={(v) => setParam({ v: v === latest ? null : v, tab: null })}
          onChanged={() => { record.reload(); reloadProject(); }} />
      )}
      {dialog === "save" && <SaveDialog kind={kind} latest={latest ?? "1.0.0"} onClose={() => setDialog(null)} onSave={save} />}
      {dialog === "rename" && <RenameDialog record={rec} onClose={() => setDialog(null)} onSaved={() => { record.reload(); reloadProject(); }} />}
      {dialog === "share" && <ObjectAccessDialog open kind={`docintel-${kind}`} objectId={rec.id} title={rec.name} onClose={() => setDialog(null)} />}
      {dialog === "delete" && (
        <ConfirmDialog title={`Delete ${KIND_LABEL[kind].toLowerCase()}`} confirmLabel="Delete"
          message={<>Delete <strong>{rec.name}</strong> and all {rec.version_count} of its versions? Results that used it keep their record of the version, but it can no longer be run.</>}
          onCancel={() => setDialog(null)}
          onConfirm={async () => {
            await send("DELETE", `/api/docintel/${seg}/${encodeURIComponent(id)}`);
            toast.success(`Deleted ${rec.name}`);
            reloadProject();
            router.push(projectHref(project.id, seg));
          }} />
      )}
    </Page>
  );
}
