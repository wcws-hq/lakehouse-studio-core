// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent, type ReactNode, type Ref } from "react";
import { ChevronLeft, ChevronRight, ImageOff, PanelLeft, PanelLeftClose, RefreshCw, ScanLine, ZoomIn, ZoomOut } from "lucide-react";
import { Button, IconButton, Select, Skeleton, cx, type SelectOption } from "@/components/shell";
import { pageImageUrl, useLatest } from "../api";
import { Notice } from "../ui";
import type { BBox, ParsedDocument } from "../types";
import { HoverTip } from "./HoverTip";
import { LAYER_META, LAYER_ORDER, isMarkSelected, isSelected, type LayerId, type Layers, type Mark, type Overlay, type Selection } from "./model";
import { FlowPage } from "./FlowPage";
import { OverlayBox } from "./OverlayBox";
import { Thumbnails } from "./Thumbnails";

type Zoom = { mode: "width" } | { mode: "page" } | { mode: "scale"; scale: number };
type Dims = { w: number; h: number };
type Loaded = { page: number; attempt: number; status: "ready" | "error"; w: number; h: number; message: string | null };

export type CanvasHandle = { zoom: (action: "in" | "out" | "reset") => void };
/**
 * Asks the canvas to bring a box into view: it changes page, zooms when the box is small and centers it, then flashes it. `nonce` makes the same box asked twice
 * count twice. A page without geometry has no box; `flow` names the mark or block to scroll to there.
 */
export type RevealRequest = { nonce: number; overlay: Overlay | null; flow?: { mark: string | null; block: string | null } };

const PAD = 16;
const MIN_SCALE = 0.1;
const MAX_SCALE = 6;
const STEPS = [0.1, 0.25, 0.33, 0.5, 0.67, 0.75, 1, 1.25, 1.5, 2, 3, 4, 6];
/** Text sizes of a page without geometry. */
const FLOW_STEPS = [0.8, 0.9, 1, 1.15, 1.3, 1.5, 1.75];
/** Layers in the order the toolbar lists them (the reverse of how they stack). */
const TOOLBAR_LAYERS: LayerId[] = [...LAYER_ORDER].reverse();
const MAX_CHIPS = 40;

/** Size of the page image before it has loaded: from the parse (pixels, or points at 96 dpi), else a letter sized guess. */
function fallbackDims(doc: ParsedDocument, page: number): Dims {
  const p = doc.pages.find((x) => x.number === page);
  if (p?.image?.width_px && p.image.height_px) return { w: p.image.width_px, h: p.image.height_px };
  if (p && p.width > 0 && p.height > 0) {
    const k = p.unit === "pt" ? 96 / 72 : 1;
    return p.rotation % 180 !== 0 ? { w: p.height * k, h: p.width * k } : { w: p.width * k, h: p.height * k };
  }
  return { w: 1000, h: 1294 };
}

function widthFor(zoom: Zoom, d: Dims, vp: Dims): number {
  const availW = Math.max(80, vp.w - PAD * 2);
  const availH = Math.max(80, vp.h - PAD * 2);
  if (zoom.mode === "width") return availW;
  if (zoom.mode === "page") return Math.min(availW, availH / (d.h / d.w));
  return d.w * zoom.scale;
}

/** The width that shows a box well: at least a third of the view wide, and never larger than the view. */
function revealWidth(bbox: BBox, d: Dims, vp: Dims, current: number): number {
  const bw = Math.max(bbox.x1 - bbox.x0, 0.005);
  const bh = Math.max(bbox.y1 - bbox.y0, 0.005);
  const availW = Math.max(80, vp.w - PAD * 2);
  const availH = Math.max(80, vp.h - PAD * 2);
  const lo = (0.3 * availW) / bw;
  const hi = 0.95 * Math.min(availW / bw, availH / (bh * (d.h / d.w)));
  return Math.min(Math.max(current, lo), hi);
}

const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/**
 * The page: its image in a zoomable, pannable surface with the overlay boxes on top. The surface scrolls natively (wheel, trackpad, keyboard),
 * Ctrl or Cmd with the wheel zooms around the pointer, and dragging pans. The boxes are children of the page element and use percentages, so
 * they cannot drift from the image at any zoom.
 */
export function PageCanvas({ documentId, doc, page, onPage, overlays, marks, layers, onLayers, counts, selection, selectedBlock, selectedCell, onSelect, onMark, onCell, onClear, reveal, hint, onReparseOcr, ref }: {
  documentId: string; doc: ParsedDocument; page: number; onPage: (n: number) => void;
  overlays: Overlay[]; marks: Mark[]; layers: Layers; onLayers: (next: Layers) => void; counts: Record<LayerId, number>;
  selection: Selection | null; selectedBlock: string | null; selectedCell: number | null; onSelect: (o: Overlay) => void; onMark: (m: Mark) => void; onCell: (table: number, cell: number) => void;
  onClear: () => void; reveal: RevealRequest | null;
  hint?: ReactNode; onReparseOcr?: () => void; ref?: Ref<CanvasHandle>;
}) {
  const pages = doc.pages;
  const viewport = useRef<HTMLDivElement>(null);
  const pageEl = useRef<HTMLDivElement>(null);
  const [zoom, setZoom] = useState<Zoom>({ mode: "width" });
  const [vp, setVp] = useState<Dims>({ w: 0, h: 0 });
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [flowScale, setFlowScale] = useState(1);
  const [rail, setRail] = useState(pages.length > 1);
  const [hover, setHover] = useState<{ overlay: Overlay; x: number; y: number; follow: boolean } | null>(null);
  const [grabbing, setGrabbing] = useState(false);
  const [draft, setDraft] = useState<string | null>(null);
  const [, setRevealTick] = useState(0);
  const anchor = useRef<{ fx: number; fy: number; cx: number; cy: number; at: number } | null>(null);
  const wanted = useRef<{ id: string; bbox: BBox; page: number } | null>(null);
  const seenReveal = useRef(0);
  const drag = useRef<{ x: number; y: number; left: number; top: number; id: number; moved: boolean } | null>(null);
  const swallow = useRef(false);

  const index = pages.findIndex((p) => p.number === page);
  const pageInfo = pages[index];
  // A page without an image has no coordinates either: it is shown as text in reading order (Word, HTML, spreadsheets), not as a picture.
  const flow = pageInfo !== undefined && !pageInfo.image;
  const status: "loading" | "ready" | "error" = loaded && loaded.page === page && loaded.attempt === attempt ? loaded.status : "loading";
  const natural: Dims | null = status === "ready" && loaded ? { w: loaded.w, h: loaded.h } : null;
  const dims = natural ?? fallbackDims(doc, page);
  const widthPx = widthFor(zoom, dims, vp);
  const effective = widthPx / dims.w;
  const src = pageImageUrl(documentId, page) + (attempt > 0 ? `?retry=${attempt}` : "");

  useEffect(() => {
    const el = viewport.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setVp({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    return () => ro.disconnect();
  }, [flow]);

  // Zoom keeps the point under the pointer (or the middle of the view) where it was: the shift is applied in the commit that carries the new width.
  const applyZoom = useLatest((next: Zoom, at?: { x: number; y: number }) => {
    const el = pageEl.current;
    const v = viewport.current;
    if (el && v) {
      const r = el.getBoundingClientRect();
      const vr = v.getBoundingClientRect();
      const cx = at?.x ?? vr.left + v.clientWidth / 2;
      const cy = at?.y ?? vr.top + v.clientHeight / 2;
      anchor.current = { fx: (cx - r.left) / r.width, fy: (cy - r.top) / r.height, cx, cy, at: performance.now() };
    }
    setZoom(next);
  });
  const stepZoom = useLatest((dir: 1 | -1, at?: { x: number; y: number }) => {
    if (flow) {
      const next = dir > 0 ? FLOW_STEPS.find((s) => s > flowScale + 0.005) : [...FLOW_STEPS].reverse().find((s) => s < flowScale - 0.005);
      if (next !== undefined) setFlowScale(next);
      return;
    }
    const next = dir > 0 ? (STEPS.find((s) => s > effective + 0.005) ?? MAX_SCALE) : ([...STEPS].reverse().find((s) => s < effective - 0.005) ?? MIN_SCALE);
    applyZoom({ mode: "scale", scale: next }, at);
  });
  useImperativeHandle(ref, () => ({ zoom: (a) => (a === "reset" ? (flow ? setFlowScale(1) : applyZoom({ mode: "width" })) : stepZoom(a === "in" ? 1 : -1)) }), [flow, applyZoom, stepZoom]);

  useEffect(() => {
    const el = viewport.current;
    if (!el) return;
    const wheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      const next = Math.min(MAX_SCALE, Math.max(MIN_SCALE, effective * Math.exp(-e.deltaY * (e.deltaMode === 1 ? 0.04 : 0.0025))));
      applyZoom({ mode: "scale", scale: next }, { x: e.clientX, y: e.clientY });
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => el.removeEventListener("wheel", wheel);
  }, [flow, effective, applyZoom]);

  // A reveal request: pick the zoom now, scroll once the page image is there (the layout effect below).
  const startReveal = useLatest((o: Overlay) => {
    const d = o.page === page && natural ? natural : fallbackDims(doc, o.page);
    const current = widthFor(zoom, d, vp);
    const target = revealWidth(o.bbox, d, vp, current);
    wanted.current = { id: o.id, bbox: o.bbox, page: o.page };
    if (Math.abs(target - current) > 1) setZoom({ mode: "scale", scale: Math.min(MAX_SCALE, Math.max(MIN_SCALE, target / d.w)) });
    setRevealTick((t) => t + 1);
  });
  useEffect(() => {
    if (!reveal || reveal.nonce === seenReveal.current) return;
    seenReveal.current = reveal.nonce;
    if (reveal.overlay) startReveal(reveal.overlay);
  }, [reveal, startReveal]);

  useLayoutEffect(() => {
    const v = viewport.current;
    const el = pageEl.current;
    if (!v || !el) return;
    const a = anchor.current;
    anchor.current = null;
    if (a && performance.now() - a.at < 300) {
      const r = el.getBoundingClientRect();
      v.scrollLeft += r.left + a.fx * r.width - a.cx;
      v.scrollTop += r.top + a.fy * r.height - a.cy;
    }
    const w = wanted.current;
    if (!w || w.page !== page || status !== "ready" || vp.w === 0) return;
    wanted.current = null;
    const r = el.getBoundingClientRect();
    const vr = v.getBoundingClientRect();
    v.scrollTo({
      left: v.scrollLeft + r.left + ((w.bbox.x0 + w.bbox.x1) / 2) * r.width - (vr.left + v.clientWidth / 2),
      top: v.scrollTop + r.top + ((w.bbox.y0 + w.bbox.y1) / 2) * r.height - (vr.top + v.clientHeight / 2),
      behavior: reducedMotion() ? "auto" : "smooth",
    });
    const box = el.querySelector<HTMLElement>(`[data-overlay-id="${CSS.escape(w.id)}"]`);
    if (box && !reducedMotion()) box.animate([{ opacity: 0.3, transform: "scale(1.04)" }, { opacity: 1, transform: "scale(1)" }, { opacity: 0.3, transform: "scale(1.04)" }, { opacity: 1, transform: "scale(1)" }], { duration: 700 });
  });

  // The next page loads while this one is read.
  useEffect(() => {
    const next = pages[index + 1];
    if (status !== "ready" || !next) return;
    const probe = new window.Image();
    probe.src = pageImageUrl(documentId, next.number);
  }, [status, index, pages, documentId]);

  const shown = useMemo(() => {
    const list = overlays.filter((o) => o.page === page && (layers[o.layer] || o.cell != null || isSelected(o, selection)));
    return list.sort((a, b) => (b.bbox.x1 - b.bbox.x0) * (b.bbox.y1 - b.bbox.y0) - (a.bbox.x1 - a.bbox.x0) * (a.bbox.y1 - a.bbox.y0));
  }, [overlays, page, layers, selection]);
  const chips = shown.filter((o) => o.layer === "fields").length <= MAX_CHIPS;
  const shownMarks = useMemo(() => marks.filter((m) => m.page === page && (layers.fields || isMarkSelected(m, selection))), [marks, page, layers.fields, selection]);
  const onHover = useCallback((o: Overlay | null, x: number, y: number, follow: boolean) => setHover(o ? { overlay: o, x, y, follow } : null), []);

  const down = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 || e.pointerType === "touch") return;
    const v = e.currentTarget;
    drag.current = { x: e.clientX, y: e.clientY, left: v.scrollLeft, top: v.scrollTop, id: e.pointerId, moved: false };
  };
  const move = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.x;
    const dy = e.clientY - d.y;
    if (!d.moved) {
      if (Math.hypot(dx, dy) < 4) return;
      d.moved = true;
      e.currentTarget.setPointerCapture(d.id);
      setGrabbing(true);
      setHover(null);
    }
    e.currentTarget.scrollLeft = d.left - dx;
    e.currentTarget.scrollTop = d.top - dy;
  };
  const up = () => {
    const d = drag.current;
    drag.current = null;
    if (!d?.moved) return;
    setGrabbing(false);
    swallow.current = true; // the click that ends a drag is not a click on the background
    setTimeout(() => { swallow.current = false; }, 0);
  };

  const commitPage = () => {
    const n = Number(draft);
    setDraft(null);
    if (draft === null || !draft.trim() || !Number.isFinite(n)) return;
    const nearest = pages.reduce((best, p) => (Math.abs(p.number - n) < Math.abs(best.number - n) ? p : best), pages[0]);
    onPage(nearest.number);
  };

  const failed = () => {
    void fetch(src)
      .then(async (r) => {
        if (r.ok) return "The page image could not be displayed.";
        const body = (await r.json().catch(() => null)) as { detail?: unknown } | null;
        return typeof body?.detail === "string" ? body.detail : "The page image is not available.";
      })
      .catch(() => "The page image could not be loaded. Check the connection.")
      .then((message) => setLoaded({ page, attempt, status: "error", w: 0, h: 0, message }));
  };

  const pct = `${Math.round((flow ? flowScale : effective) * 100)}%`;
  const zoomValue = flow ? `t:${flowScale}` : zoom.mode === "scale" ? `s:${zoom.scale}` : zoom.mode;
  const zoomOptions: SelectOption[] = flow
    ? FLOW_STEPS.map((s) => ({ value: `t:${s}`, label: `Text ${Math.round(s * 100)}%` }))
    : [
      { value: "width", label: zoom.mode === "width" ? `Fit width (${pct})` : "Fit width" },
      { value: "page", label: zoom.mode === "page" ? `Fit page (${pct})` : "Fit page" },
      ...STEPS.filter((s) => s >= 0.25 && s <= 4).map((s) => ({ value: `s:${s}`, label: `${Math.round(s * 100)}%` })),
    ];
  if (!flow && zoom.mode === "scale" && !zoomOptions.some((o) => o.value === zoomValue)) zoomOptions.push({ value: zoomValue, label: pct });
  const last = pages[pages.length - 1]?.number ?? 1;

  return (
    <section aria-label="Document pages" className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)]">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 border-b border-[var(--divider)] px-2 py-1.5">
        <IconButton label={rail ? "Hide the page strip" : "Show the page strip"} icon={rail ? <PanelLeftClose /> : <PanelLeft />} active={rail && pages.length > 1 && !flow} disabled={pages.length < 2 || flow} onClick={() => setRail((r) => !r)} />
        <div className="flex items-center gap-1" role="group" aria-label="Page">
          <IconButton label="Previous page" icon={<ChevronLeft />} disabled={index <= 0} onClick={() => onPage(pages[index - 1].number)} />
          <input aria-label="Page number" inputMode="numeric" value={draft ?? String(page)} onChange={(e) => setDraft(e.target.value)} onFocus={(e) => e.currentTarget.select()} onBlur={commitPage}
            onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); else if (e.key === "Escape") { setDraft(null); e.currentTarget.blur(); } }}
            className="h-8 w-12 rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-1 text-center text-[13px] tabular-nums text-[var(--text)] outline-none hover:border-[var(--muted)] focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--ring)]" />
          <span className="text-[12px] text-[var(--muted)]">of {last}</span>
          <IconButton label="Next page" icon={<ChevronRight />} disabled={index < 0 || index >= pages.length - 1} onClick={() => onPage(pages[index + 1].number)} />
        </div>
        <div className="flex items-center gap-1" role="group" aria-label="Zoom">
          <IconButton label="Zoom out" icon={<ZoomOut />} onClick={() => stepZoom(-1)} />
          <Select<string> aria-label="Zoom level" value={zoomValue} options={zoomOptions} className="min-w-[140px]"
            onChange={(v) => (v.startsWith("t:") ? setFlowScale(Number(v.slice(2))) : applyZoom(v === "width" ? { mode: "width" } : v === "page" ? { mode: "page" } : { mode: "scale", scale: Number(v.slice(2)) }))} />
          <IconButton label="Zoom in" icon={<ZoomIn />} onClick={() => stepZoom(1)} />
        </div>
        <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Layers">
          {TOOLBAR_LAYERS.filter((id) => !flow || id === "fields").map((id) => {
            const m = LAYER_META[id];
            const on = layers[id];
            return (
              <button key={id} type="button" aria-pressed={on} disabled={counts[id] === 0} onClick={() => onLayers({ ...layers, [id]: !on })} title={`${on ? "Hide" : "Show"} ${m.label.toLowerCase()} (${m.key})`}
                className={cx("inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-md border px-2.5 text-[12px] font-medium disabled:cursor-not-allowed disabled:opacity-45",
                  on ? "border-[var(--accent-line)] bg-[var(--accent-bg)] text-[var(--accent-text)]" : "border-[var(--control-border)] text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]")}>
                <span aria-hidden className="size-2.5 rounded-[3px]" style={{ background: m.color }} />
                {m.label}
                <span className="tabular-nums opacity-70">{counts[id]}</span>
              </button>
            );
          })}
        </div>
        {hint && <div className="ml-auto">{hint}</div>}
      </div>
      {pageInfo?.text_source === "none" && (
        <Notice tone="warn" className="m-2 mb-0">
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span>Page {page} has no text layer and no recognized text, so nothing could be read from it.</span>
            {onReparseOcr && <Button size="sm" icon={<ScanLine />} onClick={onReparseOcr}>Re-parse with OCR</Button>}
          </span>
        </Notice>
      )}
      <div className="flex min-h-0 flex-1">
        {rail && pages.length > 1 && !flow && <Thumbnails documentId={documentId} pages={pages} page={page} onPage={onPage} />}
        {flow && pageInfo ? (
          <FlowPage doc={doc} page={pageInfo} marks={shownMarks} selection={selection} selectedBlock={selectedBlock} selectedCell={selectedCell} scale={flowScale} reveal={reveal}
            onMark={onMark} onCell={onCell} onClear={onClear} />
        ) : (
        <div ref={viewport} role="group" aria-label={`Page ${page} of ${doc.filename}`} tabIndex={0}
          onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up}
          onClick={(e) => { if (swallow.current) return; if (!(e.target as HTMLElement).closest("[data-overlay]")) onClear(); }}
          className={cx("relative min-w-0 flex-1 select-none overflow-auto bg-[var(--surface-3)] outline-offset-[-2px] [scrollbar-gutter:stable] focus-visible:outline-2 focus-visible:outline-[var(--focus)]", grabbing ? "cursor-grabbing" : "cursor-grab")}>
          <div className="flex min-h-full w-max min-w-full" style={{ padding: PAD }}>
            {vp.w > 0 && (
              <div ref={pageEl} className="relative m-auto shrink-0 border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]" style={{ width: widthPx, aspectRatio: `${dims.w} / ${dims.h}` }}>
                {/* eslint-disable-next-line @next/next/no-img-element -- the page image is served by the API with the user's session; next/image cannot proxy it */}
                <img key={`${page}:${attempt}`} src={src} alt={`Page ${page} of ${doc.filename}`} draggable={false} className={cx("absolute inset-0 size-full select-none", status !== "ready" && "opacity-0")}
                  onLoad={(e) => setLoaded({ page, attempt, status: "ready", w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight, message: null })} onError={failed} />
                {status === "loading" && <Skeleton className="absolute inset-0 size-full rounded-none" />}
                {status === "error" && (
                  <div role="alert" className="absolute inset-0 flex flex-col items-center justify-center gap-2 p-6 text-center text-[var(--text)]">
                    <ImageOff size={28} className="text-[var(--muted)]" aria-hidden />
                    <p className="max-w-[320px] text-[13px] text-[var(--muted)]">{loaded?.message}</p>
                    <p className="max-w-[320px] text-[12px] text-[var(--faint)]">The Structure and Markdown tabs still show what was read from this page.</p>
                    <Button size="sm" icon={<RefreshCw />} onClick={() => setAttempt((n) => n + 1)}>Retry</Button>
                  </div>
                )}
                {status === "ready" && shown.map((o) => {
                  const sel = isSelected(o, selection);
                  return (
                    <OverlayBox key={o.id} overlay={o} z={LAYER_ORDER.indexOf(o.layer) * 10 + 1 + (sel ? 5 : 0)} selected={sel} hovered={hover?.overlay.id === o.id}
                      tabbable={o.layer === "fields"} showChip={chips} onSelect={onSelect} onHover={onHover} />
                  );
                })}
              </div>
            )}
          </div>
        </div>
        )}
      </div>
      {hover && <HoverTip overlay={hover.overlay} x={hover.x} y={hover.y} follow={hover.follow} />}
    </section>
  );
}
