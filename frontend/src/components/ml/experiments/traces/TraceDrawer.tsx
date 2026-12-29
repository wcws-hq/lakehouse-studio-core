// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Bot, Circle, Copy, Network, Search, Sparkles, Trash2, Workflow, Wrench, X } from "lucide-react";
import { Badge, Button, IconButton, IconTile, Skeleton, Tabs, copyText, cx } from "@/components/shell";
import LockedContent from "@/components/ai-governance/LockedContent";
import { CodeBlock, fmtNum, useFetch } from "@/components/ml/ui";
import { formatDate } from "@/components/workspace/ui";
import { ErrorState, TraceState } from "../parts";
import { enc, type SpanData, type TraceDetail } from "../types";

const TYPE_STYLE: Record<string, { icon: ReactNode; color: string }> = {
  LLM: { icon: <Sparkles />, color: "var(--accent)" },
  CHAT_MODEL: { icon: <Sparkles />, color: "var(--accent)" },
  AGENT: { icon: <Bot />, color: "var(--accent-2)" },
  RETRIEVER: { icon: <Search />, color: "var(--accent-4)" },
  TOOL: { icon: <Wrench />, color: "var(--accent-5)" },
  CHAIN: { icon: <Workflow />, color: "var(--accent-3)" },
};
const styleOf = (type: string) => TYPE_STYLE[type] ?? { icon: <Circle />, color: "var(--muted)" };

type Node = { span: SpanData; depth: number };

/** Depth-first order of the span tree; spans whose parent is missing become roots. */
function flatten(spans: SpanData[]): Node[] {
  const ids = new Set(spans.map((s) => s.span_id));
  const children = new Map<string | null, SpanData[]>();
  for (const s of spans) {
    const p = s.parent_id && ids.has(s.parent_id) ? s.parent_id : null;
    children.set(p, [...(children.get(p) ?? []), s]);
  }
  const out: Node[] = [];
  const walk = (parent: string | null, depth: number) => {
    for (const s of children.get(parent) ?? []) { out.push({ span: s, depth }); walk(s.span_id, depth + 1); }
  };
  walk(null, 0);
  return out;
}

const pretty = (v: unknown) => (v === null || v === undefined ? "" : typeof v === "string" ? v : JSON.stringify(v, null, 2));
const ms = (v: number | null) => (v === null ? "-" : v >= 1000 ? `${fmtNum(v / 1000)} s` : `${fmtNum(Math.round(v * 10) / 10)} ms`);

type DetailTab = "Inputs" | "Outputs" | "Attributes" | "Events";
const DETAIL_TABS: DetailTab[] = ["Inputs", "Outputs", "Attributes", "Events"];

/** Right-hand drawer for one trace: span tree with a timing waterfall and the selected span's inputs, outputs, attributes and events. */
export function TraceDrawer({ traceId, onClose, onDelete }: { traceId: string; onClose: () => void; onDelete: (id: string) => void }) {
  const trace = useFetch<TraceDetail>(`/api/experiments/traces/${enc(traceId)}`);
  const [picked, setPicked] = useState<string | null>(null);
  const [tab, setTab] = useState<DetailTab>("Inputs");
  const nodes = useMemo(() => flatten(trace.data?.spans ?? []), [trace.data]);
  const selected = nodes.find((n) => n.span.span_id === picked)?.span ?? nodes[0]?.span;
  const t0 = nodes.length ? Math.min(...nodes.map((n) => n.span.start_ms)) : 0;
  const t1 = nodes.length ? Math.max(...nodes.map((n) => n.span.end_ms ?? n.span.start_ms)) : 1;
  const total = Math.max(1, t1 - t0);

  useEffect(() => {
    const key = (e: KeyboardEvent) => { if (e.key === "Escape" && !document.querySelector("[aria-modal=true]")) onClose(); };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [onClose]);

  if (typeof document === "undefined") return null;
  return createPortal(
    <div className="ls-fade fixed inset-0 z-[60] bg-[var(--overlay)]" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <aside role="dialog" aria-label="Trace details" className="absolute inset-y-0 right-0 flex w-[min(1040px,92vw)] flex-col border-l border-[var(--line-strong)] bg-[var(--bg)] shadow-[var(--shadow-menu)]">
        <header className="flex items-center gap-3 border-b border-[var(--divider)] px-4 py-3">
          <IconTile icon={<Network />} hue="violet" size="md" glow />
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-3">
              <h2 className="truncate text-[16px] font-semibold">{trace.data?.name ?? "Trace"}</h2>
              {trace.data && <TraceState state={trace.data.state} />}
            </div>
            <div className="mt-0.5 flex flex-wrap items-center gap-x-3 text-[12px] text-[var(--muted)]">
              <span className="mono">{traceId}</span>
              {trace.data && <><span>{formatDate(trace.data.request_time)}</span><span>{ms(trace.data.duration_ms)}</span>{trace.data.user && <span>{trace.data.user}</span>}</>}
            </div>
          </div>
          <IconButton label="Copy trace ID" icon={<Copy />} onClick={() => void copyText(traceId, "ID")} />
          <Button variant="danger" icon={<Trash2 />} onClick={() => onDelete(traceId)}>Delete</Button>
          <IconButton label="Close" icon={<X />} onClick={onClose} />
        </header>
        {trace.data && trace.data.assessments.length > 0 && (
          <div aria-label="Assessments" className="flex flex-wrap items-center gap-2 border-b border-[var(--divider)] px-4 py-2 text-[12px]">
            <span className="font-semibold text-[var(--muted)]">Assessments</span>
            {trace.data.assessments.map((a, i) => (
              <span key={i} title={[a.kind === "expectation" ? "Expectation" : "Feedback", a.source_id ? `from ${a.source_id}` : a.source, a.rationale, a.error].filter(Boolean).join(" - ")}>
                <Badge tone={a.error ? "err" : "neutral"}>{a.name}: {typeof a.value === "string" ? a.value : JSON.stringify(a.value)}</Badge>
              </span>
            ))}
          </div>
        )}

        {trace.erased && <LockedContent erased className="m-4" />}
        {trace.error && !trace.erased && <ErrorState compact title="Could not load this trace" message={trace.error} onRetry={trace.reload} />}
        {!trace.data && !trace.error && <div role="status" aria-label="Loading trace" className="space-y-2 p-4">{[0, 1, 2, 3, 4].map((i) => <Skeleton key={i} className="h-8" style={{ width: `${[100, 88, 76, 64, 52][i]}%` }} />)}</div>}
        {trace.data && nodes.length === 0 && <div className="p-6 text-[var(--muted)]">This trace has no spans.</div>}
        {trace.data && nodes.length > 0 && selected && (
          <div className="flex min-h-0 flex-1 max-md:flex-col">
            <div className="w-[46%] min-w-[320px] overflow-auto border-r border-[var(--divider)] max-md:max-h-[40%] max-md:w-full max-md:border-b max-md:border-r-0">
              <div className="sticky top-0 z-10 flex h-8 items-center border-b border-[var(--divider)] bg-[var(--bg)] px-3 text-[12px] font-semibold text-[var(--muted)]"><span className="flex-1">Span</span><span className="w-[110px]">Timeline</span></div>
              {nodes.map(({ span, depth }) => {
                const st = styleOf(span.type);
                const left = ((span.start_ms - t0) / total) * 100;
                const width = Math.max(1, (((span.end_ms ?? span.start_ms) - span.start_ms) / total) * 100);
                return (
                  <button key={span.span_id} type="button" onClick={() => setPicked(span.span_id)}
                    className={cx("flex h-8 w-full cursor-pointer items-center gap-2 pr-3 text-left hover:bg-[var(--hover)]", span.span_id === selected.span_id && "bg-[var(--selected)] shadow-[inset_2px_0_0_var(--accent)]")} style={{ paddingLeft: 12 + depth * 16 }}>
                    <span className="flex shrink-0 [&_svg]:size-4" style={{ color: st.color }}>{st.icon}</span>
                    <span className="min-w-0 flex-1 truncate" title={span.name}>{span.name}</span>
                    {span.status === "ERROR" && <span className="shrink-0 text-[var(--err)]">error</span>}
                    <span className="relative h-2 w-[110px] shrink-0 rounded bg-[var(--tag-bg)]" title={ms(span.end_ms === null ? null : span.end_ms - span.start_ms)}>
                      <span className="absolute inset-y-0 rounded" style={{ left: `${left}%`, width: `${width}%`, background: span.status === "ERROR" ? "var(--err)" : st.color }} />
                    </span>
                  </button>
                );
              })}
            </div>

            <div className="flex min-w-0 flex-1 flex-col">
              <div className="border-b border-[var(--divider)] px-4 py-3">
                <div className="flex items-center gap-2"><span className="flex [&_svg]:size-4" style={{ color: styleOf(selected.type).color }}>{styleOf(selected.type).icon}</span><span className="truncate font-semibold">{selected.name}</span><Badge tone="neutral">{selected.type}</Badge></div>
                <div className="mt-1 text-[12px] text-[var(--muted)]">{ms(selected.end_ms === null ? null : selected.end_ms - selected.start_ms)} &middot; started +{ms(selected.start_ms - t0)}</div>
                {selected.status === "ERROR" && <div className="mt-2 rounded-lg border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)]">{selected.status_message ?? "The span failed"}</div>}
              </div>
              <Tabs<DetailTab> className="px-4" value={tab} onChange={setTab}
                tabs={DETAIL_TABS.map((d) => ({ value: d, label: d, count: d === "Events" && selected.events.length > 0 ? selected.events.length : undefined }))} />
              <div className="min-h-0 flex-1 overflow-auto p-4">
                {trace.data.content_locked && <LockedContent />}
                {!trace.data.content_locked && tab === "Inputs" && <Payload value={selected.inputs} empty="This span recorded no inputs." />}
                {!trace.data.content_locked && tab === "Outputs" && <Payload value={selected.outputs} empty="This span recorded no outputs." />}
                {!trace.data.content_locked && tab === "Attributes" && <Payload value={Object.keys(selected.attributes).length ? selected.attributes : null} empty="This span has no attributes." />}
                {!trace.data.content_locked && tab === "Events" && (selected.events.length === 0 ? <div className="text-[var(--muted)]">This span has no events.</div>
                  : selected.events.map((e, i) => (
                    <div key={i} className="mb-3">
                      <div className="mb-1 font-semibold">{e.name} <span className="font-normal text-[var(--muted)]">+{ms(e.time_ms - t0)}</span></div>
                      <Payload value={e.attributes} empty="" />
                    </div>
                  )))}
              </div>
            </div>
          </div>
        )}
      </aside>
    </div>,
    document.body,
  );
}

function Payload({ value, empty }: { value: unknown; empty: string }) {
  const text = pretty(value);
  return text === "" ? <div className="text-[var(--muted)]">{empty}</div> : <CodeBlock maxHeight={9999}>{text}</CodeBlock>;
}
