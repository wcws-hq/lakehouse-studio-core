// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Document viewer contract (shared with the review screen):
 *
 *   export function DocumentViewer(props: {
 *     documentId: string; projectId: string;
 *     runId?: string | null;           // default: the newest process run of the document that was not a dry run
 *     mode?: "page" | "inline";        // inline = embedded in the review screen: no page header, tabs Fields/Labels/Decision/Structure only, fills its parent height
 *     edits?: Record<string, unknown>; // values corrected in the current review session, shown as edited
 *     onFieldEdit?: (field: string, value: unknown) => void; // when given, edits are reported to the caller instead of POSTed
 *     focusField?: string | null;      // controlled selection of an extracted field (scrolls and flashes its source box)
 *     onFocusField?: (name: string | null) => void;
 *     onRunLoaded?: (run: RunRecord | null) => void;
 *     onRunChange?: (runId: string | null) => void; // optional: the person chose another run in the run selector
 *   })
 *
 * Without `onFieldEdit` the Fields tab posts corrections itself to POST /api/docintel/documents/{id}/corrections
 * ({run_id, corrections: {field: value}}; labels go through the same endpoint with labels and taxonomy_id) and shows the corrected value as edited.
 * Embedded in the review screen the page and field keys are left to the review screen and the viewer's keys work while focus is inside it.
 */

"use client";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { FileX, Play, RefreshCw, ScanLine } from "lucide-react";
import { Button, EmptyState, Skeleton, Spinner, cx, toast } from "@/components/shell";
import { send, useDocAccess, useLatest } from "../api";
import { LoadError } from "../ui";
import type { DocumentRow, FieldResult, ParseOptions, ParsedDocument, RunRecord } from "../types";
import { ViewerContext, type ViewerCtx } from "./context";
import { useDocumentData, useRunRecord } from "./data";
import { PageCanvas, type CanvasHandle, type RevealRequest } from "./PageCanvas";
import { RerunDialog } from "./RerunDialog";
import { ReparseDialog } from "./ReparseDialog";
import { ShortcutHint } from "./ShortcutHint";
import { SplitLayout, useElementWidth } from "./SplitLayout";
import { ViewerHeader } from "./ViewerHeader";
import { INLINE_TABS, PAGE_TABS, ViewerPane, type TabId } from "./ViewerPane";
import { useViewerKeys } from "./useViewerKeys";
import { blockOverlays, cellOverlays, defaultRun, fieldOverlays, flowMarks, isMarkSelected, isSelected, labelOverlays, readStored, writeStored, type Clicked, type LayerId, type Layers, type Mark, type Overlay, type Selection } from "./model";

type Props = {
  documentId: string;
  projectId: string;
  runId?: string | null;
  mode?: "page" | "inline";
  edits?: Record<string, unknown>;
  onFieldEdit?: (field: string, value: unknown) => void;
  focusField?: string | null;
  onFocusField?: (name: string | null) => void;
  onRunLoaded?: (run: RunRecord | null) => void;
  onRunChange?: (runId: string | null) => void;
};

const LAYERS_KEY = "ls-docintel-layers";
/** Below this width of the viewer the details stack under the page. */
const STACK_BELOW = 960;
const NO_FIELDS: Record<string, FieldResult> = {};

type BodyProps = {
  documentId: string; projectId: string; mode: "page" | "inline"; record: DocumentRow; parsed: ParsedDocument; runs: RunRecord[]; run: RunRecord | null; runLoading: boolean; runError: string | null;
  reloadRun: () => void; openRun: (id: string) => void; edits: Record<string, unknown> | undefined; onFieldEdit: Props["onFieldEdit"]; focusField: string | null | undefined; onFocusField: Props["onFocusField"];
  canRun: boolean; stacked: boolean; openRerun: (() => void) | null; openReparse: (() => void) | null; onReparseOcr: (() => void) | null;
};

/** The page canvas and the tabs, for a document that is parsed. Holds what is selected, the layers and the page. */
function ViewerBody({ documentId, projectId, mode, record, parsed, runs, run, runLoading, runError, reloadRun, openRun, edits: editsProp, onFieldEdit, focusField, onFocusField, canRun, stacked, openRerun, openReparse, onReparseOcr }: BodyProps) {
  const inline = mode === "inline";
  const canvas = useRef<CanvasHandle>(null);
  const root = useRef<HTMLDivElement>(null);
  const fields = run?.extraction?.fields ?? NO_FIELDS;
  const tabs = inline ? INLINE_TABS : PAGE_TABS;

  // pages
  const pageNumbers = useMemo(() => parsed.pages.map((p) => p.number), [parsed]);
  const [pageState, setPageState] = useState(pageNumbers[0] ?? 1);
  const page = pageNumbers.includes(pageState) ? pageState : (pageNumbers[0] ?? 1);
  const goToPage = (n: number) => { if (pageNumbers.includes(n)) setPageState(n); };
  const stepPage = (d: 1 | -1) => {
    const next = pageNumbers[pageNumbers.indexOf(page) + d];
    if (next !== undefined) setPageState(next);
  };

  // corrections made in this session, by run
  const [saved, setSaved] = useState<Record<string, Record<string, unknown>>>({});
  const runKey = run?.id ?? "";
  const edits = useMemo(() => ({ ...(saved[runKey] ?? {}), ...(editsProp ?? {}) }), [saved, runKey, editsProp]);
  const editedKey = Object.keys(edits).sort().join("\n");

  // boxes
  const tables = useMemo(() => parsed.blocks.filter((b) => b.type === "table" && b.table), [parsed]);
  const blockList = useMemo(() => blockOverlays(parsed), [parsed]);
  const fieldList = useMemo(() => fieldOverlays(fields, new Set(editedKey ? editedKey.split("\n") : [])), [fields, editedKey]);
  const labelList = useMemo(() => labelOverlays(run?.classification ?? null), [run?.classification]);
  const base = useMemo(() => [...blockList, ...fieldList, ...labelList], [blockList, fieldList, labelList]);
  // Pages without geometry (Word, HTML, spreadsheets) have no boxes: their citations are marked in the text instead.
  const marks = useMemo(() => {
    const flowPages = new Set(parsed.pages.filter((p) => !p.image).map((p) => p.number));
    return flowMarks(fields, new Set(editedKey ? editedKey.split("\n") : []), run?.classification ?? null).filter((m) => flowPages.has(m.page));
  }, [parsed.pages, fields, editedKey, run?.classification]);
  const counts = useMemo(() => {
    const c: Record<LayerId, number> = { blocks: 0, tables: 0, figures: 0, fields: marks.length };
    for (const o of base) c[o.layer]++;
    return c;
  }, [base, marks]);

  // layers: what the person chose is remembered; until then the fields show, and the blocks too when there are no fields to look at
  const [storedLayers, setStoredLayers] = useState<Partial<Layers>>(() => readStored<Partial<Layers>>(LAYERS_KEY, {}));
  const layers: Layers = { blocks: storedLayers.blocks ?? (counts.fields === 0 && !runLoading), tables: storedLayers.tables ?? true, figures: storedLayers.figures ?? true, fields: storedLayers.fields ?? true };
  const setLayers = (next: Layers) => { setStoredLayers(next); writeStored(LAYERS_KEY, next); };

  // selection: a field (controlled from outside when `focusField` is given), or a block, a table or one box
  const [local, setLocal] = useState<Exclude<Selection, { kind: "field" }> | null>(null);
  const [detail, setDetail] = useState<{ name: string; item: number | null; cite: number | null } | null>(null);
  const [emitted, setEmitted] = useState<string | null>(null);
  const [reveal, setReveal] = useState<RevealRequest | null>(null);
  const controlled = focusField !== undefined;
  const fieldName = controlled ? (focusField ?? null) : (detail?.name ?? null);
  const selection: Selection | null = fieldName
    ? { kind: "field", name: fieldName, item: detail?.name === fieldName ? detail.item : null, cite: detail?.name === fieldName ? detail.cite : null }
    : local;
  const selTable = selection?.kind === "table" ? selection.index : -1;
  const cells = useMemo(() => (selTable >= 0 && tables[selTable] ? cellOverlays(tables[selTable], selTable) : []), [selTable, tables]);
  const overlays = useMemo(() => (cells.length > 0 ? [...base, ...cells] : base), [base, cells]);

  const [tabState, setTabState] = useState<TabId | null>(null);
  const defaultTab: TabId = runLoading || run?.extraction ? "fields" : run?.classification ? "labels" : run?.decision ? "decision" : "structure";
  const tab = tabState && tabs.includes(tabState) ? tabState : defaultTab;
  const [editRequest, setEditRequest] = useState(0);
  const selectedBlock = selection?.kind === "block" ? selection.id : selection?.kind === "table" ? (tables[selection.index]?.id ?? null) : null;
  const selectedCell = selection?.kind === "table" ? selection.cell : null;

  const locate = (sel: Selection): Overlay | null => {
    if (sel.kind === "table" && sel.cell != null) {
      const b = tables[sel.index];
      return b ? (cellOverlays(b, sel.index).find((o) => o.cell === sel.cell) ?? null) : null;
    }
    return base.find((o) => isSelected(o, sel)) ?? null;
  };
  /** On a page without boxes: the mark of a field or label, or the block, to scroll to. */
  const flowTarget = (sel: Selection): { page: number; mark: string | null; block: string | null } | null => {
    const m = marks.find((x) => isMarkSelected(x, sel));
    if (m) return { page: m.page, mark: m.id, block: m.blockId };
    const blockId = sel.kind === "block" ? sel.id : sel.kind === "table" ? tables[sel.index]?.id : undefined;
    const b = blockId ? parsed.blocks.find((x) => x.id === blockId) : undefined;
    return b ? { page: b.page, mark: null, block: b.id } : null;
  };
  /** Changes to the page of the box, and asks the canvas to zoom to it and flash it; on a page without boxes it scrolls to the cited text. */
  const bringIntoView = (sel: Selection) => {
    const o = locate(sel);
    if (o) {
      setPageState(o.page);
      setReveal((r) => ({ nonce: (r?.nonce ?? 0) + 1, overlay: o }));
      return;
    }
    const target = flowTarget(sel);
    if (!target) return;
    setPageState(target.page);
    setReveal((r) => ({ nonce: (r?.nonce ?? 0) + 1, overlay: null, flow: { mark: target.mark, block: target.block } }));
  };

  // A field chosen outside (the review screen) comes into view; one chosen by clicking its box here is already in view.
  const [seenFocus, setSeenFocus] = useState(focusField);
  if (controlled && focusField !== seenFocus) {
    setSeenFocus(focusField);
    if (emitted !== null) setEmitted(null);
    if (focusField && focusField !== emitted) bringIntoView({ kind: "field", name: focusField, item: null, cite: null });
  }

  const clear = () => {
    setLocal(null);
    setDetail(null);
    if (fieldName) onFocusField?.(null);
  };
  const selectField = (name: string | null, item: number | null = null, cite: number | null = null) => {
    if (name === null) { clear(); return; }
    setLocal(null);
    setDetail({ name, item, cite });
    onFocusField?.(name);
    bringIntoView({ kind: "field", name, item, cite });
  };
  const pick = (sel: Exclude<Selection, { kind: "field" }>, view: boolean) => {
    setLocal(sel);
    setDetail(null);
    if (fieldName) onFocusField?.(null);
    if (view) bringIntoView(sel);
  };
  const selectBlock = (id: string) => pick({ kind: "block", id }, true);
  const selectTable = (index: number, cell: number | null = null) => pick({ kind: "table", index, cell }, true);
  const selectBox = (id: string) => pick({ kind: "box", id }, true);

  /** A click on a box of the page: select it and show where it belongs, without moving the page. */
  const onSelectOverlay = useLatest((o: Clicked) => {
    if (o.field !== undefined) {
      setLocal(null);
      setDetail({ name: o.field, item: o.item ?? null, cite: o.cite ?? null });
      setEmitted(o.field);
      onFocusField?.(o.field);
      setTabState("fields");
    } else if (o.table !== undefined && !inline) {
      pick({ kind: "table", index: o.table, cell: o.cell ?? null }, false);
      setTabState("tables");
    } else if (o.blockId !== undefined) {
      pick({ kind: "block", id: o.blockId }, false);
      setTabState("structure");
    } else {
      pick({ kind: "box", id: o.id }, false);
      setTabState("labels");
    }
  });
  const onMark = (m: Mark) => onSelectOverlay({ id: m.id, field: m.field, item: m.item, cite: m.cite });
  const onCell = (table: number, cell: number) => {
    if (inline) return;
    pick({ kind: "table", index: table, cell }, false);
    setTabState("tables");
  };

  const moveField = (d: 1 | -1) => {
    const names = Object.keys(fields);
    if (names.length === 0) return;
    const at = fieldName ? names.indexOf(fieldName) : -1;
    const next = names[at < 0 ? (d > 0 ? 0 : names.length - 1) : (at + d + names.length) % names.length];
    setTabState("fields");
    selectField(next);
  };

  const canCorrect = !!run?.extraction && (onFieldEdit !== undefined || canRun);
  const correctField = async (field: string, value: unknown) => {
    if (onFieldEdit) { onFieldEdit(field, value); return; }
    if (!run) throw new Error("There is no run to correct.");
    await send("POST", `/api/docintel/documents/${encodeURIComponent(documentId)}/corrections`, { run_id: run.id, corrections: { [field]: value } });
    setSaved((s) => ({ ...s, [run.id]: { ...(s[run.id] ?? {}), [field]: value } }));
    toast.success(`Recorded your correction of ${field}`);
    reloadRun();
  };

  useViewerKeys(root, mode, {
    page: stepPage,
    zoom: (a) => canvas.current?.zoom(a),
    layer: (id) => setLayers({ ...layers, [id]: !layers[id] }),
    field: moveField,
    edit: () => { setTabState("fields"); setEditRequest((n) => n + 1); },
    clear,
  });

  const ctx: ViewerCtx = {
    documentId, projectId, mode, record, parsed, run, runLoading, runError, runs, reloadRun, openRun, fields, edits, selection, selectField, selectBlock, selectTable, selectBox, page, goToPage,
    canCorrect, correctField, canCorrectLabels: onFieldEdit === undefined && canRun, editRequest, openRerun, openReparse,
  };

  return (
    <ViewerContext.Provider value={ctx}>
      <div ref={root} className="flex min-h-0 flex-1 flex-col">
        <SplitLayout stacked={stacked} mode={mode}
          left={<PageCanvas ref={canvas} documentId={documentId} doc={parsed} page={page} onPage={goToPage} overlays={overlays} marks={marks} layers={layers} onLayers={setLayers} counts={counts} selection={selection}
            selectedBlock={selectedBlock} selectedCell={selectedCell} onSelect={onSelectOverlay} onMark={onMark} onCell={onCell} onClear={clear} reveal={reveal} hint={<ShortcutHint inline={inline} />} onReparseOcr={onReparseOcr ?? undefined} />}
          right={<ViewerPane tabs={tabs} tab={tab} onTab={setTabState} />} />
      </div>
    </ViewerContext.Provider>
  );
}

/** A document that cannot be shown yet: not parsed, being parsed, failed or purged. */
function NotReady({ record, busy, canRun, onParse, onProcess, onRetry }: { record: DocumentRow; busy: "parse" | "process" | null; canRun: boolean; onParse: () => void; onProcess: () => void; onRetry: () => void }) {
  if (record.status === "parsing") {
    return (
      <EmptyState art="data" icon={<Spinner size={28} />} title="Parsing this document" description="Reading its pages can take a while for long or scanned files. This page updates by itself when it is done." />
    );
  }
  if (record.status === "failed") {
    const code = record.error?.code;
    return (
      <EmptyState art="data" icon={<FileX size={36} className="text-[var(--err)]" />} title="This document could not be parsed"
        description={<>{code && <code className="mr-1.5 rounded bg-[var(--surface-3)] px-1.5 py-0.5 font-mono text-[12px]">{code}</code>}{record.error?.message ?? "The parser did not give a reason."}</>}
        action={canRun ? <Button variant="primary" icon={<RefreshCw />} loading={busy === "parse"} onClick={onRetry}>Retry</Button> : undefined} />
    );
  }
  if (record.status === "purged") {
    return <EmptyState art="data" icon={<FileX size={36} className="text-[var(--faint)]" />} title="The content of this document was purged" description="Its file and parsed text were removed by a retention purge. The record, its hash and its audit trail remain." />;
  }
  return (
    <EmptyState art="data" title="This document has not been parsed yet" description="Parse it to see its pages, text and tables, or process it to also extract fields, classify it and apply the decision policy."
      action={canRun ? (
        <div className="flex flex-wrap items-center justify-center gap-2">
          <Button icon={<ScanLine />} loading={busy === "parse"} onClick={onParse}>Parse now</Button>
          <Button variant="primary" icon={<Play />} loading={busy === "process"} onClick={onProcess}>Process now</Button>
        </div>
      ) : <span className="text-[13px] text-[var(--muted)]">Your role cannot run documents.</span>} />
  );
}

/** The viewer of one document: the page with its boxes, and the tabs with what was read from it. See the contract above. */
export function DocumentViewer({ documentId, projectId, runId, mode = "page", edits, onFieldEdit, focusField, onFocusField, onRunLoaded, onRunChange }: Props) {
  const inline = mode === "inline";
  const [rootRef, width] = useElementWidth<HTMLDivElement>();
  const stacked = width > 0 && width < STACK_BELOW;
  const access = useDocAccess();
  const data = useDocumentData(documentId);
  const { record, parsed } = data;

  // the run being shown: the one asked for (when it belongs to this document), else the newest
  const [picked, setPicked] = useState<string | null>(runId ?? null);
  const [lastRunProp, setLastRunProp] = useState(runId);
  if (runId !== lastRunProp) { setLastRunProp(runId); setPicked(runId ?? null); }
  const wanted = picked && (data.runsLoading || data.runs.some((r) => r.id === picked)) ? picked : (defaultRun(data.runs)?.id ?? null);
  const runRes = useRunRecord(wanted);
  const run = runRes.data;
  const runLoading = data.runsLoading || runRes.loading;
  const emitRun = useLatest((r: RunRecord | null) => onRunLoaded?.(r));
  useEffect(() => { if (!runLoading) emitRun(run); }, [run, runLoading, emitRun]);
  const newestKey = data.runs[0] ? `${data.runs[0].id}:${data.runs[0].status}` : "";
  const seenNewest = useRef<string | null>(null);
  useEffect(() => {
    if (data.runsLoading) return;
    if (seenNewest.current !== null && seenNewest.current !== newestKey) data.reloadRecord(); // a run started or finished: the latest result in the document record changed
    seenNewest.current = newestKey;
  }, [newestKey, data.runsLoading]); // eslint-disable-line react-hooks/exhaustive-deps -- `data` is a new object every render; the newest run is the trigger

  const pickRun = (id: string) => { setPicked(id); onRunChange?.(id); };
  const canRun = access?.run === true && record?.status === "parsed";
  const [dialog, setDialog] = useState<"rerun" | "reparse" | null>(null);
  const [strategy, setStrategy] = useState<ParseOptions["strategy"] | undefined>(undefined);
  const [busy, setBusy] = useState<"parse" | "process" | null>(null);

  const refresh = () => { data.reloadRecord(); data.reloadParsed(); data.reloadRuns(); };
  const act = async (kind: "parse" | "process", call: () => Promise<unknown>, done: string) => {
    setBusy(kind);
    try {
      await call();
      toast.success(done);
    } catch {
      // the failure was shown as a toast
    } finally {
      setBusy(null);
      refresh();
    }
  };
  const parseNow = (reparse: boolean) => act("parse", () => send("POST", "/api/docintel/parse", { document_id: documentId, project_id: projectId, ...(reparse ? { options: { reparse: true } } : {}), include_document: false }), "The document was parsed");
  const processNow = () => act("process", () => send("POST", "/api/docintel/process", { document_id: documentId, project_id: projectId, options: { wait: false } }), "Processing started");

  const openRerun = inline ? null : () => setDialog("rerun");
  const openReparse = inline ? null : () => { setStrategy(undefined); setDialog("reparse"); };
  const provenance = parsed?.provenance.options ?? {};

  let content: ReactNode;
  if (data.recordError && !record) {
    content = <LoadError title="This document could not be opened" message={data.recordError} onRetry={data.reloadRecord} />;
  } else if (!record) {
    content = (
      <div className="flex min-h-0 flex-1 flex-col gap-3" role="status" aria-label="Loading the document">
        <Skeleton className="h-6 w-72" />
        <Skeleton className="min-h-[320px] flex-1 rounded-xl" />
      </div>
    );
  } else if (record.status !== "parsed") {
    content = <NotReady record={record} busy={busy} canRun={access?.run === true} onParse={() => void parseNow(false)} onProcess={() => void processNow()} onRetry={() => void parseNow(true)} />;
  } else if (data.parsedError && !parsed) {
    content = <LoadError title="The parsed document could not be loaded" message={data.parsedError} onRetry={data.reloadParsed} />;
  } else if (!parsed) {
    content = (
      <div className="flex min-h-0 flex-1 flex-col gap-3" role="status" aria-label="Loading the parsed document">
        <Skeleton className="min-h-[320px] flex-1 rounded-xl" />
      </div>
    );
  } else if (parsed.pages.length === 0) {
    content = <EmptyState art="data" icon={<FileX size={36} className="text-[var(--faint)]" />} title="This document has no pages" description="The parser found nothing to show. Re-parse it with other options from the More actions menu." />;
  } else {
    content = (
      <ViewerBody documentId={documentId} projectId={projectId} mode={mode} record={record} parsed={parsed} runs={data.runs} run={run} runLoading={runLoading} runError={runRes.error}
        reloadRun={runRes.reload} openRun={pickRun} edits={edits} onFieldEdit={onFieldEdit} focusField={focusField} onFocusField={onFocusField} canRun={canRun} stacked={stacked}
        openRerun={openRerun} openReparse={openReparse} onReparseOcr={openReparse && canRun ? () => { setStrategy("ocr"); setDialog("reparse"); } : null} />
    );
  }

  return (
    <div ref={rootRef} className={cx("flex min-h-0 min-w-0 flex-col", inline ? "h-full" : cx("p-4 pb-3", stacked ? "min-h-[calc(100vh-48px)]" : "h-[calc(100vh-48px)]"))}>
      {!inline && record && <ViewerHeader record={record} runs={data.runs} runId={run?.id ?? wanted} onPickRun={pickRun} onRerun={() => setDialog("rerun")} onReparse={() => { setStrategy(undefined); setDialog("reparse"); }} />}
      {content}
      {dialog === "rerun" && record && (
        <RerunDialog documentId={documentId} projectId={projectId} base={run} parseOptions={provenance} onClose={() => setDialog(null)} onStarted={data.reloadRuns} onUse={(r) => { pickRun(r.id); data.reloadRecord(); }} />
      )}
      {dialog === "reparse" && record && (
        <ReparseDialog documentId={documentId} projectId={projectId} pageCount={record.pages} current={provenance} strategy={strategy} onClose={() => setDialog(null)} onDone={() => { setDialog(null); refresh(); }} />
      )}
    </div>
  );
}
