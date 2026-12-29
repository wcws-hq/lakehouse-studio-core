// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { Badge, Button, EmptyState, cx, toast } from "@/components/shell";
import { DiffView } from "./Monaco";
import type { RepoCtx } from "./ctx";
import type { Commit, CommitDetail, CommitFile, DiffData } from "./types";
import { ErrorBox, PaneSkeleton, StatusLetter, dirName, fileName, fullTime, get, qs, relTime, useLoad } from "./ui";

const PAGE = 40;

function RefBadges({ refs }: { refs: string[] }) {
  return <>{refs.filter((r) => !r.endsWith("/HEAD")).map((r) => <Badge key={r} tone={r.startsWith("HEAD") ? "info" : r.startsWith("tag:") ? "warn" : "neutral"}>{r.replace("HEAD -> ", "").replace("tag: ", "")}</Badge>)}</>;
}

function CommitDiff({ ctx, sha, file }: { ctx: RepoCtx; sha: string; file: CommitFile }) {
  const diff = useLoad(`commitdiff:${ctx.id}:${sha}:${file.path}`, () => get<DiffData>(`/repos/${ctx.id}/diff${qs({ path: file.path, mode: "commit", sha })}`));
  const d = diff.data;
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-8 shrink-0 items-center gap-2 border-b border-[var(--divider)] px-3">
        <span className="min-w-0 truncate font-semibold" title={file.path}>{file.path}</span>
        {d && <span className="shrink-0 text-[12px] text-[var(--muted)]">{d.labels[0]} to {d.labels[1]}</span>}
      </div>
      <div className="min-h-0 flex-1">
        {diff.error && <div className="p-3"><ErrorBox onRetry={diff.reload}>{diff.error}</ErrorBox></div>}
        {!d && !diff.error && <PaneSkeleton label="Loading diff" />}
        {d?.binary && <EmptyState compact title="Binary file" description="A binary file has no text diff." />}
        {d && !d.binary && d.too_large && <EmptyState compact title="File too large to compare" />}
        {d && !d.binary && !d.too_large && <DiffView original={d.original} modified={d.modified} path={file.path} modelKey={`${ctx.id}/commit/${sha}`} />}
      </div>
    </div>
  );
}

function CommitPane({ ctx, sha }: { ctx: RepoCtx; sha: string }) {
  const q = useLoad(`commit:${ctx.id}:${sha}`, () => get<CommitDetail>(`/repos/${ctx.id}/commits/${sha}`));
  const [picked, setPicked] = useState<string | null>(null);
  const c = q.data;
  if (q.error) return <div className="p-3"><ErrorBox onRetry={q.reload}>{q.error}</ErrorBox></div>;
  if (!c) return <PaneSkeleton label="Loading commit" />;
  const file = c.files.find((f) => f.path === picked) ?? c.files[0];
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="max-h-[40%] shrink-0 overflow-auto break-words border-b border-[var(--divider)] p-3">
        <div className="text-[16px] font-semibold leading-6">{c.subject}</div>
        {c.body && <pre className="mt-1 whitespace-pre-wrap font-sans text-[var(--muted)]">{c.body}</pre>}
        <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-[var(--muted)]">
          <span>{c.author} &lt;{c.email}&gt;</span>
          <span title={fullTime(c.date)}>{relTime(c.date)}</span>
          <span className="font-mono">{c.sha}</span>
        </div>
      </div>
      <div className="max-h-[32%] shrink-0 overflow-auto border-b border-[var(--divider)]">
        {c.files.length === 0 && <div className="px-3 py-2 text-[var(--muted)]">This commit changes no files.</div>}
        {c.files.map((f) => (
          <button key={f.path} type="button" onClick={() => setPicked(f.path)}
            className={cx("flex h-8 w-full cursor-pointer items-center gap-2 px-3 text-left", file?.path === f.path ? "bg-[var(--selected)]" : "hover:bg-[var(--hover)]")}>
            <StatusLetter code={f.status} />
            <span className="min-w-0 flex-1 truncate">{fileName(f.path)}{dirName(f.path) && <span className="ml-2 text-[12px] text-[var(--muted)]">{dirName(f.path)}</span>}{f.old_path && <span className="ml-2 text-[12px] text-[var(--muted)]">from {f.old_path}</span>}</span>
            <span className="shrink-0 font-mono text-[12px] text-[var(--ok)]">+{f.additions}</span>
            <span className="shrink-0 font-mono text-[12px] text-[var(--err)]">-{f.deletions}</span>
          </button>
        ))}
      </div>
      <div className="min-h-0 flex-1">
        {file ? <CommitDiff key={`${sha}:${file.path}`} ctx={ctx} sha={sha} file={file} /> : <EmptyState compact title="No file changes" />}
      </div>
    </div>
  );
}

export default function HistoryTab({ ctx }: { ctx: RepoCtx }) {
  const { id, status } = ctx;
  const head = status?.head ?? "";
  const first = useLoad(`log:${id}:${head}`, () => get<{ items: Commit[] }>(`/repos/${id}/log${qs({ limit: PAGE })}`).then((r) => r.items), { enabled: status !== null });
  const [more, setMore] = useState<{ head: string; items: Commit[]; done: boolean }>({ head: "", items: [], done: false });
  const [loadingMore, setLoadingMore] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const seen = useRef(head);
  useEffect(() => { seen.current = head; });

  const extra = more.head === head ? more : { head, items: [] as Commit[], done: false };
  const commits = [...(first.data ?? []), ...extra.items];
  const canMore = first.data !== undefined && first.data !== null && first.data.length >= PAGE && !extra.done;
  const active = commits.find((c) => c.sha === selected) ?? commits[0];

  const loadMore = async () => {
    setLoadingMore(true);
    try {
      const r = await get<{ items: Commit[] }>(`/repos/${id}/log${qs({ limit: PAGE, skip: commits.length })}`);
      if (seen.current === head) setMore({ head, items: [...extra.items, ...r.items], done: r.items.length < PAGE });
    } catch (e) { toast.error(e); }
    finally { setLoadingMore(false); }
  };

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)] md:flex-row">
      <div className="flex max-h-[55%] w-full shrink-0 flex-col border-b border-[var(--divider)] md:max-h-none md:w-[440px] md:border-b-0 md:border-r">
        <div className="min-h-0 flex-1 overflow-auto">
          {first.error && <div className="p-3"><ErrorBox onRetry={first.reload}>{first.error}</ErrorBox></div>}
          {first.loading && <PaneSkeleton label="Loading history" lines={6} />}
          {first.data?.length === 0 && <EmptyState compact title="No commits yet" description="Commit a change to start the history of this branch." />}
          {commits.map((c) => (
            <button key={c.sha} type="button" onClick={() => setSelected(c.sha)}
              className={cx("flex w-full cursor-pointer flex-col gap-1 border-b border-[var(--divider)] px-3 py-2 text-left", active?.sha === c.sha ? "bg-[var(--selected)]" : "hover:bg-[var(--hover)]")}>
              <span className="flex items-center gap-2">
                <span className="min-w-0 flex-1 truncate font-semibold">{c.subject}</span>
                {c.pushed === false && <Badge tone="warn">Unpushed</Badge>}
                {c.pushed === true && <Badge tone="ok">Pushed</Badge>}
              </span>
              <span className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-[var(--muted)]">
                <span>{c.author}</span>
                <span title={fullTime(c.date)}>{relTime(c.date)}</span>
                <span className="font-mono">{c.short}</span>
                <RefBadges refs={c.refs} />
              </span>
            </button>
          ))}
          {canMore && <div className="p-3"><Button className="w-full" loading={loadingMore} onClick={loadMore}>Load older commits</Button></div>}
        </div>
      </div>
      <div className="min-h-0 min-w-0 flex-1">
        {active ? <CommitPane key={active.sha} ctx={ctx} sha={active.sha} /> : !first.loading && <EmptyState title="Select a commit" />}
      </div>
    </div>
  );
}
