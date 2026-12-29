// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Btn, ErrorBanner, Modal, useFetch } from "@/components/admin/ui";
import { Select, Skeleton, toast } from "@/components/shell";
import { RadioCards } from "./fields";
import { GOV_API, PAGE_LIMIT, type Assignment, type Page, type ScopeKind, type TemplateRow, type VersionRow } from "./types";

const LATEST = "latest";
const PINNED = "pinned";

export type PinChoice = { templateId: string; pinned: number | null };

/** Choose a template and whether the scope follows its latest version or stays on one version. */
export function TemplatePin({ templates, value, onChange }: { templates: TemplateRow[]; value: PinChoice; onChange: (v: PinChoice) => void }) {
  const versions = useFetch<Page<VersionRow>>(value.templateId ? `${GOV_API}/templates/${encodeURIComponent(value.templateId)}/versions?limit=${PAGE_LIMIT}&offset=0` : null);
  const current = templates.find((t) => t.id === value.templateId);
  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-1">
        <span className="font-medium">Template</span>
        <Select aria-label="Template" value={value.templateId} placeholder="Choose a template" onChange={(id) => onChange({ templateId: id, pinned: null })}
          options={templates.map((t) => ({ value: t.id, label: t.builtin ? `${t.name} (built-in)` : t.name, description: `Version ${t.current_version}` }))} />
      </div>
      {value.templateId && (
        <div className="flex flex-col gap-1.5">
          <RadioCards label="Version" columns={2} value={value.pinned === null ? LATEST : PINNED}
            onChange={(m) => onChange({ ...value, pinned: m === LATEST ? null : (versions.data?.items.find((v) => v.current)?.version ?? current?.current_version ?? 1) })}
            options={[{ value: LATEST, title: "Follow the latest version", description: "Each new version you save applies at once." }, { value: PINNED, title: "Pin to a version", description: "The scope keeps this version until you change it." }]} />
          {value.pinned !== null && (versions.data ? (
            <Select aria-label="Pinned version" value={String(value.pinned)} onChange={(v) => onChange({ ...value, pinned: Number(v) })}
              options={versions.data.items.map((v) => ({ value: String(v.version), label: `v${v.version}${v.current ? " (current)" : ""}`, description: v.note || undefined }))} />
          ) : versions.error ? <span role="alert" className="text-[12px] text-[var(--err)]">{versions.error}</span> : <Skeleton className="h-8 w-full" />)}
        </div>
      )}
    </div>
  );
}

/** Save an assignment. Setting what is already set changes nothing on the server, so a retry is safe. */
export async function saveAssignment(kind: ScopeKind, scopeId: string, choice: PinChoice): Promise<Assignment> {
  return api<Assignment>(`${GOV_API}/assignments`, { method: "PUT", quiet: true, body: JSON.stringify({ scope_kind: kind, scope_id: scopeId, template_id: choice.templateId, pinned_version: choice.pinned }) });
}

/** Point one space, agent or endpoint at a template. */
export default function AssignDialog({ kind, scopeId, scopeName, current, templates, onClose, onDone }:
  { kind: Exclude<ScopeKind, "workspace">; scopeId: string; scopeName: string; current: Assignment | null; templates: TemplateRow[]; onClose: () => void; onDone: () => void }) {
  const [choice, setChoice] = useState<PinChoice>({ templateId: current?.template_id ?? "", pinned: current?.pinned_version ?? null });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save() {
    setBusy(true);
    setError(null);
    try {
      await saveAssignment(kind, scopeId, choice);
      toast.success(`Policy set for ${scopeName}`);
      onDone();
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "The assignment could not be saved.");
      setBusy(false);
    }
  }

  return (
    <Modal title={`Policy for ${scopeName}`} onClose={onClose} width={520}
      footer={<><Btn onClick={onClose}>Cancel</Btn><Btn variant="primary" loading={busy} disabled={!choice.templateId} onClick={() => void save()}>Save</Btn></>}>
      {error && <ErrorBanner>{error}</ErrorBanner>}
      <p className="text-[13px] text-[var(--muted)]">This template applies to calls made for this {kind === "endpoint" ? "gateway endpoint" : kind}. It wins over the workspace policy.</p>
      <TemplatePin templates={templates} value={choice} onChange={setChoice} />
    </Modal>
  );
}
