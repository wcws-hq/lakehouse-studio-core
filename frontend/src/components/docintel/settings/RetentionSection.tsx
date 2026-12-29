// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Eraser, History } from "lucide-react";
import { api, send } from "../api";
import { Button, Field, Input, toast } from "@/components/shell";
import { Toggle } from "@/components/admin/ui";
import { TypedConfirmDialog } from "@/components/env/TypedConfirmDialog";
import { Card, fmtBytes, fmtNum } from "../ui";
import type { ProjectRecord, ProjectSettings } from "../types";
import { SettingRow } from "./parts";

type Preview = { confirmation: string; documents_total: number; bytes?: number; documents: { id: string; filename: string }[] };

/** How long documents are kept, and the purge tool: preview exactly what would go, then confirm by typing the phrase the server returns. */
export function RetentionSection({ project, settings, onChange, readOnly, onPurged }: { project: ProjectRecord; settings: ProjectSettings; onChange: (days: number | null) => void; readOnly: boolean; onPurged: () => void }) {
  const [olderThan, setOlderThan] = useState("");
  const [includeResults, setIncludeResults] = useState(true);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [loading, setLoading] = useState(false);

  async function look() {
    setLoading(true);
    try {
      const q = new URLSearchParams({ project_id: project.id });
      if (olderThan.trim()) q.set("older_than_days", olderThan.trim());
      setPreview(await api<Preview>(`/api/docintel/retention?${q}`));
    } catch (e) { toast.error(e); } finally { setLoading(false); } // a GET raises no toast of its own
  }

  return (
    <Card title="Retention" hint="How long documents stay, and how to remove them sooner." icon={<History />} hue="amber">
      <SettingRow label="Keep documents for (days)" hint="Stored files and parsed text are purged after this many days, leaving a record of name, hash and size for the audit trail. Empty or 0 uses the workspace setting.">
        <Input type="number" min={0} max={36500} value={settings.retention_days ?? ""} onChange={(e) => onChange(e.target.value.trim() === "" ? null : Math.max(0, Number(e.target.value)))} wrapperClassName="w-[120px]" aria-label="Keep documents for days" disabled={readOnly} />
      </SettingRow>
      <SettingRow label="Also remove results" hint="Besides the files and parsed text, delete what was derived from the removed documents: results table rows, extractions and evaluation examples.">
        <Toggle checked={includeResults} onChange={setIncludeResults} label="Also remove results rows" disabled={readOnly} />
      </SettingRow>
      <SettingRow label="Purge now" hint="Remove stored documents and parsed text of this project. Leave the age empty to remove only documents past their keep time, or enter 0 to remove every document. Nothing is removed until you confirm.">
        <div className="flex items-end gap-2">
          <Field label="Older than (days)"><Input type="number" min={0} max={36500} step={1} value={olderThan} onChange={(e) => { setOlderThan(e.target.value); setPreview(null); }} placeholder="Expired" wrapperClassName="w-[110px]" disabled={readOnly} /></Field>
          <Button icon={<Eraser />} loading={loading} disabled={readOnly} onClick={look}>Preview purge</Button>
        </div>
      </SettingRow>
      {preview && (
        <TypedConfirmDialog title="Purge documents" danger expected={preview.confirmation} label="confirmation" confirmLabel="Purge"
          body={<>{preview.documents_total === 0 ? "Nothing matches, so nothing would be removed." : <>This removes {fmtNum(preview.documents_total)} {preview.documents_total === 1 ? "document" : "documents"}{preview.bytes ? ` (${fmtBytes(preview.bytes)})` : ""}, their parsed text{includeResults ? " and their results rows" : ""}. A tombstone with the name, hash and size stays. This cannot be undone.</>}</>}
          onClose={() => setPreview(null)}
          onConfirm={async (typed) => {
            const done = await send<{ documents: number }>("POST", "/api/docintel/retention/purge", { project_id: project.id, older_than_days: olderThan.trim() ? Number(olderThan) : undefined, include_results: includeResults, confirm: typed });
            toast.success(`Purged ${fmtNum(done.documents)} ${done.documents === 1 ? "document" : "documents"}`);
            onPurged();
          }} />
      )}
    </Card>
  );
}
