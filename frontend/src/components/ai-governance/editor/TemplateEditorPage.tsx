// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ArrowLeft, Download, Lock } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { api, ApiError } from "@/app/lib";
import { Btn, ErrorBanner } from "@/components/admin/ui";
import { Badge, Button, Dialog, EmptyState, Skeleton, toast } from "@/components/shell";
import { useAiAccess } from "../access";
import { checkDraft, downloadTemplate, errorMap, type DraftCheck } from "../api";
import { CloneDialog } from "../TemplateDialogs";
import { TestPromptPanel } from "../TestPromptTab";
import { CLASSIFICATION_LABEL, CLASSIFICATION_TONE, GOV_API, GOV_BASE, type PolicyBody, type TemplateDetail } from "../types";
import { useGateway, useToolCatalog } from "../useLookups";
import { sameValue, useUnsavedGuard } from "./draft";
import PolicyForm from "./PolicyForm";
import SummaryCard from "./SummaryCard";
import VersionHistory from "./VersionHistory";

const CHECK_DEBOUNCE_MS = 400;

function EditorSkeleton() {
  return (
    <div role="status" aria-label="Loading template" className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_380px]">
      <div className="space-y-5"><Skeleton className="h-40 w-full" /><Skeleton className="h-56 w-full" /><Skeleton className="h-40 w-full" /></div>
      <div className="space-y-5"><Skeleton className="h-64 w-full" /><Skeleton className="h-40 w-full" /></div>
    </div>
  );
}

export default function TemplateEditorPage({ id }: { id: string }) {
  const { canManage } = useAiAccess();
  const gateway = useGateway();
  const catalog = useToolCatalog();
  const [tpl, setTpl] = useState<TemplateDetail | null>(null);
  const [loadError, setLoadError] = useState<{ status: number; message: string } | null>(null);
  const [draft, setDraft] = useState<PolicyBody | null>(null);
  const [description, setDescription] = useState("");
  const [note, setNote] = useState("");
  const [checked, setChecked] = useState<{ draft: PolicyBody; result: DraftCheck | null } | null>(null);
  const [lastSummary, setLastSummary] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [testing, setTesting] = useState(false);
  const [cloning, setCloning] = useState(false);
  const [versionsKey, setVersionsKey] = useState(0);
  const [reloadTick, setReloadTick] = useState(0);

  const apply = useCallback((t: TemplateDetail) => {
    setTpl(t);
    setDraft(t.current.body);
    setDescription(t.description);
    setNote("");
    setConflict(null);
    setSaveError(null);
    setVersionsKey((k) => k + 1);
  }, []);

  useEffect(() => {
    let alive = true;
    api<TemplateDetail>(`${GOV_API}/templates/${encodeURIComponent(id)}`).then((t) => {
      if (!alive) return;
      apply(t);
      setLoadError(null);
    }).catch((e: unknown) => {
      if (alive) setLoadError({ status: e instanceof ApiError ? e.status : 0, message: e instanceof Error ? e.message : "The template could not be loaded." });
    });
    return () => { alive = false; };
  }, [apply, id, reloadTick]);

  const editable = !!tpl && canManage && !tpl.builtin && !tpl.archived_at;
  const dirty = !!tpl && !!draft && (!sameValue(draft, tpl.current.body) || description !== tpl.description);
  const guard = useUnsavedGuard(dirty && editable);

  useEffect(() => {
    if (!editable || !draft) return;
    const ctl = new AbortController();
    const timer = setTimeout(() => {
      checkDraft(draft, ctl.signal).then((result) => {
        setChecked({ draft, result });
        if (result.summary) setLastSummary(result.summary);
      }).catch((e: unknown) => {
        if (ctl.signal.aborted) return;
        setChecked({ draft, result: null });
        setSaveError(e instanceof Error ? e.message : "The draft could not be checked.");
      });
    }, CHECK_DEBOUNCE_MS);
    return () => { clearTimeout(timer); ctl.abort(); };
  }, [draft, editable]);

  const check = checked?.result ?? null;
  const checking = editable && checked?.draft !== draft;
  const errors = useMemo(() => errorMap(check?.errors ?? null), [check]);

  async function save() {
    if (!tpl || !draft) return;
    setSaving(true);
    setConflict(null);
    setSaveError(null);
    try {
      const out = await api<TemplateDetail>(`${GOV_API}/templates/${encodeURIComponent(tpl.id)}`, {
        method: "PUT", quiet: true, body: JSON.stringify({ body: draft, description, note: note.trim() || null, expected_version: tpl.current_version }),
      });
      apply(out);
      toast.success(out.current_version === tpl.current_version ? "Saved" : `Saved as version ${out.current_version}`);
    } catch (e) {
      const message = e instanceof Error ? e.message : "The template could not be saved.";
      if (e instanceof ApiError && e.status === 409) setConflict(message);
      else setSaveError(message);
    }
    setSaving(false);
  }

  async function exportYaml() {
    if (!tpl) return;
    try { await downloadTemplate(tpl.id); } catch (e) { toast.error(e); }
  }

  if (loadError) {
    return (
      <EmptyState art="folder" title={loadError.status === 404 ? "This template does not exist" : "The template could not be loaded"} description={loadError.message}
        action={<Button href={`${GOV_BASE}/templates`} icon={<ArrowLeft />}>Back to templates</Button>} />
    );
  }
  if (!tpl || !draft) return <EditorSkeleton />;

  const readOnlyNotice = tpl.archived_at ? "This template is archived and cannot be changed."
    : tpl.builtin ? "Built-in templates cannot be changed. Clone it to make your own copy, then edit that."
      : "You can read this template. Changing it needs the Manage AI governance permission.";

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center gap-3">
        <Button variant="ghost" href={`${GOV_BASE}/templates`} icon={<ArrowLeft />}>Templates</Button>
        <h2 className="min-w-0 truncate text-[18px] font-semibold tracking-[-0.01em]">{tpl.name}</h2>
        {tpl.builtin ? <Badge tone="violet" icon={<Lock />}>Built-in</Badge> : <Badge>Custom</Badge>}
        <Badge tone={CLASSIFICATION_TONE[draft.classification]}>{CLASSIFICATION_LABEL[draft.classification]}</Badge>
        <Badge>v{tpl.current_version}</Badge>
        <Badge tone={tpl.in_use ? "info" : "neutral"}>{tpl.in_use === 0 ? "Not in use" : `In use by ${tpl.in_use} ${tpl.in_use === 1 ? "scope" : "scopes"}`}</Badge>
        {tpl.archived_at && <Badge tone="warn">Archived</Badge>}
        <Btn className="ml-auto" icon={<Download />} onClick={() => void exportYaml()}>Export YAML</Btn>
      </div>
      {tpl.description && !editable && <p className="max-w-[760px] text-[var(--muted)]">{tpl.description}</p>}

      {conflict && (
        <ErrorBanner>
          <div>{conflict}</div>
          <Button size="sm" className="mt-2" onClick={() => setReloadTick((t) => t + 1)}>Reload latest version</Button>
        </ErrorBanner>
      )}
      {saveError && <ErrorBanner>{saveError}</ErrorBanner>}
      {!editable && (
        <div role="note" className="rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3.5 py-2.5 text-[13px]">
          <Lock size={14} aria-hidden className="mr-1.5 inline align-[-2px]" />{readOnlyNotice}
        </div>
      )}

      <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_380px]">
        <fieldset disabled={!editable} className="min-w-0 border-0 p-0">
          <legend className="sr-only">Policy controls</legend>
          <PolicyForm body={draft} description={description} errors={errors} gateway={gateway} catalog={catalog} onBody={setDraft} onDescription={setDescription} />
        </fieldset>
        <div className="space-y-5 lg:sticky lg:top-4 lg:max-h-[calc(100vh-32px)] lg:overflow-y-auto lg:pr-1">
          <SummaryCard summary={editable ? (check?.summary ?? lastSummary) : tpl.current.summary} checking={checking} errors={check?.errors ?? null} editable={editable}
            dirty={dirty} saving={saving} version={tpl.current_version} note={note} onNote={setNote} onSave={() => void save()}
            onTest={canManage ? () => setTesting(true) : null} onClone={canManage ? () => setCloning(true) : null} />
          <VersionHistory template={tpl} canRollback={editable} versionsKey={versionsKey} onRolledBack={apply} />
        </div>
      </div>

      {guard}
      {cloning && <CloneDialog template={tpl} onClose={() => setCloning(false)} />}
      {testing && (
        <Dialog title={editable ? "Test a prompt with this draft" : `Test a prompt with ${tpl.name}`} width={1040} onClose={() => setTesting(false)}
          description={editable ? "Runs the guard with the controls as they are in the editor now, saved or not. No model is called." : "Runs the guard with the current version of this template. No model is called."}>
          {editable ? <TestPromptPanel draft={{ name: tpl.name, body: draft }} /> : <TestPromptPanel templateId={tpl.id} />}
        </Dialog>
      )}
    </div>
  );
}
