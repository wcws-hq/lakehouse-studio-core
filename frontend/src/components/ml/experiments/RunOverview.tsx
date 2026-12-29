// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState, type ReactNode } from "react";
import Link from "next/link";
import { Clock, Copy, Database, Gauge, Pencil, Plus, Timer, Trash2, User } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Dialog, IconButton, Input, SearchInput, TextArea, copyText, toast, type Hue } from "@/components/shell";
import { TagPill, fmtDuration, fmtNum, linkCls } from "@/components/ml/ui";
import { formatDate, timeAgo } from "@/components/workspace/ui";
import { Card, RunStatus, StatTile } from "./parts";
import { DatasetDialog } from "./run/DatasetDialog";
import { SYSTEM_PREFIX, type RunExtras } from "./run/types";
import { enc, type RunDetailData } from "./types";

const KEY_METRIC_HUES: Hue[] = ["blue", "violet", "cyan", "emerald"];
const MAX_KEY_METRICS = 4;
const TH = "sticky top-0 border-b border-[var(--line)] bg-[var(--raised)] px-4 py-2 text-left text-[12px] font-semibold tracking-wide text-[var(--muted)]";
const TD = "border-b border-[var(--divider)] px-4 py-2 align-top break-all";

function Detail({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[160px_minmax(0,1fr)] gap-x-4 border-b border-[var(--divider)] px-4 py-2.5 last:border-b-0 max-sm:grid-cols-1">
      <dt className="text-[var(--muted)]">{label}</dt>
      <dd className="min-w-0 break-words">{children ?? "-"}</dd>
    </div>
  );
}

function CopyId({ value }: { value: string }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <span className="mono text-xs">{value}</span>
      <IconButton size="sm" label="Copy run ID" icon={<Copy />} onClick={() => { void copyText(value, "ID"); }} />
    </span>
  );
}

function PairTable({ rows, head, empty, format }: { rows: [string, string | number][]; head: [string, string]; empty: string; format?: (v: string | number) => string }) {
  if (rows.length === 0) return <div className="px-4 py-8 text-center text-[var(--muted)]">{empty}</div>;
  return (
    <div className="max-h-[420px] overflow-auto">
      <table className="w-full border-separate border-spacing-0 text-[13px]">
        <thead><tr><th className={`${TH} w-1/2`}>{head[0]}</th><th className={TH}>{head[1]}</th></tr></thead>
        <tbody>{rows.map(([k, v]) => <tr key={k} className="hover:bg-[var(--hover)]"><td className={TD}>{k}</td><td className={`${TD} tnum`}>{format ? format(v) : v}</td></tr>)}</tbody>
      </table>
    </div>
  );
}

function PairCard({ title, rows, head, searchLabel, empty, noMatch, format }: { title: string; rows: [string, string | number][]; head: [string, string]; searchLabel: string; empty: string; noMatch: string; format?: (v: string | number) => string }) {
  const [q, setQ] = useState("");
  const shown = rows.filter(([k, v]) => `${k} ${v}`.toLowerCase().includes(q.trim().toLowerCase()));
  return (
    <Card title={title} count={rows.length}>
      {rows.length > 0 && <div className="px-4 py-3"><SearchInput value={q} onValueChange={setQ} placeholder={searchLabel} aria-label={searchLabel} wrapperClassName="w-full" /></div>}
      <PairTable rows={shown} head={head} empty={rows.length === 0 ? empty : noMatch} format={format} />
    </Card>
  );
}

function TagsDialog({ run, onClose, onSaved }: { run: RunDetailData; onClose: () => void; onSaved: () => void }) {
  const [draft, setDraft] = useState<Record<string, string>>(run.tags);
  const [key, setKey] = useState("");
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const keyTaken = key.trim() !== "" && key.trim() in draft;

  function stage() {
    if (!key.trim() || keyTaken) return;
    setDraft({ ...draft, [key.trim()]: value });
    setKey(""); setValue("");
  }

  async function save() {
    setBusy(true);
    try {
      const pending = key.trim() && !keyTaken ? { ...draft, [key.trim()]: value } : draft;
      for (const k of Object.keys(run.tags)) if (!(k in pending)) await api(`/api/experiments/runs/${enc(run.run_id)}/tags/${enc(k)}`, { method: "DELETE" });
      for (const [k, v] of Object.entries(pending)) if (run.tags[k] !== v) await api(`/api/experiments/runs/${enc(run.run_id)}/tags`, { method: "PUT", body: JSON.stringify({ key: k, value: v }) });
      toast.success("Tags saved");
      onSaved(); onClose();
    } catch (e) { toast.error(e); setBusy(false); }
  }

  return (
    <Dialog title="Edit tags" onClose={() => { if (!busy) onClose(); }} width={560} footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" onClick={save} loading={busy}>Save tags</Button></>}>
      <div className="space-y-3">
        <div className="flex items-start gap-2">
          <Input aria-label="Tag key" wrapperClassName="w-[200px]" placeholder="Key" value={key} onChange={(e) => setKey(e.target.value)} invalid={keyTaken} />
          <Input aria-label="Tag value" wrapperClassName="min-w-0 flex-1" placeholder="Value" value={value} onChange={(e) => setValue(e.target.value)} onKeyDown={(e) => e.key === "Enter" && stage()} />
          <Button icon={<Plus />} onClick={stage} disabled={!key.trim() || keyTaken}>Add</Button>
        </div>
        {keyTaken && <div className="text-xs text-[var(--err)]">A tag with this key already exists. Edit its value below.</div>}
        {Object.keys(draft).length === 0 ? <div className="py-3 text-[var(--muted)]">This run has no tags.</div> : (
          <ul className="max-h-64 space-y-2 overflow-auto">
            {Object.entries(draft).sort(([a], [b]) => a.localeCompare(b)).map(([k, v]) => (
              <li key={k} className="flex items-center gap-2">
                <span className="w-[200px] shrink-0 truncate" title={k}>{k}</span>
                <Input aria-label={`Value of ${k}`} wrapperClassName="min-w-0 flex-1" value={v} onChange={(e) => setDraft({ ...draft, [k]: e.target.value })} />
                <IconButton label={`Remove tag ${k}`} icon={<Trash2 />} onClick={() => { const { [k]: _gone, ...rest } = draft; void _gone; setDraft(rest); }} />
              </li>
            ))}
          </ul>
        )}
      </div>
    </Dialog>
  );
}

function Description({ run, onChanged }: { run: RunDetailData; onChanged: () => void }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(run.note);
  const [busy, setBusy] = useState(false);

  async function save() {
    setBusy(true);
    try { await api(`/api/experiments/runs/${enc(run.run_id)}`, { method: "PATCH", body: JSON.stringify({ note: text }) }); toast.success("Description saved"); setEditing(false); onChanged(); } catch (e) { toast.error(e); }
    setBusy(false);
  }

  return (
    <Card title="Description" actions={!editing && <IconButton size="sm" label="Edit description" icon={<Pencil />} onClick={() => { setText(run.note); setEditing(true); }} />}>
      <div className="px-4 py-3">
        {editing ? (
          <div>
            <TextArea aria-label="Description" autoFocus rows={5} value={text} onChange={(e) => setText(e.target.value)} placeholder="Add a description for this run" />
            <div className="mt-2 flex gap-2">
              <Button variant="primary" loading={busy} onClick={save}>Save</Button>
              <Button disabled={busy} onClick={() => setEditing(false)}>Cancel</Button>
            </div>
          </div>
        ) : run.note ? <p className="whitespace-pre-wrap break-words">{run.note}</p> : (
          <button type="button" className={linkCls} onClick={() => { setText(""); setEditing(true); }}>Add description</button>
        )}
      </div>
    </Card>
  );
}

export function RunOverview({ run, extras, extrasError, onChanged, onOpenModel }: { run: RunDetailData; extras: RunExtras | null; extrasError: string | null; onChanged: () => void; onOpenModel: (modelId: string) => void }) {
  const [editTags, setEditTags] = useState(false);
  const [dataset, setDataset] = useState<number | null>(null);
  const params = useMemo(() => Object.entries(run.params).sort(([a], [b]) => a.localeCompare(b)), [run.params]);
  const metrics = useMemo(() => Object.entries(run.metrics).sort(([a], [b]) => a.localeCompare(b)), [run.metrics]);
  const keyMetrics = useMemo(() => metrics.filter(([k]) => !k.startsWith(SYSTEM_PREFIX)).slice(0, MAX_KEY_METRICS), [metrics]);
  const tags = Object.entries(run.tags).sort(([a], [b]) => a.localeCompare(b));

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatTile icon={<Gauge />} hue="emerald" label="Status"><RunStatus status={run.status} /></StatTile>
        <StatTile icon={<Timer />} hue="cyan" label="Duration"><span className="tnum">{fmtDuration(run.duration_ms)}</span></StatTile>
        <StatTile icon={<Clock />} hue="blue" label="Started" title={formatDate(run.start_time)}>{run.start_time ? timeAgo(run.start_time) : "-"}</StatTile>
        <StatTile icon={<User />} hue="violet" label="Created by" title={run.user ?? undefined}>{run.user ?? "-"}</StatTile>
      </div>
      {keyMetrics.length > 0 && (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4" aria-label="Key metrics">
          {keyMetrics.map(([k, v], i) => (
            <StatTile key={k} icon={<Gauge />} hue={KEY_METRIC_HUES[i % KEY_METRIC_HUES.length]} label={k} title={k}><span className="tnum">{fmtNum(v)}</span></StatTile>
          ))}
        </div>
      )}

      <Card title="About this run">
        <dl>
          <Detail label="Created at">{run.start_time ? `${formatDate(run.start_time)} (${timeAgo(run.start_time)})` : "-"}</Detail>
          <Detail label="Experiment ID"><Link href={`/experiments/${run.experiment_id}`} className={linkCls}>{run.experiment_id}</Link></Detail>
          <Detail label="Run ID"><CopyId value={run.run_id} /></Detail>
          <Detail label="Datasets used">
            {extrasError ? <span className="text-[var(--err)]">{extrasError}</span> : !extras ? <span className="text-[var(--muted)]">Loading...</span> : extras.datasets.length === 0 ? (
              <span className="text-[var(--muted)]">None. Log inputs with <span className="mono">mlflow.log_input()</span>.</span>
            ) : (
              <div className="flex flex-wrap gap-2">
                {extras.datasets.map((d, i) => (
                  <button key={`${d.name}-${d.digest}`} type="button" onClick={() => setDataset(i)} title="View dataset details"
                    className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-[var(--accent-line)] bg-[var(--accent-bg)] px-2 py-0.5 text-xs leading-[18px] text-[var(--text)] hover:border-[var(--accent)]">
                    <Database size={12} className="text-[var(--accent-text)]" />{d.name} ({d.digest}){d.context ? <span className="text-[var(--muted)]">{d.context}</span> : null}
                  </button>
                ))}
              </div>
            )}
          </Detail>
          <Detail label="Tags">
            <div className="flex flex-wrap items-center gap-2">
              {tags.map(([k, v]) => <TagPill key={k} k={k} v={v} />)}
              <button type="button" onClick={() => setEditTags(true)} className={`${linkCls} inline-flex items-center gap-1`}><Pencil size={12} />{tags.length ? "Edit tags" : "Add tags"}</button>
            </div>
          </Detail>
          <Detail label="Source">{run.source ? <span>{run.source}{run.source_type ? <span className="text-[var(--muted)]"> ({run.source_type.toLowerCase()})</span> : null}</span> : "-"}</Detail>
          <Detail label="Logged models">
            {extrasError ? "-" : !extras ? <span className="text-[var(--muted)]">Loading...</span> : extras.models.length === 0 ? <span className="text-[var(--muted)]">None</span> : (
              <div className="flex flex-wrap gap-x-4 gap-y-1">{extras.models.map((m) => <button key={m.model_id} type="button" className={linkCls} onClick={() => onOpenModel(m.model_id)}>{m.name ?? m.model_id}</button>)}</div>
            )}
          </Detail>
          <Detail label="Registered models">
            {extrasError ? "-" : !extras ? <span className="text-[var(--muted)]">Loading...</span> : extras.registered.length === 0 ? <span className="text-[var(--muted)]">None</span> : (
              <div className="flex flex-wrap gap-x-4 gap-y-1">{extras.registered.map((v) => <Link key={`${v.name}-${v.version}`} className={linkCls} href={`/models/${enc(v.name)}/versions/${v.version}`}>{v.name} v{v.version}</Link>)}</div>
            )}
          </Detail>
          <Detail label="Artifact location"><span className="mono break-all text-xs">{run.artifact_uri}</span></Detail>
        </dl>
      </Card>

      <Description run={run} onChanged={onChanged} />

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <PairCard title="Parameters" rows={params} head={["Parameter", "Value"]} searchLabel="Search parameters" empty="No parameters were logged for this run." noMatch="No parameters match your search." />
        <PairCard title="Metrics" rows={metrics} head={["Metric", "Latest value"]} searchLabel="Search metrics" empty="No metrics were logged for this run." noMatch="No metrics match your search." format={(v) => fmtNum(Number(v))} />
      </div>

      {editTags && <TagsDialog run={run} onClose={() => setEditTags(false)} onSaved={onChanged} />}
      {dataset !== null && extras && <DatasetDialog dataset={extras.datasets[dataset]} onClose={() => setDataset(null)} />}
    </div>
  );
}
