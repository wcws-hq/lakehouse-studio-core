// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { GitMerge, Minus, Plus, TriangleAlert, Undo2 } from "lucide-react";
import { Badge, Button, EmptyState, IconButton, TextArea, cx, toast, type BadgeTone } from "@/components/shell";
import ConflictView from "./ConflictView";
import { ConfirmDialog } from "./Dialogs";
import { DiffView } from "./Monaco";
import type { RepoCtx } from "./ctx";
import type { DiffData, FileChange, Status } from "./types";
import { ErrorBox, GIT_WRITE_REASON, PaneSkeleton, StatusLetter, dirName, fileName, get, qs, send, statusName, useLoad } from "./ui";

type Group = "conflict" | "staged" | "changes";


function letterFor(f: FileChange, g: Group) {
  if (g === "conflict") return "U";
  if (g === "staged") return f.index;
  return f.untracked ? "?" : f.worktree;
}

function FileRow({ f, group, selected, disabled, reason, onSelect, onStage, onUnstage, onDiscard }:
  { f: FileChange; group: Group; selected: boolean; disabled: boolean; reason?: string; onSelect: () => void; onStage?: () => void; onUnstage?: () => void; onDiscard?: () => void }) {
  const letter = letterFor(f, group);
  return (
    <div className={cx("group flex h-8 items-center gap-2 pl-3 pr-1", selected ? "bg-[var(--selected)]" : "hover:bg-[var(--hover)]")}>
      <button type="button" onClick={onSelect} title={`${statusName(letter === "U" && f.untracked ? "?" : letter)}: ${f.path}`} className="flex min-w-0 flex-1 cursor-pointer items-center gap-2 text-left">
        <StatusLetter code={letter} />
        <span className="min-w-0 truncate"><span>{fileName(f.path)}</span>{dirName(f.path) && <span className="ml-2 text-[12px] text-[var(--muted)]">{dirName(f.path)}</span>}</span>
      </button>
      <span className="flex shrink-0 items-center opacity-0 group-focus-within:opacity-100 group-hover:opacity-100">
        {onDiscard && <IconButton label={f.untracked ? `Delete untracked ${f.path}` : `Discard changes in ${f.path}`} icon={<Undo2 />} size="sm" disabled={disabled} title={reason} onClick={onDiscard} />}
        {onStage && <IconButton label={`Stage ${f.path}`} icon={<Plus />} size="sm" disabled={disabled} title={reason} onClick={onStage} />}
        {onUnstage && <IconButton label={`Unstage ${f.path}`} icon={<Minus />} size="sm" disabled={disabled} title={reason} onClick={onUnstage} />}
      </span>
    </div>
  );
}

function GroupHeader({ title, count, tone, action }: { title: string; count: number; tone?: BadgeTone; action?: React.ReactNode }) {
  return (
    <div className="flex h-8 items-center gap-2 border-b border-[var(--divider)] bg-[var(--raised)] px-3">
      <span className="font-semibold">{title}</span>
      <Badge tone={tone}>{count}</Badge>
      <span className="ml-auto">{action}</span>
    </div>
  );
}

function DiffPane({ ctx, path, mode, sig }: { ctx: RepoCtx; path: string; mode: "worktree" | "staged"; sig: string }) {
  const diff = useLoad(`diff:${ctx.id}:${mode}:${path}:${sig}`, () => get<DiffData>(`/repos/${ctx.id}/diff${qs({ path, mode })}`));
  const d = diff.data;
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-9 shrink-0 items-center gap-2 border-b border-[var(--divider)] px-3">
        <span className="min-w-0 truncate font-semibold" title={path}>{path}</span>
        {d && <span className="shrink-0 text-[12px] text-[var(--muted)]">{d.labels[0]} to {d.labels[1]}</span>}
        {d?.added && <Badge tone="ok">New file</Badge>}
        {d?.deleted && <Badge tone="err">Deleted</Badge>}
      </div>
      <div className="min-h-0 flex-1">
        {diff.error && <div className="p-3"><ErrorBox onRetry={diff.reload}>{diff.error}</ErrorBox></div>}
        {!d && !diff.error && <PaneSkeleton label="Loading diff" />}
        {d?.binary && <EmptyState compact title="Binary file" description="A binary file has no text diff." />}
        {d && !d.binary && d.too_large && <EmptyState compact title="File too large to compare" description="Open the Files tab to view it, or compare it with a local git client." />}
        {d && !d.binary && !d.too_large && <DiffView original={d.original} modified={d.modified} path={path} modelKey={`${ctx.id}/${mode}`} />}
      </div>
    </div>
  );
}

export default function ChangesTab({ ctx }: { ctx: RepoCtx }) {
  const { id, status, setStatus, canChange } = ctx;
  const [sel, setSel] = useState<{ path: string; group: Group } | null>(null);
  // null until the user types: while a merge is in progress the box shows the default merge message.
  const [message, setMessage] = useState<string | null>(null);
  const [acting, setActing] = useState(false);
  const [committing, setCommitting] = useState(false);
  const [discard, setDiscard] = useState<FileChange | null>(null);
  const [abort, setAbort] = useState(false);

  if (!status) return <PaneSkeleton label="Loading changes" />;

  const conflicts = status.files.filter((f) => f.conflict);
  const staged = status.files.filter((f) => !f.conflict && f.staged);
  const changes = status.files.filter((f) => !f.conflict && (f.unstaged || f.untracked));
  const lists: Record<Group, FileChange[]> = { conflict: conflicts, staged, changes };
  const current = sel
    ? (lists[sel.group].some((f) => f.path === sel.path) ? sel.group : (["conflict", "staged", "changes"] as Group[]).find((g) => lists[g].some((f) => f.path === sel.path)))
    : undefined;
  const open = sel && current ? { path: sel.path, group: current } : null;
  const openFile = open ? lists[open.group].find((f) => f.path === open.path) : undefined;

  const op = async (action: "stage" | "unstage" | "discard", paths?: string[]) => {
    setActing(true);
    try {
      setStatus(await send<Status>("POST", `/repos/${id}/${action}`, paths ? { paths } : {}));
      if (action === "discard" && paths) toast.success(`Discarded changes in ${paths[0]}`);
    }
    catch (e) { toast.error(e); }
    finally { setActing(false); }
  };

  const effectiveMessage = (message ?? status.merging?.message ?? "").trim();
  const canCommit = conflicts.length === 0 && (staged.length > 0 || !!status.merging) && effectiveMessage !== "";
  const locked = acting || !canChange;
  const why = canChange ? undefined : GIT_WRITE_REASON;
  const commit = async () => {
    setCommitting(true);
    try {
      const r = await send<{ sha: string; branch: string; status: Status }>("POST", `/repos/${id}/commit`, { message: effectiveMessage });
      setStatus(r.status);
      setMessage(null);
      toast.success(`Committed ${r.sha.slice(0, 7)} on ${r.branch}`);
    } catch (e) { toast.error(e); }
    finally { setCommitting(false); }
  };

  const sig = (f: FileChange | undefined) => `${status.head}:${f?.index}${f?.worktree}`;
  const nothing = status.files.length === 0;

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)] md:flex-row">
      <div className="flex max-h-[65%] w-full shrink-0 flex-col border-b border-[var(--divider)] md:max-h-none md:w-[380px] md:border-b-0 md:border-r">
        {status.merging && (
          <div className="flex shrink-0 flex-col gap-2 border-b border-[var(--divider)] bg-[var(--warn-bg)] px-3 py-2">
            <span className="flex items-center gap-2 font-semibold"><GitMerge size={14} />Merge in progress: {status.merging.name}</span>
            <span className="text-[var(--muted)]">{conflicts.length > 0 ? "Resolve every conflicted file, then commit to finish the merge." : "All conflicts are resolved. Commit to finish the merge."}</span>
            <Button size="sm" variant="danger" className="self-start" disabled={locked || committing} title={why} onClick={() => setAbort(true)}>Abort merge</Button>
          </div>
        )}
        <div className="min-h-0 flex-1 overflow-auto">
          {nothing && <EmptyState compact title="No changes" description="The working tree matches the last commit. Edit a file in the Files tab to see changes here." />}
          {conflicts.length > 0 && (
            <section>
              <GroupHeader title="Conflicts" count={conflicts.length} tone="err" />
              {conflicts.map((f) => <FileRow key={f.path} f={f} group="conflict" disabled={locked} reason={why} selected={open?.group === "conflict" && open.path === f.path} onSelect={() => setSel({ path: f.path, group: "conflict" })} />)}
            </section>
          )}
          {staged.length > 0 && (
            <section>
              <GroupHeader title="Staged changes" count={staged.length} tone="ok" action={<Button size="sm" variant="ghost" disabled={locked} title={why} onClick={() => op("unstage")}>Unstage all</Button>} />
              {staged.map((f) => <FileRow key={f.path} f={f} group="staged" disabled={locked} reason={why} selected={open?.group === "staged" && open.path === f.path} onSelect={() => setSel({ path: f.path, group: "staged" })} onUnstage={() => op("unstage", [f.path])} />)}
            </section>
          )}
          {changes.length > 0 && (
            <section>
              <GroupHeader title="Changes" count={changes.length} tone="warn" action={<Button size="sm" variant="ghost" disabled={locked} title={why} onClick={() => op("stage")}>Stage all</Button>} />
              {changes.map((f) => <FileRow key={f.path} f={f} group="changes" disabled={locked} reason={why} selected={open?.group === "changes" && open.path === f.path} onSelect={() => setSel({ path: f.path, group: "changes" })}
                onStage={() => op("stage", [f.path])} onDiscard={() => setDiscard(f)} />)}
            </section>
          )}
        </div>
        <div className="flex shrink-0 flex-col gap-2 border-t border-[var(--divider)] p-3">
          <TextArea value={message ?? status.merging?.message ?? ""} onChange={(e) => setMessage(e.target.value)} rows={3} aria-label="Commit message" placeholder="Commit message" disabled={committing || !canChange} title={why}
            onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey) && canCommit && !committing) commit(); }} />
          {conflicts.length > 0 && <span className="flex items-center gap-1 text-[12px] text-[var(--warn)]"><TriangleAlert size={12} />Resolve the conflicts before committing.</span>}
          <Button variant="primary" loading={committing} disabled={!canCommit || locked} title={why} onClick={commit}>
            {status.merging ? "Commit merge" : staged.length > 0 ? `Commit ${staged.length} file${staged.length === 1 ? "" : "s"}` : "Commit"}
          </Button>
        </div>
      </div>

      <div className="min-h-0 min-w-0 flex-1">
        {!open && <EmptyState title="Select a file" description="Pick a changed file to compare it with the last commit." />}
        {open?.group === "conflict" && <ConflictView key={open.path} ctx={ctx} path={open.path} onResolved={() => setSel(null)} />}
        {open && open.group !== "conflict" && <DiffPane key={`${open.group}:${open.path}`} ctx={ctx} path={open.path} mode={open.group === "staged" ? "staged" : "worktree"} sig={sig(openFile)} />}
      </div>

      {discard && (
        <ConfirmDialog title={discard.untracked ? "Delete untracked file" : "Discard changes"} action={discard.untracked ? "Delete file" : "Discard changes"} danger onClose={() => setDiscard(null)}
          onConfirm={() => op("discard", [discard.path])}>
          {discard.untracked ? `${discard.path} is not tracked by Git. Discarding deletes it from the working tree.` : `Discard all unstaged changes in ${discard.path}? They cannot be recovered.`}
        </ConfirmDialog>
      )}
      {abort && (
        <ConfirmDialog title="Abort merge" action="Abort merge" danger onClose={() => setAbort(false)}
          onConfirm={async () => { setStatus(await send<Status>("POST", `/repos/${id}/merge/abort`)); setSel(null); toast.success("Merge aborted"); }}>
          Abort the merge and return to the state before it started? Conflict resolutions you made are lost.
        </ConfirmDialog>
      )}
    </div>
  );
}
