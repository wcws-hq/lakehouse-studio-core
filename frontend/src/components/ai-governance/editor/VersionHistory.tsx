// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { History, Undo2 } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { ConfirmDialog, fmtTime, useFetch } from "@/components/admin/ui";
import { Badge, Button, Dialog, Select, Skeleton } from "@/components/shell";
import DiffList from "../DiffList";
import { GOV_API, PAGE_LIMIT, type DiffOut, type Page, type TemplateDetail, type VersionDetail, type VersionRow } from "../types";

function VersionDiff({ templateId, versions }: { templateId: string; versions: VersionRow[] }) {
  const newest = versions[0]?.version ?? 1;
  const [from, setFrom] = useState(String(versions[1]?.version ?? newest));
  const [to, setTo] = useState(String(newest));
  const diff = useFetch<DiffOut>(from === to ? null : `${GOV_API}/templates/${encodeURIComponent(templateId)}/diff?from=${from}&to=${to}`);
  const options = versions.map((v) => ({ value: String(v.version), label: `v${v.version}${v.current ? " (current)" : ""}` }));
  const loading = from !== to && !diff.data && !diff.error;
  return (
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <Select aria-label="Compare from version" className="w-[130px]" value={from} onChange={setFrom} options={options} />
        <span className="text-[var(--muted)]">to</span>
        <Select aria-label="Compare to version" className="w-[130px]" value={to} onChange={setTo} options={options} />
      </div>
      {from === to && <p className="text-[13px] text-[var(--muted)]">Pick two different versions to see what changed.</p>}
      {loading && <Skeleton className="h-16 w-full" />}
      {diff.error && <p role="alert" className="text-[13px] text-[var(--err)]">{diff.error}</p>}
      {from !== to && diff.data && diff.data.from === Number(from) && diff.data.to === Number(to) && <DiffList changes={diff.data.changes} emptyText="These two versions have the same controls." />}
    </div>
  );
}

/** What one saved version does, in the server's plain sentences, so a version can be read before it is rolled back to. */
function VersionView({ templateId, version, onClose }: { templateId: string; version: VersionRow; onClose: () => void }) {
  const detail = useFetch<VersionDetail>(`${GOV_API}/templates/${encodeURIComponent(templateId)}/versions/${version.version}`);
  return (
    <Dialog title={`Version ${version.version}`} description={`${version.note || "No note"}. Saved by ${version.created_by}, ${fmtTime(version.created_at)}.`} width={560} onClose={onClose}>
      {detail.error && <p role="alert" className="text-[13px] text-[var(--err)]">{detail.error}</p>}
      {!detail.data && !detail.error && <div role="status" aria-label="Loading version"><Skeleton className="h-24 w-full" /></div>}
      {detail.data && (
        <ul aria-label={`What version ${version.version} does`} className="space-y-1.5">
          {detail.data.summary.map((s) => <li key={s} className="flex gap-2 text-[13px] leading-5"><span aria-hidden className="mt-2 size-1 shrink-0 rounded-full bg-[var(--accent)]" /><span>{s}</span></li>)}
        </ul>
      )}
    </Dialog>
  );
}

/** Version list, a diff between any two versions in the server's plain sentences, and rollback (which adds a new version; history is never rewritten). */
export default function VersionHistory({ template, canRollback, versionsKey, onRolledBack }: { template: TemplateDetail; canRollback: boolean; versionsKey: number; onRolledBack: (t: TemplateDetail) => void }) {
  const versions = useFetch<Page<VersionRow>>(`${GOV_API}/templates/${encodeURIComponent(template.id)}/versions?limit=${PAGE_LIMIT}&offset=0&v=${versionsKey}`);
  const [rolling, setRolling] = useState<VersionRow | null>(null);
  const [viewing, setViewing] = useState<VersionRow | null>(null);
  const [showDiff, setShowDiff] = useState(false);
  const items = versions.data?.items ?? [];
  const diffOpen = showDiff && items.length > 1;

  return (
    <section aria-labelledby="version-history-title" className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)]">
      <header className="flex items-center justify-between gap-2 border-b border-[var(--divider)] px-4 py-3">
        <h2 id="version-history-title" className="flex items-center gap-2 text-[14px] font-semibold"><History size={16} aria-hidden /> Version history</h2>
        {items.length > 1 && <Button size="sm" onClick={() => setShowDiff((s) => !s)}>{diffOpen ? "Hide diff" : "Compare versions"}</Button>}
      </header>
      <div className="space-y-3 px-4 py-3">
        {versions.error && <p role="alert" className="text-[13px] text-[var(--err)]">{versions.error}</p>}
        {!versions.data && !versions.error && <div role="status" aria-label="Loading versions" className="space-y-2"><Skeleton className="h-10 w-full" /><Skeleton className="h-10 w-full" /></div>}
        {diffOpen && <VersionDiff key={versionsKey} templateId={template.id} versions={items} />}
        <ol aria-label="Versions" className="space-y-2">
          {items.map((v) => (
            <li key={v.version} className="flex items-start justify-between gap-3 rounded-lg border border-[var(--divider)] px-3 py-2">
              <div className="min-w-0">
                <div className="flex items-center gap-2"><b className="tnum">v{v.version}</b>{v.current && <Badge tone="ok">Current</Badge>}</div>
                <div className="truncate text-[13px]" title={v.note}>{v.note || "No note"}</div>
                <div className="text-[12px] text-[var(--muted)]">{v.created_by}, {fmtTime(v.created_at)}</div>
              </div>
              <div className="flex shrink-0 items-center gap-1.5">
                <Button size="sm" variant="ghost" aria-label={`View version ${v.version}`} onClick={() => setViewing(v)}>View</Button>
                {canRollback && !v.current && <Button size="sm" icon={<Undo2 />} aria-label={`Roll back to version ${v.version}`} onClick={() => setRolling(v)}>Roll back</Button>}
              </div>
            </li>
          ))}
        </ol>
      </div>
      {viewing && <VersionView templateId={template.id} version={viewing} onClose={() => setViewing(null)} />}
      {rolling && (
        <ConfirmDialog title={`Roll back to version ${rolling.version}?`} confirmLabel="Roll back"
          body={<>This adds a new version (v{template.current_version + 1}) with the controls of v{rolling.version}. Nothing is rewritten, so you can roll forward again. Unsaved changes in the editor are discarded.</>}
          onClose={() => setRolling(null)}
          onConfirm={async () => {
            const out = await api<TemplateDetail>(`${GOV_API}/templates/${encodeURIComponent(template.id)}/rollback`, { method: "POST", body: JSON.stringify({ to_version: rolling.version, expected_version: template.current_version }) });
            onRolledBack(out);
          }} />
      )}
    </section>
  );
}
