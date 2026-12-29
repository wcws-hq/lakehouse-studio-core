// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { Box, ChevronRight, File, FileText, Folder as FolderIcon, FolderOpen, Image as ImageIcon } from "lucide-react";
import { EmptyState, Spinner } from "@/components/shell";
import { cx, useFetch } from "@/components/ml/ui";
import { ArtifactPreview, type Selected } from "./ArtifactPreview";
import { ModelPanel } from "./run/ModelPanel";
import type { LoggedModel } from "./run/types";
import { ErrorState } from "./parts";
import { enc } from "./types";

type Item = { path: string; name: string; is_dir: boolean; size: number | null };
export type TreeSelection = { kind: "file"; file: Selected } | { kind: "model"; modelId: string };

const IMAGE = /\.(png|jpe?g|gif|webp)$/i;
const TEXTISH = /\.(txt|md|json|ya?ml|csv|tsv|py|log|sql)$/i;
const rowCls = "flex w-full cursor-pointer items-center gap-1.5 truncate py-1 pr-2 text-left hover:bg-[var(--hover)]";

function fileIcon(name: string) {
  const I = IMAGE.test(name) ? ImageIcon : TEXTISH.test(name) || name === "MLmodel" ? FileText : File;
  return <I size={14} className="shrink-0 text-[var(--muted)]" />;
}

function Listing({ runId, modelId, path, depth, selected, onSelect }: {
  runId: string; modelId: string | null; path: string; depth: number; selected: TreeSelection | null; onSelect: (s: TreeSelection) => void;
}) {
  const q = new URLSearchParams({ path });
  if (modelId) q.set("model_id", modelId);
  const list = useFetch<{ items: Item[] }>(`/api/experiments/runs/${enc(runId)}/artifacts?${q}`);
  const pad = { paddingLeft: 8 + depth * 16 };
  if (list.error) return <div style={pad} className="py-1 text-xs text-[var(--err)]">{list.error}</div>;
  if (!list.data) return <div style={pad} className="py-1"><Spinner size={12} /></div>;
  if (list.data.items.length === 0) return <div style={pad} className="py-1 text-xs text-[var(--muted)]">Empty</div>;
  return (
    <>
      {list.data.items.map((it) => it.is_dir
        ? <Folder key={it.path} label={it.name} depth={depth}>
            <Listing runId={runId} modelId={modelId} path={it.path} depth={depth + 1} selected={selected} onSelect={onSelect} />
          </Folder>
        : (
          <button key={it.path} type="button" style={pad} title={it.path}
            onClick={() => onSelect({ kind: "file", file: { modelId, path: it.path, size: it.size } })}
            className={cx(rowCls, selected?.kind === "file" && selected.file.modelId === modelId && selected.file.path === it.path && "bg-[var(--selected)] text-[var(--accent-text)] shadow-[inset_2px_0_0_var(--accent)]")}>
            <span className="w-3 shrink-0" />{fileIcon(it.name)}<span className="truncate">{it.name}</span>
          </button>
        ))}
    </>
  );
}

function Folder({ label, depth, children, open: forced, onToggle, icon, active, onLabel }: {
  label: string; depth: number; children: ReactNode; open?: boolean; onToggle?: (open: boolean) => void; icon?: ReactNode; active?: boolean; onLabel?: () => void;
}) {
  const [inner, setInner] = useState(false);
  const open = forced ?? inner;
  const toggle = () => { setInner(!open); onToggle?.(!open); };
  return (
    <div>
      <div style={{ paddingLeft: 8 + depth * 16 }} className={cx(rowCls, active && "bg-[var(--selected)] text-[var(--accent-text)] shadow-[inset_2px_0_0_var(--accent)]")}>
        <button type="button" aria-label={open ? `Collapse ${label}` : `Expand ${label}`} aria-expanded={open} onClick={toggle} className="shrink-0">
          <ChevronRight size={12} className={cx("text-[var(--muted)] transition-transform", open && "rotate-90")} />
        </button>
        <button type="button" onClick={onLabel ?? toggle} className="flex min-w-0 flex-1 items-center gap-1.5 truncate text-left">
          {icon ?? (open ? <FolderOpen size={14} className="shrink-0 text-[var(--muted)]" /> : <FolderIcon size={14} className="shrink-0 text-[var(--muted)]" />)}
          <span className="truncate">{label}</span>
        </button>
      </div>
      {open && children}
    </div>
  );
}

export function RunArtifacts({ runId, models, modelsError, openModel, onRegister, canRegister }: {
  runId: string; models: LoggedModel[] | null; modelsError: string | null; openModel: string | null; onRegister: (modelId: string) => void; canRegister: boolean;
}) {
  const [selection, setSelection] = useState<TreeSelection | null>(openModel ? { kind: "model", modelId: openModel } : null);
  const [expanded, setExpanded] = useState<string[]>(openModel ? [openModel] : []);
  const only = models?.length === 1 ? models[0].model_id : null;
  const active = selection ?? (only ? ({ kind: "model", modelId: only } as TreeSelection) : null);
  const model = active?.kind === "model" ? models?.find((m) => m.model_id === active.modelId) : undefined;

  const pickModel = (id: string) => { setSelection({ kind: "model", modelId: id }); setExpanded((e) => (e.includes(id) ? e : [...e, id])); };

  return (
    <div className="mt-4 grid grid-cols-[300px_minmax(0,1fr)] gap-4">
      <div className="max-h-[720px] self-start overflow-auto rounded-lg border border-[var(--line)] bg-[var(--panel)] py-1 shadow-[var(--shadow-card)]" role="tree" aria-label="Artifacts">
        {(models ?? []).map((m) => (
          <Folder key={m.model_id} label={m.name ?? m.model_id} depth={0} icon={<Box size={14} className="shrink-0 text-[var(--accent-2)]" />}
            open={expanded.includes(m.model_id)} onToggle={(o) => setExpanded((e) => (o ? [...e, m.model_id] : e.filter((x) => x !== m.model_id)))}
            active={active?.kind === "model" && active.modelId === m.model_id} onLabel={() => pickModel(m.model_id)}>
            <Listing runId={runId} modelId={m.model_id} path="" depth={1} selected={selection} onSelect={setSelection} />
          </Folder>
        ))}
        <Listing runId={runId} modelId={null} path="" depth={0} selected={selection} onSelect={setSelection} />
      </div>
      <div className="min-w-0 rounded-lg border border-[var(--line)] bg-[var(--panel)] p-4 shadow-[var(--shadow-card)]">
        {modelsError && <div className="mb-3"><ErrorState compact title="Logged models could not be loaded" message={modelsError} /></div>}
        {model ? <ModelPanel key={model.model_id} runId={runId} model={model} canRegister={canRegister} onRegister={() => onRegister(model.model_id)} />
          : active?.kind === "file" ? <ArtifactPreview runId={runId} file={active.file} />
          : <EmptyState art="folder" compact title="Select a file" description={models && models.length > 0 ? "Choose an artifact on the left to preview or download it. Select a logged model to see its schema and how to use it." : "Choose an artifact on the left to preview or download it."} />}
      </div>
    </div>
  );
}
