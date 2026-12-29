// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Activity, Check, Copy, History, Info, MessageSquare, Trash2, X } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, IconButton, IconTile, Skeleton, TextArea, copyText, cx, toast, type Hue } from "@/components/shell";
import LockedContent, { EncryptedLabel } from "@/components/ai-governance/LockedContent";
import { useAuth } from "@/components/auth/session";
import { ConfirmDialog } from "@/components/workspace/BrowserDialogs";
import { AI_NAME } from "@/lib/brand";
import { formatDuration, fullDate, timeAgo } from "./format";
import type { HistoryItem, QueryComment, QueryVersion, SavedQuery } from "./types";

export type RightView = "versions" | "info" | "comments" | "assistant" | "profile" | "history";

export function PanelFrame({ title, icon, hue = "blue", onClose, actions, children }: { title: string; icon: ReactNode; hue?: Hue; onClose: () => void; actions?: ReactNode; children: ReactNode }) {
  return (
    <aside className="flex h-full min-h-0 flex-col bg-[var(--bg)]" aria-label={title}>
      <div className="flex h-12 shrink-0 items-center gap-2 border-b border-[var(--divider)] pl-3 pr-2">
        <IconTile icon={icon} hue={hue} size="sm" />
        <h2 className="min-w-0 flex-1 truncate text-[13px] font-semibold">{title}</h2>
        {actions}
        <IconButton label={`Close ${title}`} icon={<X />} size="sm" onClick={onClose} />
      </div>
      <div className="min-h-0 flex-1 overflow-auto">{children}</div>
    </aside>
  );
}

/** Round initial of a person, in the accent tint. */
export function Avatar({ name }: { name: string }) {
  return <span aria-hidden className="grid size-6 shrink-0 place-items-center rounded-full bg-[var(--accent-bg)] text-[12px] font-semibold text-[var(--accent-text)] shadow-[inset_0_0_0_1px_var(--accent-line)]">{name.slice(0, 1).toUpperCase()}</span>;
}

const Muted = ({ children }: { children: ReactNode }) => <div className="px-4 py-3 text-[var(--muted)]">{children}</div>;
const ErrorLine = ({ children }: { children: ReactNode }) => <div role="alert" className="mx-3 my-2 rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)]">{children}</div>;

function RowsSkeleton({ rows = 4 }: { rows?: number }) {
  return (
    <div role="status" aria-label="Loading" className="flex flex-col gap-3 px-4 py-3">
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="flex flex-col gap-1.5"><Skeleton className="h-3.5 w-2/3" /><Skeleton className="h-3 w-1/3" /></div>
      ))}
    </div>
  );
}

export function VersionPanel({ queryId, reloadKey, selected, onSelect, onClose }: {
  queryId: string | null; reloadKey: number; selected: number | null; onSelect: (v: QueryVersion | null) => void; onClose: () => void;
}) {
  const [versions, setVersions] = useState<QueryVersion[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [confirmClear, setConfirmClear] = useState(false);

  useEffect(() => {
    if (!queryId) return;
    let cancelled = false;
    api<QueryVersion[]>(`/api/query-assets/${queryId}/versions`)
      .then((v) => { if (!cancelled) { setVersions(v); setError(null); } })
      .catch((e: Error) => { if (!cancelled) setError(e.message); });
    return () => { cancelled = true; };
  }, [queryId, reloadKey, reload]);

  async function clear() {
    if (!queryId) return;
    try {
      await api(`/api/query-assets/${queryId}/versions`, { method: "DELETE" });
      onSelect(null);
      setReload((n) => n + 1);
      toast.success("Version history cleared");
    } catch (e) { toast.error(e); }
  }

  return (
    <PanelFrame title="Version history" icon={<History />} hue="violet" onClose={onClose}
      actions={queryId && versions && versions.length > 0 ? <Button size="sm" variant="ghost" icon={<Trash2 />} onClick={() => setConfirmClear(true)}>Clear</Button> : undefined}>
      {!queryId && <Muted>Save the query to start recording versions.</Muted>}
      {queryId && (
        <>
          {error && <ErrorLine>{error}</ErrorLine>}
          {versions === null && !error && <RowsSkeleton />}
          {versions?.length === 0 && <EmptyState compact art="list" title="No versions yet" description="Each save with a changed statement adds one." />}
          <ol className="relative py-1">
            {versions?.map((v, i) => (
              <li key={v.id}>
                <button type="button" onClick={() => onSelect(selected === v.id ? null : v)} aria-pressed={selected === v.id}
                  className={cx("flex w-full items-start gap-3 border-l-2 px-4 py-2.5 text-left hover:bg-[var(--hover)]", selected === v.id ? "border-l-[var(--accent)] bg-[var(--selected)]" : "border-l-transparent")}>
                  <span className="mt-1.5 size-2 shrink-0 rounded-full bg-[var(--accent-2)] shadow-[0_0_8px_var(--accent-2)]" />
                  <span className="min-w-0 flex-1">
                    <span className="flex items-center gap-2"><span className="truncate font-medium">{fullDate(v.created_at)}</span>{i === 0 && <Badge tone="violet">Latest</Badge>}</span>
                    <span className="mt-0.5 flex items-center gap-1.5 text-[12px] text-[var(--muted)]"><Avatar name={v.author} />{v.author}</span>
                  </span>
                </button>
              </li>
            ))}
          </ol>
        </>
      )}
      {confirmClear && (
        <ConfirmDialog title="Clear version history" action="Clear history" danger onClose={() => setConfirmClear(false)} onConfirm={() => void clear()}>
          Clear the version history of this query? The current query is kept.
        </ConfirmDialog>
      )}
    </PanelFrame>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="border-b border-[var(--divider)] px-4 py-2.5">
      <div className="text-[12px] text-[var(--muted)]">{label}</div>
      <div className="mt-0.5 break-words">{children}</div>
    </div>
  );
}

export function InfoPanel({ query, computeName, onClose }: { query: SavedQuery | null; computeName: string; onClose: () => void }) {
  return (
    <PanelFrame title="Info" icon={<Info />} hue="cyan" onClose={onClose}>
      {!query && <EmptyState compact art="list" title="Not saved yet" description="This query has not been saved yet." />}
      {query && (
        <>
          <Row label="Name">{query.name}</Row>
          <Row label="Query ID"><span className="mono text-[12px]">{query.id}</span></Row>
          <Row label="Owner"><span className="flex items-center gap-2"><Avatar name={query.owner} />{query.owner}</span></Row>
          <Row label="Created">{fullDate(query.created_at)}</Row>
          <Row label="Last modified">{fullDate(query.updated_at)}</Row>
          <Row label="Compute">{computeName}</Row>
          <div className="px-4 pb-1 pt-4 font-semibold">Permissions</div>
          <div className="flex items-center gap-2 px-4 py-1.5"><Avatar name={query.owner} /><span className="flex-1 truncate">{query.owner}</span><Badge tone="info">Can manage</Badge></div>
          <Muted>Anyone who can sign in to this workspace can open this query. Query permissions are not configurable.</Muted>
        </>
      )}
    </PanelFrame>
  );
}

export function CommentsPanel({ queryId, onClose, onCount }: { queryId: string | null; onClose: () => void; onCount: (n: number) => void }) {
  const [comments, setComments] = useState<QueryComment[] | null>(null);
  const me = useAuth().status.user;
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // The parent passes a new onCount every render, so it is read through a ref; depending on it would refetch in a loop.
  const countRef = useRef(onCount);
  useEffect(() => { countRef.current = onCount; });

  useEffect(() => {
    if (!queryId) return;
    let cancelled = false;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- clear stale comments when the query changes
    setComments(null);
    api<QueryComment[]>(`/api/query-assets/${queryId}/comments`)
      .then((c) => { if (!cancelled) { setComments(c); setError(null); countRef.current(c.length); } })
      .catch((e: Error) => { if (!cancelled) setError(e.message); });
    return () => { cancelled = true; };
  }, [queryId]);

  async function add() {
    if (!queryId || !text.trim() || busy) return;
    setBusy(true);
    try {
      const c = await api<QueryComment>(`/api/query-assets/${queryId}/comments`, { method: "POST", body: JSON.stringify({ body: text.trim() }) });
      const next = [...(comments ?? []), c];
      setComments(next);
      onCount(next.length);
      setText("");
      toast.success("Comment added");
    } catch (e) { toast.error(e); } finally { setBusy(false); }
  }

  async function remove(id: string) {
    if (!queryId) return;
    try {
      await api(`/api/query-assets/${queryId}/comments/${id}`, { method: "DELETE" });
      const next = (comments ?? []).filter((c) => c.id !== id);
      setComments(next);
      onCount(next.length);
      toast.success("Comment deleted");
    } catch (e) { toast.error(e); }
  }

  return (
    <PanelFrame title="Comments" icon={<MessageSquare />} hue="amber" onClose={onClose}>
      {!queryId ? <Muted>Save the query to add comments.</Muted> : (
        <div className="flex min-h-full flex-col">
          <div className="flex-1">
            {comments === null && !error && <RowsSkeleton rows={3} />}
            {comments?.length === 0 && <EmptyState compact art="list" title="No comments yet" description="Leave a note for whoever opens this query next." />}
            {comments?.map((c) => (
              <div key={c.id} className="group border-b border-[var(--divider)] px-4 py-3">
                <div className="flex items-center gap-2">
                  <Avatar name={c.author} />
                  <span className="min-w-0 truncate font-semibold">{c.author}</span>
                  <span className="shrink-0 text-[12px] text-[var(--muted)]" title={fullDate(c.created_at)}>{timeAgo(c.created_at)}</span>
                  {(c.author === me?.username || me?.permissions.includes("admin.manage")) && (
                    <IconButton label="Delete comment" icon={<Trash2 />} size="sm" className="ml-auto opacity-0 group-hover:opacity-100 focus:opacity-100" onClick={() => void remove(c.id)} />
                  )}
                </div>
                <div className="mt-1.5 whitespace-pre-wrap break-words pl-8">{c.body}</div>
              </div>
            ))}
          </div>
          <div className="sticky bottom-0 border-t border-[var(--divider)] bg-[var(--bg)] p-3">
            {error && <div role="alert" className="mb-2 text-[var(--err)]">{error}</div>}
            <TextArea value={text} onChange={(e) => setText(e.target.value)} placeholder="Add a comment" rows={3} maxLength={4000} aria-label="Comment"
              onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) void add(); }} />
            <div className="mt-2 flex items-center justify-between">
              <span className="text-[12px] text-[var(--muted)]">Cmd+Enter to post</span>
              <Button variant="primary" size="sm" loading={busy} disabled={!text.trim()} onClick={() => void add()}>Comment</Button>
            </div>
          </div>
        </div>
      )}
    </PanelFrame>
  );
}

export function ProfilePanel({ statementId, onClose }: { statementId: string | null; onClose: () => void }) {
  const [item, setItem] = useState<HistoryItem | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!statementId) return;
    let cancelled = false;
    api<HistoryItem>(`/api/history/${statementId}`)
      .then((h) => { if (!cancelled) { setItem(h); setError(null); } })
      .catch((e: Error) => { if (!cancelled) setError(e.message); });
    return () => { cancelled = true; };
  }, [statementId]);
  const shown = item && item.id === statementId ? item : null;
  return (
    <PanelFrame title="Query profile" icon={<Activity />} hue="blue" onClose={onClose}>
      {!statementId && <EmptyState compact art="chart" title="No statement selected" description="Run a query to see its profile." />}
      {error && <ErrorLine>{error}</ErrorLine>}
      {statementId && !shown && !error && <RowsSkeleton rows={5} />}
      {shown && (
        <>
          <Row label="Status"><Badge tone={shown.status === "FAILED" ? "err" : shown.status === "CANCELED" ? "warn" : "ok"} dot>{shown.status === "FAILED" ? "Failed" : shown.status === "CANCELED" ? "Canceled" : "Finished"}</Badge></Row>
          <Row label="Total duration">{formatDuration(shown.duration_ms)}</Row>
          <Row label="Rows returned">{shown.row_count.toLocaleString()}{shown.truncated ? " (limit reached)" : ""}</Row>
          <Row label="Compute">{shown.engine}{shown.schema_name ? `, schema ${shown.schema_name}` : ""}</Row>
          <Row label="Started">{fullDate(shown.started_at)}</Row>
          <Row label="User">{shown.user}</Row>
          <Row label="Source">{shown.source}</Row>
          <Row label="Statement ID"><span className="mono text-[12px]">{shown.id}</span></Row>
          {shown.content_locked && <div className="px-4 py-2"><LockedContent /></div>}
          {shown.error && <Row label="Error"><pre className="mono whitespace-pre-wrap rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] p-2 text-[12px] text-[var(--err)]">{shown.error}</pre></Row>}
          <Row label="Statement">{shown.statement === null ? <EncryptedLabel label="Encrypted statement" /> : <pre className="mono max-h-60 overflow-auto whitespace-pre-wrap rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-2 text-[12px]">{shown.statement}</pre>}</Row>
          <div className="flex gap-2 px-4 py-3">
            <Button size="sm" icon={<Copy />} disabled={shown.statement === null} onClick={() => void copyText(shown.statement ?? "", "SQL")}>Copy statement</Button>
            <Button size="sm" href="/history">Query history</Button>
          </div>
        </>
      )}
    </PanelFrame>
  );
}

export function ExecutionHistoryPanel({ onOpen, onClose, refreshKey }: { onOpen: (h: HistoryItem) => void; onClose: () => void; refreshKey: unknown }) {
  const [items, setItems] = useState<HistoryItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    Promise.all(["SQL%20Editor", AI_NAME].map((s) => api<{ items: HistoryItem[] }>(`/api/history?source=${s}&limit=40`)))
      .then((parts) => { if (!cancelled) { setItems(parts.flatMap((p) => p.items).sort((a, b) => b.started_at.localeCompare(a.started_at)).slice(0, 40)); setError(null); } })
      .catch((e: Error) => { if (!cancelled) setError(e.message); });
    return () => { cancelled = true; };
  }, [refreshKey]);
  return (
    <PanelFrame title="Execution history" icon={<Activity />} hue="emerald" onClose={onClose} actions={<Button size="sm" variant="link" href="/history" className="mr-1">All history</Button>}>
      {error && <ErrorLine>{error}</ErrorLine>}
      {items === null && !error && <RowsSkeleton rows={5} />}
      {items?.length === 0 && <EmptyState compact art="data" title="Nothing run yet" description="Statements you run from the SQL editor show up here." />}
      {items?.map((h) => (
        <button key={h.id} type="button" disabled={h.statement === null} onClick={() => onOpen(h)} className="flex w-full items-start gap-2.5 border-b border-[var(--divider)] px-4 py-2.5 text-left hover:bg-[var(--hover)] disabled:cursor-not-allowed disabled:opacity-60" title={h.statement === null ? "This statement is encrypted" : "Open this statement in a new tab"}>
          <IconTile icon={h.status !== "FINISHED" ? <X /> : <Check />} hue={h.status === "FAILED" ? "rose" : h.status === "CANCELED" ? "amber" : "emerald"} size="xs" className="mt-0.5" />
          <span className="min-w-0 flex-1">
            <span className="mono block truncate text-[12px]">{h.statement === null ? <EncryptedLabel label="Encrypted statement" /> : h.statement.replace(/\s+/g, " ")}</span>
            <span className="mt-0.5 flex items-center gap-2 text-[12px] text-[var(--muted)]">
              <span title={fullDate(h.started_at)}>{timeAgo(h.started_at)}</span><span>{formatDuration(h.duration_ms)}</span>{h.source === AI_NAME && <Badge tone="violet">{AI_NAME}</Badge>}
            </span>
          </span>
        </button>
      ))}
    </PanelFrame>
  );
}
