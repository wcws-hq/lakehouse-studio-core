// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Badge, Button, toast } from "@/components/shell";
import { CodeView } from "./Monaco";
import type { RepoCtx } from "./ctx";
import type { ConflictData, Status } from "./types";
import { ErrorBox, GIT_WRITE_REASON, PaneSkeleton, get, qs, send, useLoad } from "./ui";

const MARKERS = /^(<{7}|>{7})(\s|$)/m;

function Pane({ title, badge, children }: { title: string; badge?: string; children: React.ReactNode }) {
  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col border-r border-[var(--divider)] last:border-r-0">
      <div className="flex h-8 shrink-0 items-center gap-2 border-b border-[var(--divider)] bg-[var(--raised)] px-3">
        <span className="min-w-0 truncate font-semibold">{title}</span>
        {badge && <Badge tone="warn">{badge}</Badge>}
      </div>
      <div className="min-h-0 flex-1">{children}</div>
    </div>
  );
}

function Editor({ ctx, data, onResolved }: { ctx: RepoCtx; data: ConflictData; onResolved: () => void }) {
  const [result, setResult] = useState(data.result);
  // True after taking the side that deleted the file: resolving then removes the file instead of writing text.
  const [remove, setRemove] = useState(false);
  const [showBase, setShowBase] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const key = `${ctx.id}/conflict`;
  const hasMarkers = !remove && MARKERS.test(result);

  const edit = (text: string) => { setRemove(false); setResult(text); };
  const take = (side: "ours" | "theirs") => { setResult(data[side]); setRemove(data[`${side}_missing`]); };
  const both = () => edit(data.ours + (data.ours && !data.ours.endsWith("\n") ? "\n" : "") + data.theirs);

  const resolve = async () => {
    if (hasMarkers) { setErr("The result still contains conflict markers (<<<<<<< or >>>>>>>). Remove them, or take one side, before marking the file as resolved."); return; }
    setBusy(true);
    setErr(null);
    try {
      ctx.setStatus(await send<Status>("POST", `/repos/${ctx.id}/conflict/resolve`, remove ? { path: data.path, remove: true } : { path: data.path, content: result }));
      toast.success(`Resolved ${data.path}`);
      onResolved();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-[var(--divider)] px-3 py-2">
        <span className="mr-2 min-w-0 truncate font-semibold" title={data.path}>{data.path}</span>
        <Badge tone="err">Conflict</Badge>
        <span className="ml-auto flex flex-wrap items-center gap-2">
          {data.base !== "" && (
            <label className="flex cursor-pointer items-center gap-1.5"><input type="checkbox" checked={showBase} onChange={(e) => setShowBase(e.target.checked)} className="size-4 accent-[var(--accent)]" />Show base</label>
          )}
          <Button size="sm" onClick={() => take("ours")}>Take ours</Button>
          <Button size="sm" onClick={() => take("theirs")}>Take theirs</Button>
          <Button size="sm" onClick={both}>Take both</Button>
          <Button size="sm" variant="primary" loading={busy} disabled={!ctx.canChange} title={ctx.canChange ? undefined : GIT_WRITE_REASON} onClick={resolve}>Mark as resolved</Button>
        </span>
      </div>
      {err && <div className="shrink-0 px-3 pt-2"><ErrorBox>{err}</ErrorBox></div>}
      <div className="flex min-h-0 flex-1 flex-col">
        <div className="flex min-h-0 basis-1/2 border-b border-[var(--divider)]">
          <Pane title={`Ours: ${data.ours_label}`} badge={data.ours_missing ? "Deleted here" : undefined}>
            <CodeView path={data.path} modelKey={`${key}/ours`} value={data.ours} readOnly />
          </Pane>
          <Pane title={`Theirs: ${data.theirs_label}`} badge={data.theirs_missing ? "Deleted there" : undefined}>
            <CodeView path={data.path} modelKey={`${key}/theirs`} value={data.theirs} readOnly />
          </Pane>
          {showBase && (
            <Pane title="Base (common ancestor)">
              <CodeView path={data.path} modelKey={`${key}/base`} value={data.base} readOnly />
            </Pane>
          )}
        </div>
        <div className="flex min-h-0 basis-1/2 flex-col">
          <div className="flex h-8 shrink-0 items-center gap-2 border-b border-[var(--divider)] bg-[var(--raised)] px-3">
            <span className="font-semibold">Result</span>
            <span className="text-[12px] text-[var(--muted)]">{remove ? "The file will be deleted" : hasMarkers ? "Still has conflict markers" : "No conflict markers left"}</span>
          </div>
          <div className="min-h-0 flex-1"><CodeView path={data.path} modelKey={`${key}/result`} value={result} onChange={edit} /></div>
        </div>
      </div>
    </div>
  );
}

export default function ConflictView({ ctx, path, onResolved }: { ctx: RepoCtx; path: string; onResolved: () => void }) {
  const q = useLoad(`conflict:${ctx.id}:${path}`, () => get<ConflictData>(`/repos/${ctx.id}/conflict${qs({ path })}`));
  if (q.error) return <div className="p-3"><ErrorBox onRetry={q.reload}>{q.error}</ErrorBox></div>;
  if (!q.data) return <PaneSkeleton label="Loading conflict" />;
  return <Editor ctx={ctx} data={q.data} onResolved={onResolved} />;
}
