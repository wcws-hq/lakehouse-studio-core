// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { Eye, GitCompareArrows, History, Undo2 } from "lucide-react";
import { Badge, Button, EmptyState, Field, Input, Select, Table, toast, type Column } from "@/components/shell";
import { ConfirmDialog } from "@/components/ml/ui";
import { KIND_SEGMENT, send, useFetch } from "./api";
import { Card, LoadError, Notice, PaneSkeleton, whenShort } from "./ui";
import type { ConfigChange, ConfigDiff, ConfigKind, ConfigVersion } from "./types";

const OP_TONE = { add: "ok", remove: "err", change: "info" } as const;
const OP_LABEL = { add: "Added", remove: "Removed", change: "Changed" } as const;

function show(v: unknown): string {
  if (v === undefined) return "";
  if (typeof v === "string") return v;
  return JSON.stringify(v);
}

/** The changes between two versions, one row each: what happened, where, and the before and after values. Breaking changes are marked. */
function DiffList({ diff }: { diff: ConfigDiff }) {
  if (diff.changes.length === 0) return <div className="py-4 text-[var(--muted)]">These two versions have the same content.</div>;
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2 text-[13px]">
        <span>{diff.changes.length} {diff.changes.length === 1 ? "change" : "changes"} from {diff.from_version} to {diff.to_version}.</span>
        {diff.breaking ? <Badge tone="err">Breaking</Badge> : <Badge tone="ok">Compatible</Badge>}
        <span className="text-[var(--muted)]">Suggested next version: {diff.suggested_bump}</span>
      </div>
      <ul className="divide-y divide-[var(--divider)] rounded-lg border border-[var(--line)]">
        {diff.changes.map((c: ConfigChange, i) => (
          <li key={i} className="flex flex-wrap items-start gap-x-3 gap-y-1 px-3 py-2">
            <span className="w-[76px] shrink-0"><Badge tone={OP_TONE[c.op]}>{OP_LABEL[c.op]}</Badge></span>
            <code className="min-w-0 flex-1 break-all text-[12px]">{c.path}</code>
            {c.op === "change" && (
              <span className="flex min-w-0 basis-full items-center gap-2 pl-[88px] text-[12px]">
                <code className="max-w-[45%] truncate rounded bg-[var(--err-bg)] px-1.5 text-[var(--err)]" title={show(c.from)}>{show(c.from) || "empty"}</code>
                <span aria-hidden className="text-[var(--muted)]">to</span>
                <code className="max-w-[45%] truncate rounded bg-[var(--ok-bg)] px-1.5 text-[var(--ok)]" title={show(c.to)}>{show(c.to) || "empty"}</code>
              </span>
            )}
            {c.breaking && <Badge tone="warn">Breaking</Badge>}
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * Version history of a schema, taxonomy or policy: every immutable version with its changelog, a comparison of any two (what changed and
 * whether it breaks consumers), viewing an old version in the editor and rollback (which creates a new version with the old content).
 */
export function ConfigVersions({ kind, id, current, latest, canEdit, onView, onChanged }:
  { kind: ConfigKind; id: string; /** Version shown in the editor. */ current: string; latest: string | null; canEdit: boolean; onView: (version: string) => void; onChanged: () => void }) {
  const seg = KIND_SEGMENT[kind];
  const list = useFetch<ConfigVersion[] | { items: ConfigVersion[] }>(`/api/docintel/${seg}/${encodeURIComponent(id)}/versions`);
  const versions = useMemo(() => {
    const d = list.data;
    return d ? (Array.isArray(d) ? d : d.items).slice().sort((a, b) => b.seq - a.seq) : [];
  }, [list.data]);
  const [fromPick, setFrom] = useState("");
  const [toPick, setTo] = useState("");
  const [rollback, setRollback] = useState<ConfigVersion | null>(null);
  const [note, setNote] = useState("");

  // Default comparison: the newest version against the one before it.
  const to = toPick || versions[0]?.version || "";
  const from = fromPick || versions[1]?.version || "";

  const diffPath = from && to && from !== to ? `/api/docintel/${seg}/${encodeURIComponent(id)}/diff?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}` : null;
  const diff = useFetch<ConfigDiff>(diffPath);
  const options = versions.map((v) => ({ value: v.version, label: `${v.version}${v.version === latest ? " (latest)" : ""}` }));

  const columns: Column<ConfigVersion>[] = [
    { key: "version", header: "Version", width: "150px", cell: (v) => <span className="font-medium tabular-nums">{v.version}{v.version === latest && <span className="ml-2"><Badge tone="info">Latest</Badge></span>}</span> },
    { key: "changelog", header: "Changelog", cell: (v) => (
      <span className="block truncate" title={v.changelog}>
        {v.rolled_back_from && <Badge tone="warn" className="mr-2">Rollback of {v.rolled_back_from}</Badge>}
        {v.changelog || <span className="text-[var(--faint)]">No changelog</span>}
      </span>
    ) },
    { key: "by", header: "Saved by", width: "170px", cell: (v) => <span className="truncate">{v.created_by || "-"}</span> },
    { key: "at", header: "Saved", width: "150px", cell: (v) => whenShort(v.created_at) },
    { key: "actions", header: "", width: "216px", align: "right", cell: (v) => (
      <span className="inline-flex gap-1.5">
        <Button size="sm" icon={<Eye />} disabled={v.version === current} onClick={() => onView(v.version)}>{v.version === current ? "Open" : "View"}</Button>
        <Button size="sm" icon={<Undo2 />} disabled={!canEdit || v.version === latest} title={v.version === latest ? "This is the latest version" : "Make this content the newest version"} onClick={() => { setNote(""); setRollback(v); }}>Roll back</Button>
      </span>
    ) },
  ];

  if (list.error) return <LoadError title="Versions could not be loaded" message={list.error} onRetry={list.reload} />;
  return (
    <div className="flex flex-col gap-4">
      <Card title="Versions" icon={<History />} hue="violet" hint="Versions never change once saved. Results record the exact version they used." flush>
        {list.data ? <Table columns={columns} rows={versions} rowKey={(v) => v.version} selectedKey={current} density="dense" empty={<EmptyState compact title="No versions yet" />} /> : <div className="p-4"><PaneSkeleton /></div>}
      </Card>
      <Card title="Compare versions" icon={<GitCompareArrows />} hue="cyan" hint="Shows what a change added, removed or changed, and whether it can break results that depend on the old shape.">
        {versions.length < 2 ? <div className="text-[var(--muted)]">A second version appears here once you save a change.</div> : (
          <div className="flex flex-col gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <Select value={from} onChange={setFrom} options={options} aria-label="Compare from" className="w-[170px]" />
              <span className="text-[var(--muted)]">to</span>
              <Select value={to} onChange={setTo} options={options} aria-label="Compare to" className="w-[170px]" />
            </div>
            {from === to ? <Notice tone="info">Pick two different versions.</Notice>
              : diff.error ? <LoadError compact title="The comparison failed" message={diff.error} onRetry={diff.reload} />
              : diff.data ? <DiffList diff={diff.data} /> : <PaneSkeleton rows={3} />}
          </div>
        )}
      </Card>
      {rollback && (
        <ConfirmDialog title={`Roll back to ${rollback.version}`} confirmLabel="Roll back"
          message={
            <div className="flex flex-col gap-3">
              <p>This saves the content of {rollback.version} as a new version. Nothing is deleted, and results already stored keep the version they used.</p>
              <Field label="Changelog" hint="Optional. A default note names the version you came back to.">
                <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder={`Rolled back to ${rollback.version}`} />
              </Field>
            </div>
          }
          onCancel={() => setRollback(null)}
          onConfirm={async () => {
            const created = await send<ConfigVersion>("POST", `/api/docintel/${seg}/${encodeURIComponent(id)}/rollback`, { version: rollback.version, changelog: note || undefined });
            toast.success(`Saved version ${created.version} from ${rollback.version}`);
            setRollback(null);
            onChanged();
            onView(created.version);
          }} />
      )}
    </div>
  );
}
