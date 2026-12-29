// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { FileSearch, RefreshCw, Search } from "lucide-react";
import { LearnMore } from "@/components/help/LearnMore";
import { Button, Chip, EmptyState, IconButton, Select, type SortState } from "@/components/shell";
import { ExportMenu } from "@/components/export";
import { useDocAccess, useFetch } from "../api";
import { useProjectCtx } from "../ProjectShell";
import { Kbd, LoadError, Notice, statusLabel } from "../ui";
import type { DocMeta, DocumentRow, Page, QueueRecord } from "../types";
import { BulkBar } from "./BulkBar";
import { DeleteDialog } from "./DeleteDialog";
import { DocumentTable, documentFrame, sortRows } from "./DocumentTable";
import { AddDocuments, DropOverlay, hasDefaults, useFileDrop } from "./Dropzone";
import { FilterInput } from "./FilterInput";
import { RerunDialog } from "./RerunDialog";
import { UploadQueue } from "./UploadQueue";
import { UrlDialog } from "./UrlDialog";
import { VolumeDialog } from "./VolumeDialog";
import { PAGE_SIZE, hasFilters, listQuery, useInboxFilters, useInitialVolume, useLivePage } from "./useInbox";
import { useDocActions } from "./useDocActions";
import { useUploadRules, useUploads } from "./useUploads";

const STATUS_CHIPS: { value: string; label: string }[] = [
  { value: "", label: "All" }, { value: "parsing", label: "Parsing" }, { value: "parsed", label: "Parsed" }, { value: "failed", label: "Failed" }, { value: "stored", label: "Stored" },
];
const OUTCOMES = ["approved", "review", "rejected", "routed", "none"];
const NO_SELECTION: ReadonlySet<string> = new Set();

/** A document is still changing while it parses or while its newest run waits or runs. */
function stillWorking(page: Page<DocumentRow>): boolean {
  return page.items.some((d) => d.status === "parsing" || d.latest?.status === "queued" || d.latest?.status === "running");
}

/**
 * The Documents tab of a project: add documents (files, drag and drop anywhere, a volume path, a URL), follow the upload queue, filter, sort and select
 * documents, process or re-run them in bulk, export the table and open any document. Filters live in the URL; the list refreshes every 3 seconds while a
 * document is parsing or processing (never in a hidden tab).
 */
export function DocumentsInbox() {
  const { project, reload: reloadProject } = useProjectCtx();
  const access = useDocAccess();
  const canRun = !!access?.run;
  const canManage = !!access?.manage;
  const { filters, update, clear } = useInboxFilters();
  const initialVolume = useInitialVolume();

  const meta = useFetch<DocMeta>("/api/docintel/meta");
  const rules = useUploadRules(meta.data, project.settings.max_file_mb);
  const queues = useFetch<Page<QueueRecord>>(`/api/docintel/queues?project_id=${encodeURIComponent(project.id)}`);
  const queueNames = useMemo(() => new Map((queues.data?.items ?? []).map((q) => [q.id, q.name])), [queues.data]);
  const queueName = useCallback((id: string) => queueNames.get(id) ?? id, [queueNames]);

  const query = listQuery(filters).toString();
  const list = useLivePage<Page<DocumentRow>>(`/api/docintel/projects/${encodeURIComponent(project.id)}/documents?${query}`, stillWorking);
  const { reload: reloadList } = list;
  const reloadAll = useCallback(() => { reloadList(); reloadProject(); }, [reloadList, reloadProject]);
  const rows = useMemo(() => list.data?.items ?? [], [list.data]);
  const total = list.data?.total ?? 0;

  const [sort, setSort] = useState<SortState | null>({ key: "uploaded", dir: "desc" });
  const shown = useMemo(() => sortRows(rows, sort), [rows, sort]);
  const rowsById = useMemo(() => new Map(rows.map((r) => [r.id, r])), [rows]);
  const knownIds = useMemo(() => new Set(rows.map((r) => r.id)), [rows]);

  // Selection belongs to one page of one filter set: it is ignored as soon as the query changes.
  const [sel, setSel] = useState<{ key: string; ids: ReadonlySet<string> }>({ key: "", ids: NO_SELECTION });
  const selected = sel.key === query ? sel.ids : NO_SELECTION;
  const selectedRows = useMemo(() => shown.filter((r) => selected.has(r.id)), [shown, selected]);
  const toggle = useCallback((id: string) => setSel((cur) => {
    const next = new Set(cur.key === query ? cur.ids : NO_SELECTION);
    if (!next.delete(id)) next.add(id);
    return { key: query, ids: next };
  }), [query]);
  const toggleAll = useCallback((on: boolean) => setSel({ key: query, ids: on ? new Set(shown.map((r) => r.id)) : NO_SELECTION }), [query, shown]);

  const [processAfter, setProcessAfter] = useState(() => hasDefaults(project));
  const uploads = useUploads({ projectId: project.id, rules, processAfter, knownIds, onSettled: reloadAll });
  const { enqueue, enqueueAndWait, remove: removeUpload } = uploads;
  const addFiles = useCallback((files: File[]) => { enqueue(files.map((file) => ({ kind: "file", file }))); }, [enqueue]);
  const addVolumePaths = useCallback((paths: string[]) => { enqueue(paths.map((path) => ({ kind: "volume", path }))); }, [enqueue]);
  const addUrl = useCallback(async (url: string): Promise<string | null> => {
    const item = await enqueueAndWait({ kind: "url", url });
    if (item.state === "uploaded") return null;
    removeUpload(item.id);
    return item.state === "canceled" ? "The download was canceled." : item.error ?? "The document could not be added.";
  }, [enqueueAndWait, removeUpload]);

  const [volumeStart, setVolumeStart] = useState<{ initial: string | null } | null>(() => (initialVolume ? { initial: initialVolume } : null));
  const [urlOpen, setUrlOpen] = useState(false);
  const [rerun, setRerun] = useState<DocumentRow[] | null>(null);
  const [deleting, setDeleting] = useState<DocumentRow[] | null>(null);
  const [starting, setStarting] = useState(false);
  const actions = useDocActions(project.id, reloadAll);
  const dialogOpen = !!(volumeStart || urlOpen || rerun || deleting);
  const dragging = useFileDrop(canRun && !dialogOpen, addFiles);

  const searchRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey) return;
      if ((e.target as HTMLElement | null)?.closest("input, textarea, select, [contenteditable], .monaco-editor") || document.querySelector("[role=dialog]")) return;
      e.preventDefault();
      searchRef.current?.focus();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  async function processSelected() {
    setStarting(true);
    try {
      if (await actions.start(selectedRows)) setSel({ key: query, ids: NO_SELECTION });
    } finally {
      setStarting(false);
    }
  }

  const filtered = hasFilters(filters);
  const loaded = list.data !== null;
  const emptyProject = loaded && total === 0 && !filtered && uploads.items.length === 0;
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const first = total === 0 ? 0 : (filters.page - 1) * PAGE_SIZE + 1;
  const last = Math.min(total, filters.page * PAGE_SIZE);
  const frame = () => (shown.length > 0 ? documentFrame(shown, queueName) : null);
  const selectedFrame = () => (selectedRows.length > 0 ? documentFrame(selectedRows, queueName) : null);

  const emptyRows = filtered ? (
    <EmptyState compact art="search" title="No documents match these filters" description="Try a different search or remove a filter."
      action={<Button onClick={clear}>Clear filters</Button>} />
  ) : total > 0 ? (
    <EmptyState compact art="list" title="This page has no documents" description="Documents were removed since you opened this page."
      action={<Button onClick={() => update({ page: 1 })}>Go to the first page</Button>} />
  ) : (
    <EmptyState compact art="list" title="No documents yet" description="Documents appear here as soon as they are stored." />
  );

  return (
    <div className="flex flex-col gap-4">
      {dragging && <DropOverlay projectName={project.name} />}
      {access && !access.run && <Notice tone="info">Your role can browse documents but not add or process them.</Notice>}

      {(loaded || list.error) && (
        <AddDocuments big={emptyProject} project={project} rules={rules} canRun={canRun} processAfter={processAfter} onProcessAfter={setProcessAfter}
          onFiles={addFiles} onVolume={() => setVolumeStart({ initial: null })} onUrl={() => setUrlOpen(true)} learnMore={<LearnMore doc="docintel" anchor="documents-and-parsing" />} />
      )}
      {uploads.items.length > 0 && (
        <UploadQueue items={uploads.items} projectId={project.id} rowsById={rowsById} busy={uploads.busy} onCancel={uploads.cancel} onCancelAll={uploads.cancelAll}
          onRetry={uploads.retry} onRetryFailed={uploads.retryFailed} onRemove={uploads.remove} onClear={uploads.clearFinished} />
      )}

      {!emptyProject && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <FilterInput inputRef={searchRef} value={filters.q} onCommit={(q) => update({ q })} label="Search file names" placeholder="Search file names"
              leading={<Search />} hint={<Kbd>/</Kbd>} className="w-[240px]" />
            <FilterInput value={filters.language} onCommit={(language) => update({ language })} label="Language code" placeholder="Language (en)" className="w-[130px]" />
            <FilterInput value={filters.label} onCommit={(label) => update({ label })} label="Class contains" placeholder="Class contains" className="w-[160px]" />
            <Select value={filters.outcome} onChange={(outcome) => update({ outcome })} aria-label="Decision" className="w-[150px]"
              options={[{ value: "", label: "Any decision" }, ...OUTCOMES.map((o) => ({ value: o, label: statusLabel(o) }))]} />
            <div className="flex-1" />
            <span className="text-[12px] text-[var(--muted)]" role="status">{loaded ? `${total.toLocaleString()} ${total === 1 ? "document" : "documents"}` : ""}</span>
            <IconButton label="Refresh the list" icon={<RefreshCw />} onClick={reloadAll} />
            <ExportMenu frame={frame} fileName={project.name} subject="documents" disabled={shown.length === 0} />
            <LearnMore doc="docintel" anchor="documents-and-parsing" />
          </div>
          <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Quick filters">
            {STATUS_CHIPS.map((c) => <Chip key={c.value || "all"} selected={filters.status === c.value} onClick={() => update({ status: c.value })}>{c.label}</Chip>)}
            <Chip selected={filters.review} icon={<FileSearch />} onClick={() => update({ review: !filters.review })}>Needs review</Chip>
            {filtered && <Button size="sm" variant="ghost" onClick={clear}>Clear filters</Button>}
          </div>

          <BulkBar count={selectedRows.length} fileName={project.name} canRun={canRun} canManage={canManage} busy={starting} frame={selectedFrame}
            onProcess={() => void processSelected()} onRerun={() => setRerun(selectedRows)} onDelete={() => setDeleting(selectedRows)} onClear={() => setSel({ key: query, ids: NO_SELECTION })} />

          {list.error && !loaded ? (
            <LoadError title="The documents could not be loaded" message={list.error} onRetry={reloadAll} />
          ) : (
            <div className="flex flex-col gap-2">
              {list.error && <Notice tone="err">The list could not be refreshed: {list.error} <Button size="sm" variant="link" onClick={reloadAll}>Retry</Button></Notice>}
              <div aria-busy={list.stale} className={list.stale ? "overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)] opacity-60 transition-opacity" : "overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)] transition-opacity"}>
                <DocumentTable rows={shown} loading={!loaded} projectId={project.id} queueName={queueName} selected={selected} onToggle={toggle} onToggleAll={toggleAll}
                  sort={sort} onSort={setSort} canRun={canRun} canManage={canManage} onRerun={(d) => setRerun([d])} onDelete={(d) => setDeleting([d])} empty={emptyRows} />
                {loaded && total > 0 && (
                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--divider)] px-3 py-2 text-[13px]">
                    <span className="tabular-nums text-[var(--muted)]" role="status">Showing {first.toLocaleString()} to {last.toLocaleString()} of {total.toLocaleString()}</span>
                    <nav aria-label="Pages" className="flex items-center gap-2">
                      <Button size="sm" disabled={filters.page <= 1} onClick={() => update({ page: filters.page - 1 })}>Previous</Button>
                      <span className="tabular-nums text-[var(--muted)]">Page {filters.page} of {pages}</span>
                      <Button size="sm" disabled={filters.page >= pages} onClick={() => update({ page: filters.page + 1 })}>Next</Button>
                    </nav>
                  </div>
                )}
              </div>
            </div>
          )}
        </>
      )}

      {volumeStart && <VolumeDialog rules={rules} canRun={canRun} initial={volumeStart.initial} onClose={() => setVolumeStart(null)} onAdd={addVolumePaths} />}
      {urlOpen && <UrlDialog canRun={canRun} register={addUrl} onClose={() => setUrlOpen(false)} />}
      {rerun && (
        <RerunDialog docs={rerun} projectId={project.id} canRun={canRun} onClose={() => setRerun(null)}
          onRun={async (choice) => { const ok = await actions.start(rerun, choice); if (ok) setSel({ key: query, ids: NO_SELECTION }); return ok; }} />
      )}
      {deleting && <DeleteDialog docs={deleting} onClose={() => setDeleting(null)} onConfirm={async () => { await actions.remove(deleting); }} />}
    </div>
  );
}
