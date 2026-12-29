// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState } from "react";
import { BadgeCheck, BarChart3, ChevronDown, ChevronRight, CircleHelp, Code2, Copy, ExternalLink, MoreHorizontal, Pencil, RefreshCw, Sparkles, Table2, ThumbsDown, ThumbsUp } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Chip, IconButton, Input, Menu, TextArea, copyText, cx, toast } from "@/components/shell";
import { ErrorBanner, fmtMs } from "@/components/admin/ui";
import { ChartActions, VizChart, type ChartHandle } from "@/components/charts";
import { ExportMenu, readsRows } from "@/components/export";
import { DataGrid } from "@/components/grid";
import { vyxChartSpec } from "./chartSpec";
import Markdown from "../Markdown";
import type { VyxMessage, VyxSpace } from "./types";

const SEG = (on: boolean) => cx("inline-flex h-6 cursor-pointer items-center gap-1.5 rounded-md px-2 text-[12px] font-medium capitalize",
  on ? "bg-[var(--accent-bg)] text-[var(--accent-text)] shadow-[inset_0_0_0_1px_var(--accent-line)]" : "text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]");

function ResultCard({ message: m, engine }: { message: VyxMessage; engine: string }) {
  const columns = useMemo(() => m.columns!.map((c) => c.name), [m.columns]);
  const rows = m.rows!;
  const chart = m.chart;
  const [tab, setTab] = useState<"table" | "chart">(chart ? "chart" : "table");
  const chartRef = useRef<ChartHandle>(null);
  const spec = useMemo(() => {
    if (!chart) return null;
    const points = rows.map((r) => Object.fromEntries(columns.map((n, i) => [n, r[i]])));
    return vyxChartSpec(chart.type, points, chart.x, chart.y);
  }, [chart, columns, rows]);

  return (
    <div className="overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]">
      <div className="flex h-10 items-center gap-1 border-b border-[var(--divider)] bg-[var(--raised)] px-2">
        <button type="button" aria-pressed={tab === "table"} onClick={() => setTab("table")} className={SEG(tab === "table")}><Table2 size={14} />Table</button>
        {chart && <button type="button" aria-pressed={tab === "chart"} onClick={() => setTab("chart")} className={SEG(tab === "chart")}><BarChart3 size={14} />{chart.type} chart</button>}
        <span className="ml-auto mr-1 text-[12px] text-[var(--muted)] tnum">{m.row_count?.toLocaleString()} row{m.row_count === 1 ? "" : "s"}{m.truncated ? ", limit reached" : ""}</span>
        <ExportMenu frame={() => ({ columns: m.columns!, rows })} fileName="vyx-result" full={m.sql && readsRows(m.sql) ? { statement: m.sql, engine } : null} />
        {chart && tab === "chart" && <ChartActions handle={chartRef} spec={spec} name="vyx-chart" />}
      </div>
      {chart && tab === "chart" ? (
        <div className="h-[280px] p-3" title={chart.reason}>
          <VizChart ref={chartRef} spec={spec} empty="The result has nothing to chart." />
        </div>
      ) : rows.length === 0 ? (
        <div className="px-3 py-6 text-center text-[var(--muted)]">The query returned no rows.</div>
      ) : (
        <DataGrid columns={m.columns!} rows={rows} maxHeight={360} toolbar={false} download={false} footer={false} truncated={m.truncated} />
      )}
    </div>
  );
}

type Props = {
  message: VyxMessage; space: VyxSpace; onChange: (m: VyxMessage) => void; onSpaceChange: (s: VyxSpace) => void;
  /** Ask a question in this chat: follow-up chips and Regenerate use it. */
  onAsk: (question: string) => void;
  canAsk: boolean;
  /** Only the newest answer offers its follow-up questions. */
  isLast: boolean;
  busy: boolean;
};

export default function MessageView({ message: m, space, onChange, onSpaceChange, onAsk, canAsk, isLast, busy }: Props) {
  const [showSql, setShowSql] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(m.sql ?? "");
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [commentOpen, setCommentOpen] = useState(false);
  const [comment, setComment] = useState("");
  const [showAttempts, setShowAttempts] = useState(false);
  const canEdit = space.access === "CAN_EDIT" || space.access === "CAN_MANAGE";
  const certified = m.sql != null && space.example_sqls.some((e) => e.sql.trim() === m.sql?.trim());

  async function rerun() {
    setRunning(true);
    setError(null);
    try {
      const r = await api<{ message: VyxMessage }>(`/api/vyx/spaces/${space.id}/run`, { method: "POST", quiet: true, body: JSON.stringify({ sql: draft, message_id: m.id }) });
      onChange(r.message);
      setEditing(false);
      setDraft(r.message.sql ?? draft);
    } catch (e) { setError((e as Error).message); } finally { setRunning(false); }
  }

  async function rate(value: -1 | 0 | 1, note?: string) {
    try {
      onChange(await api<VyxMessage>(`/api/vyx/messages/${m.id}/feedback`, { method: "POST", body: JSON.stringify({ value, comment: note ?? null }) }));
      toast.success(value === 0 ? "Feedback removed" : note ? "Note saved" : "Feedback saved");
    } catch (e) { toast.error(e); }
  }

  async function review(state: "requested" | "reviewed" | null) {
    try {
      onChange(await api<VyxMessage>(`/api/vyx/messages/${m.id}/review`, { method: "POST", body: JSON.stringify({ state }) }));
      toast.success(state === "requested" ? "Review requested" : state === "reviewed" ? "Marked as reviewed" : "Review cleared");
    } catch (e) { toast.error(e); }
  }

  async function certify() {
    try {
      onSpaceChange(await api<VyxSpace>(`/api/vyx/spaces/${space.id}/examples`, { method: "POST", body: JSON.stringify({ message_id: m.id }) }));
      toast.success("Saved as a certified example");
    } catch (e) { toast.error(e); }
  }

  const answered = m.sql && !m.error;
  return (
    <div className="space-y-3">
      {m.trusted && (
        <Badge tone="info" icon={<BadgeCheck />}>
          <span title={m.trusted_example ? `Answered with the certified query for "${m.trusted_example.question}"` : "Answered with a certified query"}>Trusted</span>
        </Badge>
      )}
      {m.kind === "clarification" ? (
        <div className="rounded-xl border border-[var(--accent-2-line)] bg-[var(--accent-2-bg)] p-3">
          <div className="mb-1 flex items-center gap-1.5 text-[12px] font-semibold text-[var(--accent-2)]"><CircleHelp size={14} />Vyx needs more detail</div>
          <Markdown>{m.content}</Markdown>
        </div>
      ) : m.content && <Markdown>{m.content}</Markdown>}
      {m.error && <ErrorBanner>{m.error}</ErrorBanner>}
      {error && <ErrorBanner>{error}</ErrorBanner>}
      {m.kind === "confirmation" && m.sql && !m.error && !m.columns && (
        <div className="rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] p-3">
          <div className="mb-2 text-[var(--warn)]">This statement changes data and has not run. Review the code, then confirm.</div>
          <pre className="mono mb-2 max-h-[240px] overflow-auto whitespace-pre-wrap break-words rounded-md border border-[var(--divider)] bg-[var(--surface-1)] p-2 text-[12px] leading-4 text-[var(--text)]">{m.sql}</pre>
          <Button variant="primary" loading={running} disabled={!canAsk} onClick={rerun}>Confirm and run</Button>
        </div>
      )}

      {m.attempts && m.attempts.length > 0 && (
        <div className="rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2 text-[var(--warn)]">
          {m.error ? "Both attempts failed." : "The first attempt failed, so Vyx retried with the error."}{" "}
          <button type="button" className="cursor-pointer underline" onClick={() => setShowAttempts((s) => !s)}>{showAttempts ? "Hide details" : "Show details"}</button>
          {showAttempts && m.attempts.map((a, i) => (
            <div key={i} className="mt-2 text-[var(--muted)]">
              <div className="text-[var(--err)]">{a.error}</div>
              <pre className="mono mt-1 overflow-auto rounded-md border border-[var(--divider)] bg-[var(--surface-1)] p-2 text-[12px] leading-4 text-[var(--text)]">{a.sql}</pre>
            </div>
          ))}
        </div>
      )}

      {m.sql && (
        <div>
          <button type="button" aria-expanded={showSql} onClick={() => setShowSql((s) => !s)} className="inline-flex h-6 cursor-pointer items-center gap-1 rounded text-[var(--link)] hover:underline">
            {showSql ? <ChevronDown size={16} /> : <ChevronRight size={16} />}<Code2 size={14} />{showSql ? "Hide code" : "Show code"}
          </button>
          {showSql && (
            <div className="mt-2 overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)]">
              <div className="flex h-9 items-center gap-1 border-b border-[var(--divider)] bg-[var(--raised)] px-2">
                <Badge tone="cyan">SQL on {space.engine}</Badge>
                <span className="ml-auto" />
                {!editing && <Button size="sm" variant="ghost" icon={<Pencil />} onClick={() => { setDraft(m.sql ?? ""); setEditing(true); }}>Edit</Button>}
                <Button size="sm" variant="ghost" icon={<Copy />} onClick={() => { void copyText(m.sql ?? "", "SQL"); }}>Copy</Button>
                <Button size="sm" variant="ghost" icon={<ExternalLink />} href={`/sql?query=${encodeURIComponent(m.sql)}`}>Open in SQL Editor</Button>
              </div>
              {editing ? (
                <div className="p-2">
                  <TextArea value={draft} onChange={(e) => setDraft(e.target.value)} rows={Math.min(14, Math.max(4, draft.split("\n").length + 1))} aria-label="SQL" spellCheck={false} className="mono text-[12px] leading-4" />
                  <div className="mt-2 flex gap-2">
                    <Button variant="primary" disabled={!draft.trim()} loading={running} onClick={rerun}>Validate and run</Button>
                    <Button onClick={() => setEditing(false)}>Cancel</Button>
                  </div>
                </div>
              ) : <pre className="mono max-h-[320px] overflow-auto whitespace-pre-wrap break-words p-3 text-[12px] leading-5">{m.sql}</pre>}
            </div>
          )}
        </div>
      )}

      {m.columns && m.rows && <ResultCard key={`${m.id}-${m.sql}`} message={m} engine={space.engine} />}

      <div className="flex flex-wrap items-center gap-1">
        {answered && canAsk && (
          <>
            <IconButton size="sm" label="Good answer" active={m.feedback === 1} onClick={() => { setCommentOpen(false); void rate(m.feedback === 1 ? 0 : 1); }}
              icon={<ThumbsUp className={m.feedback === 1 ? "fill-[var(--ok)] text-[var(--ok)]" : ""} />} />
            <IconButton size="sm" label="Bad answer" active={m.feedback === -1} onClick={() => { void rate(m.feedback === -1 ? 0 : -1); setCommentOpen(m.feedback !== -1); }}
              icon={<ThumbsDown className={m.feedback === -1 ? "fill-[var(--err)] text-[var(--err)]" : ""} />} />
          </>
        )}
        {m.content && <IconButton size="sm" label="Copy answer" icon={<Copy />} onClick={() => { void copyText(m.content, "Answer"); }} />}
        {m.question && canAsk && <IconButton size="sm" label="Regenerate answer" icon={<RefreshCw />} disabled={busy} onClick={() => onAsk(m.question!)} />}
        {answered && (
          <Menu align="start" trigger={<IconButton size="sm" label="More actions" icon={<MoreHorizontal />} />}
            items={[
              m.review === "requested" && canEdit ? { label: "Mark as reviewed", onSelect: () => { void review("reviewed"); } }
                : m.review ? { label: m.review === "reviewed" ? "Reviewed" : "Review requested", disabled: true }
                : { label: "Request review", onSelect: () => { void review("requested"); } },
              ...(canEdit && !certified ? [{ label: "Save as certified example", onSelect: certify }] : []),
              ...(certified ? [{ label: "Certified example", disabled: true }] : []),
            ]} />
        )}
        {m.review && <Badge tone={m.review === "reviewed" ? "ok" : "warn"} className="ml-1">{m.review === "reviewed" ? "Reviewed" : "Review requested"}</Badge>}
        <span className="ml-auto flex items-center gap-3 text-[12px] text-[var(--muted)]">
          {m.model && <span className="max-w-[200px] truncate">{m.model}</span>}
          {m.duration_ms != null && <span className="tnum">{fmtMs(m.duration_ms)}</span>}
        </span>
      </div>
      {commentOpen && m.feedback === -1 && (
        <div className="flex gap-2">
          <Input wrapperClassName="min-w-0 flex-1" value={comment} onChange={(e) => setComment(e.target.value)} aria-label="What was wrong"
            placeholder="What was wrong? Vyx sees this next time (optional)" onKeyDown={(e) => { if (e.key === "Enter") { void rate(-1, comment.trim() || undefined); setCommentOpen(false); } }} />
          <Button onClick={async () => { await rate(-1, comment.trim() || undefined); setCommentOpen(false); }}>Save note</Button>
        </div>
      )}
      {m.feedback === -1 && m.feedback_comment && !commentOpen && <div className="break-words text-[12px] text-[var(--muted)]">Your note: {m.feedback_comment}</div>}
      {m.feedback === 1 && <div className="text-[12px] text-[var(--muted)]">Thanks. Vyx will use this answer as an example for similar questions.</div>}
      {isLast && canAsk && m.suggestions && m.suggestions.length > 0 && (
        <div role="group" aria-label="Suggested follow-up questions" className="flex flex-wrap gap-2 pt-1">
          {m.suggestions.map((s) => (
            <Chip key={s} disabled={busy} onClick={() => onAsk(s)} icon={<Sparkles className="text-[var(--accent-2)]" />} className="max-w-full"><span className="truncate">{s}</span></Chip>
          ))}
        </div>
      )}
    </div>
  );
}
