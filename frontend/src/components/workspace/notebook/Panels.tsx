// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { AlertCircle, ArrowLeft, Check, ChevronDown, ChevronRight, Database, Folder, Info, ListTree, MessageSquare, Plus, RefreshCw, SlidersHorizontal, SquareFunction, Star, Table2, Trash2, X, type LucideIcon } from "lucide-react";
import { api } from "@/app/lib";
import type { Catalog } from "@/components/sql/useCatalog";
import { Badge, Button, EmptyState, IconButton, IconTile, Input, SearchInput, Select, Skeleton, Spinner, Tabs, TextArea, cx, type Hue } from "@/components/shell";
import { ASSET_ICON } from "@/components/shell/assetIcons";
import type { OpenNode } from "../NodeChrome";
import { VersionPanel } from "../NodeChrome";
import { nodeHref, type NotebookContent, type NotebookWidget, type WsNode } from "../types";
import { errorMessage, formatDate } from "../ui";
import { cellTitle, relativeTime, resolveCell, showBidiControls } from "./lang";
import type { Notebook } from "./useNotebook";

const ROW = "flex h-8 w-full items-center gap-2 rounded-md px-2 text-left text-[13px] hover:bg-[var(--hover)]";
const KIND_HUE: Record<string, Hue> = { folder: "amber", notebook: "violet", query: "cyan", dashboard: "emerald", alert: "rose" };

function PanelHeader({ icon: Glyph, hue, title, onClose, children }: { icon: LucideIcon; hue: Hue; title: ReactNode; onClose: () => void; children?: ReactNode }) {
  return (
    <div className="mb-3 flex h-12 shrink-0 items-center gap-2 border-b border-[var(--divider)] px-3">
      <IconTile icon={<Glyph />} hue={hue} size="sm" />
      <h2 className="flex flex-1 items-center gap-2 text-[13px] font-semibold">{title}</h2>
      {children}
      <IconButton label="Close panel" icon={<X />} size="sm" onClick={onClose} />
    </div>
  );
}

function PanelNote({ children }: { children: ReactNode }) {
  return <div className="px-2 py-1.5 text-[var(--muted)]">{children}</div>;
}

export function TocPanel({ nb, onClose }: { nb: Notebook; onClose: () => void }) {
  const [query, setQuery] = useState("");
  const needle = query.trim().toLowerCase();
  const rows = nb.cells.map((c, i) => ({ c, i, title: cellTitle(c, i) })).filter((r) => !needle || r.title.toLowerCase().includes(needle));
  return (
    <>
      <PanelHeader icon={ListTree} hue="blue" title="Table of contents" onClose={onClose} />
      <div className="px-3 pb-2"><SearchInput value={query} onValueChange={setQuery} placeholder="Filter cells" wrapperClassName="w-full" /></div>
      <div className="min-h-0 flex-1 overflow-auto px-2 pb-3">
        {rows.map(({ c, i, title }) => (
          <button key={c.id} type="button" onClick={() => { nb.setActiveId(c.id); document.querySelector(`[data-cell="${c.id}"]`)?.scrollIntoView({ block: "center", behavior: "smooth" }); }}
            className={cx(ROW, nb.activeId === c.id && "bg-[var(--selected)]")}>
            <span className="tnum w-5 shrink-0 text-right text-[11px] text-[var(--faint)]">{i + 1}</span>
            <span className="grid w-4 shrink-0 place-items-center">
              {c.output?.error ? <AlertCircle size={14} className="text-[var(--err)]" /> : c.output ? <Check size={14} className="text-[var(--ok)]" /> : null}
            </span>
            <span className={cx("truncate", resolveCell(c).language === "markdown" && "font-semibold")}>{title}</span>
          </button>
        ))}
        {rows.length === 0 && <EmptyState compact art="search" title="No matching cells" description="Try a different word from the cell title." />}
      </div>
    </>
  );
}

type Listing = { folder: (WsNode & { breadcrumb: { id: string; name: string }[] }) | null; items: WsNode[] };

export function FilesPanel({ node, onClose }: { node: OpenNode; onClose: () => void }) {
  const [folderId, setFolderId] = useState(node.parent_id ?? "home");
  const [listing, setListing] = useState<Listing | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  useEffect(() => {
    let alive = true;
    api<Listing>(`/api/workspace/nodes?view=folder&parent=${encodeURIComponent(folderId)}&sort=kind&order=asc`)
      .then((l) => { if (alive) { setListing(l); setError(null); } }).catch((e) => alive && setError(errorMessage(e)));
    return () => { alive = false; };
  }, [folderId]);
  const needle = query.trim().toLowerCase();
  const items = (listing?.items ?? []).filter((n) => !needle || n.name.toLowerCase().includes(needle))
    .sort((a, b) => Number(b.kind === "folder") - Number(a.kind === "folder") || a.name.localeCompare(b.name));
  const folder = listing?.folder;
  return (
    <>
      <PanelHeader icon={Folder} hue="amber" title="Workspace" onClose={onClose} />
      <div className="flex items-center gap-1 px-3 pb-2">
        <IconButton label="Up one folder" icon={<ArrowLeft />} size="sm" disabled={!folder?.parent_id} onClick={() => folder?.parent_id && setFolderId(folder.parent_id)} />
        <span className="min-w-0 flex-1 truncate text-[13px] font-semibold">{folder?.name ?? ""}</span>
      </div>
      <div className="px-3 pb-2"><SearchInput value={query} onValueChange={setQuery} placeholder="Type to search" wrapperClassName="w-full" /></div>
      <div className="min-h-0 flex-1 overflow-auto px-2 pb-3">
        {error && <PanelNote><span className="text-[var(--err)]">{error}</span></PanelNote>}
        {!listing && !error && <div className="flex flex-col gap-2 px-1 pt-1">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-6" />)}</div>}
        {items.map((n) => {
          const Glyph = ASSET_ICON[n.kind] ?? Folder;
          const icon = <IconTile icon={<Glyph />} hue={KIND_HUE[n.kind] ?? "blue"} size="xs" />;
          return n.kind === "folder" ? (
            <button key={n.id} type="button" onClick={() => setFolderId(n.id)} className={ROW}>{icon}<span className="truncate">{n.name}</span></button>
          ) : (
            <Link key={n.id} href={nodeHref(n)} className={cx(ROW, n.id === node.id && "bg-[var(--selected)]")}>{icon}<span className="truncate">{n.name}</span></Link>
          );
        })}
        {listing && items.length === 0 && <EmptyState compact art={needle ? "search" : "folder"} title={needle ? "No matches" : "This folder is empty"} />}
      </div>
    </>
  );
}

export function CatalogPanel({ catalog, onInsert, onClose }: { catalog: Catalog; onInsert: (text: string) => void; onClose: () => void }) {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [columns, setColumns] = useState<Record<string, { name: string; type: string }[]>>({});
  const needle = query.trim().toLowerCase();
  const toggle = (key: string, load?: () => void) => setOpen((s) => { const n = new Set(s); if (n.has(key)) n.delete(key); else { n.add(key); load?.(); } return n; });
  return (
    <>
      <PanelHeader icon={Database} hue="cyan" title="Catalog" onClose={onClose}><IconButton label="Refresh catalog" icon={<RefreshCw />} size="sm" onClick={catalog.refresh} /></PanelHeader>
      <div className="px-3 pb-2"><SearchInput value={query} onValueChange={setQuery} placeholder="Type to search" wrapperClassName="w-full" /></div>
      <div className="min-h-0 flex-1 overflow-auto px-1 pb-3">
        {catalog.error && <PanelNote><span className="text-[var(--err)]">{catalog.error}</span></PanelNote>}
        {!catalog.error && catalog.loading && <div className="flex flex-col gap-2 px-2 pt-1">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-6" />)}</div>}
        {catalog.schemas.map((s) => {
          const tables = (catalog.tables[s] ?? []).filter((t) => !needle || t.name.toLowerCase().includes(needle) || s.toLowerCase().includes(needle));
          if (needle && tables.length === 0) return null;
          const schemaOpen = needle ? true : open.has(s);
          return (
            <div key={s}>
              <button type="button" onClick={() => toggle(s)} className={ROW}>
                {schemaOpen ? <ChevronDown size={14} className="text-[var(--muted)]" /> : <ChevronRight size={14} className="text-[var(--muted)]" />}
                <Database size={14} className="text-[var(--accent-3)]" /><span className="truncate">{s}</span>
              </button>
              {schemaOpen && tables.map((t) => {
                const key = `${s}.${t.name}`;
                const tableOpen = open.has(key);
                const qualified = s === catalog.defaultSchema ? t.name : key;
                return (
                  <div key={key}>
                    <div className="group flex h-8 items-center gap-1 rounded-md pl-5 pr-2 hover:bg-[var(--hover)]">
                      <button type="button" aria-label={tableOpen ? "Hide columns" : "Show columns"} onClick={() => toggle(key, () => catalog.columns(s, t.name).then((c) => setColumns((m) => ({ ...m, [key]: c }))))} className="text-[var(--muted)] hover:text-[var(--text)]">
                        {tableOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                      </button>
                      <button type="button" title={`Insert ${qualified}`} onClick={() => onInsert(qualified)} className="flex min-w-0 flex-1 items-center gap-1.5 text-left text-[13px]"><Table2 size={14} className="shrink-0 text-[var(--accent)]" /><span className="truncate">{t.name}</span></button>
                    </div>
                    {tableOpen && (columns[key] ?? []).map((c) => (
                      <button key={c.name} type="button" title={`Insert ${c.name}`} onClick={() => onInsert(c.name)} className="flex h-7 w-full items-center justify-between gap-2 rounded-md pl-12 pr-3 text-left text-[12px] hover:bg-[var(--hover)]">
                        <span className="truncate">{c.name}</span><span className="mono shrink-0 text-[11px] text-[var(--muted)]">{c.type}</span>
                      </button>
                    ))}
                    {tableOpen && !columns[key] && <div className="pl-12 text-[12px] text-[var(--muted)]">Loading</div>}
                  </div>
                );
              })}
            </div>
          );
        })}
        {!catalog.loading && !catalog.error && catalog.schemas.length === 0 && <EmptyState compact art="data" title="No schemas found" />}
      </div>
    </>
  );
}

type KernelVariable = { name: string; type: string; value: string };

export function VariablesPanel({ notebookId, onClose, refreshKey, onNames }: { notebookId: string; onClose: () => void; refreshKey: string; onNames: (names: string[]) => void }) {
  const [data, setData] = useState<{ running: boolean; busy: boolean; variables: KernelVariable[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const load = useCallback(async () => {
    try {
      const d = await api<{ running: boolean; busy: boolean; variables: KernelVariable[] }>(`/api/workspace/notebooks/${notebookId}/kernel/variables`);
      setData(d);
      setError(null);
      if (!d.busy) onNames(d.variables.map((v) => v.name));
    } catch (e) { setError(errorMessage(e)); }
  }, [notebookId, onNames]);
  useEffect(() => {
    // refresh whenever a cell finishes
    // eslint-disable-next-line react-hooks/set-state-in-effect
    load();
  }, [load, refreshKey]);
  const needle = filter.trim().toLowerCase();
  const vars = (data?.variables ?? []).filter((v) => !needle || v.name.toLowerCase().includes(needle) || v.type.toLowerCase().includes(needle));
  return (
    <>
      <PanelHeader icon={SquareFunction} hue="emerald" title={<>Variables {data && data.variables.length > 0 && <Badge>{data.variables.length}</Badge>}</>} onClose={onClose}>
        <IconButton label="Refresh variables" icon={<RefreshCw />} size="sm" onClick={load} />
      </PanelHeader>
      <div className="px-3 pb-2"><SearchInput value={filter} onValueChange={setFilter} placeholder="Filter by name or type" wrapperClassName="w-full" /></div>
      <div className="min-h-0 flex-1 overflow-auto px-3 pb-3">
        {error && <div role="alert" className="mb-2 rounded-md border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)]">{error}</div>}
        {!data && !error && <div className="flex flex-col gap-2 pt-1">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-6" />)}</div>}
        {data?.busy && <div className="flex items-center gap-2 rounded-md bg-[var(--info-bg)] px-3 py-2 text-[var(--accent-text)]"><Spinner size={12} />A cell is running. Variables refresh when it finishes.</div>}
        {data && !data.running && <EmptyState compact art="data" title="Kernel not started" description="Run a Python cell to define variables." />}
        {data?.running && !data.busy && vars.length === 0 && <EmptyState compact art={needle ? "search" : "data"} title={needle ? "No variables match" : "No variables yet"} description={needle ? undefined : "Variables defined by your Python cells appear here."} />}
        {vars.map((v) => (
          <div key={v.name} className="border-b border-[var(--divider)] py-1.5">
            <button type="button" onClick={() => setOpen(open === v.name ? null : v.name)} className="flex w-full items-center gap-2 rounded-md px-1 py-0.5 text-left text-[13px] hover:bg-[var(--hover)]">
              {open === v.name ? <ChevronDown size={13} className="shrink-0 text-[var(--muted)]" /> : <ChevronRight size={13} className="shrink-0 text-[var(--muted)]" />}
              <span className="mono min-w-0 truncate text-[var(--accent-text)]">{v.name}</span><span className="ml-auto max-w-[45%] shrink-0 truncate"><Badge>{v.type}</Badge></span>
            </button>
            {open === v.name && <pre className="mono mt-1.5 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-md bg-[var(--surface-2)] p-2 text-[12px] shadow-[inset_0_0_0_1px_var(--line)]">{showBidiControls(v.value)}</pre>}
          </div>
        ))}
      </div>
    </>
  );
}

export function InfoPanel({ node, content, onClose, onStar, onShare }: { node: OpenNode; content: NotebookContent; onClose: () => void; onStar: () => void; onShare: () => void }) {
  const size = useMemo(() => new Blob([JSON.stringify(content)]).size, [content]);
  const row = (label: string, value: ReactNode) => <div className="grid grid-cols-[88px_1fr] gap-2 py-1"><span className="text-[var(--muted)]">{label}</span><span className="min-w-0 break-words">{value}</span></div>;
  return (
    <>
      <PanelHeader icon={Info} hue="blue" title="Notebook details" onClose={onClose} />
      <div className="min-h-0 flex-1 overflow-auto px-3 pb-4 text-[13px]">
        <div className="flex items-start gap-2 pb-1">
          <h3 className="flex-1 break-words text-[16px] font-semibold">{node.name}</h3>
          <IconButton label={node.starred ? "Remove from favorites" : "Add to favorites"} icon={<Star fill={node.starred ? "currentColor" : "none"} />} size="sm" className={node.starred ? "text-[var(--warn)]!" : undefined} onClick={onStar} />
        </div>
        <div className="break-words pb-3 text-[var(--muted)]">{node.path}</div>
        <div className="border-t border-[var(--divider)] pt-3">
          <div className="pb-1 font-semibold">About this notebook</div>
          {row("Owner", node.owner)}
          {row("Created", formatDate(node.created_at))}
          {row("Last modified", formatDate(node.updated_at))}
          {row("Language", <Badge tone={content.language === "sql" ? "cyan" : "info"}>{content.language === "sql" ? "SQL" : "Python"}</Badge>)}
          {row("Size", `${(size / 1024).toFixed(2)} KB`)}
          {row("Cells", String(content.cells.length))}
        </div>
        <div className="mt-3 border-t border-[var(--divider)] pt-3">
          <div className="pb-1 font-semibold">Permissions</div>
          <div className="flex items-center gap-2 py-1">
            <Avatar name={node.owner} /><span className="min-w-0 flex-1 truncate">{node.owner}</span><Badge tone="info">Can Manage</Badge>
          </div>
          <Button className="mt-2" onClick={onShare}>Share</Button>
        </div>
      </div>
    </>
  );
}

export function Avatar({ name }: { name: string }) {
  return <span aria-hidden className="grid size-6 shrink-0 place-items-center rounded-full bg-[var(--accent-2-bg)] text-[11px] font-semibold uppercase text-[var(--accent-2)] shadow-[inset_0_0_0_1px_var(--accent-2-line)]">{name.slice(0, 1) || "?"}</span>;
}

export function CommentsPanel({ nb, onClose }: { nb: Notebook; onClose: () => void }) {
  const [tab, setTab] = useState<"open" | "resolved">("open");
  const [text, setText] = useState("");
  const comments = nb.comments.filter((c) => c.resolved === (tab === "resolved"));
  const cells = nb.cells;
  const target = nb.activeId ?? cells[0]?.id;
  const post = () => { if (text.trim() && target) { void nb.addComment(target, text.trim()); setText(""); setTab("open"); } };
  return (
    <>
      <PanelHeader icon={MessageSquare} hue="rose" title="Comments" onClose={onClose} />
      <div className="px-3 pb-2">
        <Tabs value={tab} onChange={setTab} tabs={[{ value: "open", label: "Open" }, { value: "resolved", label: "Resolved" }]} />
      </div>
      <div className="min-h-0 flex-1 overflow-auto px-3 pb-3">
        {comments.length === 0 && (
          <EmptyState compact art="list" title={tab === "open" ? "No comments yet" : "No resolved comments"} description={tab === "open" ? "Write a comment below. It is attached to the selected cell." : undefined} />
        )}
        {comments.map((m) => {
          const index = cells.findIndex((c) => c.id === m.cell_id);
          return (
            <div key={m.id} className="mb-2 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-2.5">
              <div className="flex items-center gap-2 text-[12px] text-[var(--muted)]">
                <Avatar name={m.author} />
                <span className="font-semibold text-[var(--text)]">{m.author}</span><span>{relativeTime(m.created_at)}</span>
                <button type="button" disabled={index < 0} onClick={() => { nb.setActiveId(m.cell_id); document.querySelector(`[data-cell="${m.cell_id}"]`)?.scrollIntoView({ block: "center", behavior: "smooth" }); }} className="ml-auto rounded-md hover:text-[var(--link)] disabled:opacity-50">{index < 0 ? "Cell deleted" : `Cell ${index + 1}`}</button>
              </div>
              <p className="my-2 whitespace-pre-wrap break-words">{m.text}</p>
              <div className="flex gap-3">
                <Button variant="link" onClick={() => void nb.resolveComment(m.id, !m.resolved)}>{m.resolved ? "Reopen" : "Resolve"}</Button>
                <Button variant="link" onClick={() => void nb.deleteComment(m.id)}>Delete</Button>
              </div>
            </div>
          );
        })}
      </div>
      <div className="border-t border-[var(--divider)] p-3">
        <TextArea value={text} onChange={(e) => setText(e.target.value)} placeholder={target ? `Comment on Cell ${cells.findIndex((c) => c.id === target) + 1}` : "Comment"} rows={3}
          onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) post(); }} className="resize-none!" />
        <div className="mt-2 flex justify-end"><Button variant="primary" disabled={!text.trim()} onClick={post}>Comment</Button></div>
      </div>
    </>
  );
}

export function ParametersPanel({ nb, onClose, onAdd, onEdit }: { nb: Notebook; onClose: () => void; onAdd: () => void; onEdit: (w: NotebookWidget) => void }) {
  const widgets = nb.content?.widgets ?? [];
  return (
    <>
      <PanelHeader icon={SlidersHorizontal} hue="amber" title="Parameters" onClose={onClose}><IconButton label="Add parameter" icon={<Plus />} size="sm" onClick={onAdd} /></PanelHeader>
      <div className="min-h-0 flex-1 overflow-auto px-3 pb-3">
        {widgets.length === 0 && (
          <EmptyState compact art="list" title="No parameters" description={<>Add one here or create it in Python with <code className="mono rounded bg-[var(--surface-4)] px-1">dbutils.widgets.text(&quot;name&quot;, &quot;default&quot;)</code>. SQL cells read it as <code className="mono rounded bg-[var(--surface-4)] px-1">:name</code>.</>}
            action={<Button size="sm" icon={<Plus />} onClick={onAdd}>Add parameter</Button>} />
        )}
        {widgets.map((w) => (
          <div key={w.name} className="mb-2 flex items-center gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-2.5">
            <div className="min-w-0 flex-1"><div className="truncate font-semibold">{w.name}</div><div className="truncate text-[12px] text-[var(--muted)]">{w.type}, value: {w.value || "(empty)"}</div></div>
            <Button size="sm" onClick={() => onEdit(w)}>Edit</Button>
            <IconButton label={`Remove ${w.name}`} icon={<Trash2 />} size="sm" onClick={() => nb.mutate((c) => ({ ...c, widgets: (c.widgets ?? []).filter((x) => x.name !== w.name) }))} />
          </div>
        ))}
      </div>
    </>
  );
}

export function VersionsPanel({ nb, id, onClose }: { nb: Notebook; id: string; onClose: () => void }) {
  return (
    <VersionPanel<NotebookContent> nodeId={id} onClose={onClose} beforeSnapshot={nb.flush} onRestore={nb.replaceContent}
      preview={(c) => (
        <div className="flex flex-col gap-2">
          {c.cells.map((cell, i) => (
            <div key={cell.id ?? i}>
              <div className="mb-1 text-[var(--muted)]">Cell {i + 1} · {cell.language}</div>
              <pre className="mono whitespace-pre-wrap break-words rounded-md bg-[var(--surface-2)] p-2 shadow-[inset_0_0_0_1px_var(--line)]">{cell.source || " "}</pre>
            </div>
          ))}
        </div>
      )} />
  );
}

export function WidgetBar({ widgets, onChange }: { widgets: NotebookWidget[]; onChange: (name: string, value: string) => void }) {
  if (widgets.length === 0) return null;
  return (
    <div className="mb-4 flex flex-wrap items-end gap-4 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] px-4 py-3 shadow-[var(--shadow-card)]" aria-label="Notebook parameters">
      <div className="flex h-8 items-center gap-2 text-[12px] font-semibold uppercase tracking-wide text-[var(--accent-5)]"><SlidersHorizontal size={14} />Parameters</div>
      {widgets.map((w) => (
        <div key={w.name} role="group" aria-label={w.label || w.name} className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">
          {w.label || w.name}
          {w.type === "dropdown" ? (
            <Select value={w.value} onChange={(v) => onChange(w.name, v)} options={(w.choices ?? []).map((c) => ({ value: c, label: c }))} className="min-w-[160px]" />
          ) : w.type === "multiselect" ? (
            <div className="flex min-h-8 flex-wrap items-center gap-x-3 gap-y-1 rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-3 py-1 text-[13px] text-[var(--text)]">
              {(w.choices ?? []).map((c) => {
                const chosen = w.value.split(",");
                return (
                  <label key={c} className="flex items-center gap-1.5">
                    <input type="checkbox" checked={chosen.includes(c)} className="accent-[var(--accent)]"
                      onChange={(e) => onChange(w.name, (w.choices ?? []).filter((x) => (x === c ? e.target.checked : chosen.includes(x))).join(","))} />{c}
                  </label>
                );
              })}
            </div>
          ) : (
            <>
              <Input value={w.value} list={w.type === "combobox" ? `wl-${w.name}` : undefined} onChange={(e) => onChange(w.name, e.target.value)} aria-label={w.name} wrapperClassName="min-w-[160px]" />
              {w.type === "combobox" && <datalist id={`wl-${w.name}`}>{(w.choices ?? []).map((c) => <option key={c} value={c} />)}</datalist>}
            </>
          )}
        </div>
      ))}
    </div>
  );
}
