// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Copy, ImageDown, Maximize2, MoreVertical, Table2, Trash2, X } from "lucide-react";
import { FullscreenView, type ChartHandle, type ChartTheme } from "@/components/charts";
import { Dialog, IconButton, Menu, Skeleton, cx, type MenuEntry } from "@/components/shell";
import { ErrorBoundary } from "@/components/shell/ErrorBoundary";
import { SAFE_MARKDOWN } from "@/components/ai/Markdown";
import { VyxIcon } from "@/components/ai/vyx/VyxIcon";
import ResultTable from "@/components/workspace/ResultTable";
import "@/components/workspace/notebook/notebook.css";
import VizView, { exportsPng } from "./charts/VizView";
import FilterControl from "./FilterControl";
import { applyCross, filterRows } from "./filters";
import type { CrossFilter, CrossFilters, DataResult, DataStates, FilterValue, FilterValues, Widget } from "./types";

function Message({ children, error = false }: { children: React.ReactNode; error?: boolean }) {
  return <div className={cx("flex h-full items-center justify-center px-3 text-center", error ? "text-[var(--err)]" : "text-[var(--muted)]")}>{children}</div>;
}

/** Rows a visualization widget shows: its dataset with the field-bound filters and the other widgets' chart selections applied. */
function useWidgetData(widget: Widget, states: DataStates, filters: Widget[], values: FilterValues, cross: CrossFilters): DataResult | null {
  const state = widget.dataset_id ? states[widget.dataset_id] : undefined;
  return useMemo(() => {
    if (state?.status !== "ok") return null;
    return applyCross(filterRows(state.data, widget.dataset_id!, filters, values), widget.dataset_id!, cross, widget.id);
  }, [state, widget.dataset_id, widget.id, filters, values, cross]);
}

function VizBody({ widget, states, data, chartRef, onCategoryClick }: { widget: Widget; states: DataStates; data: DataResult | null; chartRef: (handle: ChartHandle | null) => void; onCategoryClick?: (label: string) => void }) {
  const state = widget.dataset_id ? states[widget.dataset_id] : undefined;
  if (!widget.viz || !widget.dataset_id) return <Message>Select fields to visualize.</Message>;
  if (!state || state.status === "loading") return <div className="size-full p-3" role="status" aria-label="Loading data"><Skeleton className="size-full" /></div>;
  if (state.status === "error") return <Message error>{state.message}</Message>;
  return data ? <VizView viz={widget.viz} data={data} chartRef={chartRef} onCategoryClick={onCategoryClick} /> : null;
}

function TextBody({ widget }: { widget: Widget }) {
  return (
    <div className="nb-md h-full overflow-auto px-3 py-2">
      {widget.text?.trim() ? <ReactMarkdown remarkPlugins={[remarkGfm]} components={SAFE_MARKDOWN}>{widget.text}</ReactMarkdown> : <span className="text-[var(--muted)]">Double click to edit text</span>}
    </div>
  );
}

/** Image widgets load an author-supplied address; only web addresses are loaded, never javascript:, data: or file: URLs. */
const WEB_URL = /^https?:\/\//i;

function ImageBody({ widget }: { widget: Widget }) {
  const img = widget.image;
  if (!img?.url) return <Message>Add an image URL in the widget settings</Message>;
  if (!WEB_URL.test(img.url.trim())) return <Message>The image URL must start with http:// or https://</Message>;
  // eslint-disable-next-line @next/next/no-img-element
  return <img src={img.url.trim()} alt={img.alt} className="size-full" style={{ objectFit: img.fit }} />;
}

/** Card chrome and content for one widget. The same component renders in the editor and in the viewer. */
export default function WidgetFrame({ widget, theme, states, filters, values, onFilter, cross, onCross, edit, selected, onSelect, onDuplicate, onDelete, onEditText, onInsights, insightsOff }: {
  widget: Widget;
  /** The dashboard chart theme, applied again inside the full screen view because that renders outside the canvas. */
  theme: ChartTheme;
  states: DataStates;
  filters: Widget[];
  values: FilterValues;
  onFilter: (id: string, v: FilterValue) => void;
  /** Chart selections of the page's widgets; clicking a mark of a chart toggles this widget's own selection. */
  cross: CrossFilters;
  onCross: (widgetId: string, filter: CrossFilter | null) => void;
  edit: boolean;
  selected: boolean;
  onSelect: () => void;
  onDuplicate?: () => void;
  onDelete?: () => void;
  onEditText?: () => void;
  /** Viewer only: opens Dashboard Insights for this chart. Absent in the editor and in an embedded dashboard. */
  onInsights?: () => void;
  /** Why Insights cannot be used now (no AI model is set up); shown under the menu item. */
  insightsOff?: string;
}) {
  const [viewing, setViewing] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [chart, setChart] = useState<ChartHandle | null>(null);
  const data = useWidgetData(widget, states, filters, values, cross);
  const own = cross[widget.id];
  const source = widget.type === "visualization" && widget.dataset_id ? states[widget.dataset_id] : undefined;
  const partialRows = source?.status === "ok" && source.data.truncated ? source.data.rows.length : 0;
  const x = widget.viz?.x;
  const onCategoryClick = x && widget.dataset_id && data
    ? (label: string) => onCross(widget.id, own?.label === label ? null : { dataset_id: widget.dataset_id!, ref: x, label })
    : undefined;
  const isFilter = widget.type === "filter";
  const title = widget.type === "text" || widget.type === "image" ? "" : widget.title;
  const showTitle = widget.show_title && (isFilter || widget.type === "visualization");
  const plain = widget.type === "text" || widget.type === "image";
  const header = showTitle || (widget.show_description && widget.description);
  const canExpand = widget.type === "visualization" && !!widget.viz && !!data;
  const overlayHeader = plain || (!header && !edit);

  const items: MenuEntry[] = [
    ...(canExpand ? [{ label: "Full screen", icon: <Maximize2 />, onSelect: () => setExpanded(true) }] as MenuEntry[] : []),
    ...(data ? [
      { label: "View and download data", icon: <Table2 />, onSelect: () => setViewing(true) },
      ...(widget.viz && exportsPng(widget.viz) ? [{ label: "Download PNG", icon: <ImageDown />, disabled: !chart, onSelect: () => chart?.png(widget.title || "chart") }] : []),
      ...(onInsights && widget.viz ? [{ label: "Insights", icon: <VyxIcon />, description: insightsOff, disabled: !!insightsOff, onSelect: onInsights }] as MenuEntry[] : []),
    ] as MenuEntry[] : []),
    ...(edit ? [
      ...(data ? [{ type: "separator" } as MenuEntry] : []),
      { label: "Duplicate", icon: <Copy />, onSelect: () => onDuplicate?.() },
      { label: "Delete", icon: <Trash2 />, danger: true, onSelect: () => onDelete?.() },
    ] as MenuEntry[] : []),
  ];

  return (
    <div onMouseDown={onSelect} onDoubleClick={widget.type === "text" && edit ? onEditText : undefined}
      className={cx("widget-handle group relative flex size-full flex-col overflow-hidden rounded-lg", plain ? "ls-widget-plain" : "ls-widget", edit && "cursor-grab", selected && "ls-widget-selected")}>
      <div className={cx("items-start gap-2 px-3 pt-2", overlayHeader ? "absolute right-1 top-1 z-10 flex" : "flex shrink-0")}>
        <div className={cx("min-w-0 flex-1 pb-1", overlayHeader && "hidden")}>
          {showTitle && <div className="truncate text-[13px] font-semibold leading-5 text-[var(--text)]">{title || (edit ? (isFilter ? "Filter title" : "Title") : "")}</div>}
          {widget.show_description && widget.description && <div className="truncate text-[12px] leading-4 text-[var(--muted)]">{widget.description}</div>}
        </div>
        {items.length > 0 && (
          <span className={cx("no-drag no-print -mr-1.5 -mt-0.5 flex items-center", edit ? "" : "opacity-0 focus-within:opacity-100 group-hover:opacity-100")} onMouseDown={(e) => e.stopPropagation()}>
            {canExpand && <IconButton label="Full screen" icon={<Maximize2 />} size="sm" onClick={() => setExpanded(true)} />}
            <Menu align="end" trigger={<IconButton label="Widget actions" icon={<MoreVertical />} size="sm" tooltip={false} />} items={items} />
          </span>
        )}
      </div>
      <div className={cx("min-h-0 flex-1", isFilter && "no-drag", !edit && "cursor-default")}>
        {widget.type === "visualization" && <ErrorBoundary name="dashboard-widget" variant="compact"><VizBody widget={widget} states={states} data={data} chartRef={setChart} onCategoryClick={onCategoryClick} /></ErrorBoundary>}
        {own && (
          <button type="button" onMouseDown={(e) => e.stopPropagation()} onClick={() => onCross(widget.id, null)} title="Clear selection"
            className="no-drag no-print absolute bottom-1.5 left-2 z-10 inline-flex h-6 max-w-[80%] items-center gap-1 rounded-full border border-[var(--accent-line)] bg-[var(--accent-bg)] px-2.5 text-[12px] text-[var(--accent-text)] shadow-[0_0_14px_-6px_var(--accent)] hover:bg-[var(--selected)]">
            <span className="truncate">{own.ref.label || own.ref.field}: {own.label}</span><X size={12} />
          </button>
        )}
        {partialRows > 0 && (
          <span title={`The dataset has more rows than the dashboard loads. Only the first ${partialRows.toLocaleString()} are used, so totals and charts can be incomplete. Narrow the dataset query to see everything.`}
            className="absolute bottom-1.5 right-2 z-10 inline-flex h-5 items-center rounded-full border border-[var(--warn)] bg-[var(--surface-2)] px-2 text-[11px] text-[var(--warn)]">Partial data</span>
        )}
        {widget.type === "text" && <TextBody widget={widget} />}
        {widget.type === "image" && <ImageBody widget={widget} />}
        {isFilter && widget.filter && <FilterControl widget={widget} states={states} filters={filters} values={values} label={widget.title} onChange={(v) => onFilter(widget.id, v)} />}
      </div>
      {expanded && widget.viz && data && (
        <FullscreenView title={widget.title || "Visualization"} theme={theme} onClose={() => setExpanded(false)}>
          <VizView viz={widget.viz} data={data} exportName={widget.title || "chart"} />
        </FullscreenView>
      )}
      {viewing && data && (
        <Dialog title={widget.title || "Data"} onClose={() => setViewing(false)} width={760}>
          <ResultTable columns={data.columns} rows={data.rows} truncated={data.truncated} maxHeight={420} fileName={widget.title || "data"} />
        </Dialog>
      )}
    </div>
  );
}
