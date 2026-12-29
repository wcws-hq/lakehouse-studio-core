// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { ArrowDown, ArrowUp, GitBranch, GitCommitHorizontal } from "lucide-react";
import { Badge, Button, Dialog, Field, Skeleton, StatusDot, TextArea, toast } from "@/components/shell";
import type { NodeLink, Status } from "./types";
import { ErrorBox, GIT_WRITE_REASON, StatusLetter, get, send, useCanChangeGit, useLoad } from "./ui";

function CommitDialog({ link, onClose, onDone }: { link: NodeLink; onClose: () => void; onDone: () => void }) {
  const status = useLoad(`nb-status:${link.repo_id}`, () => get<Status>(`/repos/${link.repo_id}/status`));
  const [message, setMessage] = useState("");
  const [push, setPush] = useState(false);
  const [busy, setBusy] = useState(false);

  const s = status.data;
  const file = s?.files.find((f) => f.path === link.path);
  const others = s ? s.files.filter((f) => f.staged && !f.conflict && f.path !== link.path) : [];
  const nothing = !!s && !file;

  const submit = async () => {
    if (!message.trim() || busy || !file) return;
    setBusy(true);
    try {
      await send("POST", `/repos/${link.repo_id}/stage`, { paths: [link.path] });
      const c = await send<{ sha: string; branch: string }>("POST", `/repos/${link.repo_id}/commit`, { message: message.trim() });
      onDone();
      toast.success(`Committed ${c.sha.slice(0, 7)} on ${c.branch}`);
      if (push) {
        try { await send("POST", `/repos/${link.repo_id}/push`); toast.success("Pushed to the remote"); }
        catch (e) { toast.error(e); }
      }
      onClose();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  };

  return (
    <Dialog title="Commit to Git" onClose={onClose} width={520} description={`${link.repo_name} on ${link.branch ?? "a detached HEAD"}`} footer={<>
      <Button onClick={onClose} disabled={busy}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!message.trim() || !file || file.conflict} onClick={submit}>Commit</Button>
    </>}>
      <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        {status.error && <ErrorBox onRetry={status.reload}>{status.error}</ErrorBox>}
        {!s && !status.error && <div role="status" aria-label="Loading status" className="flex flex-col gap-2"><Skeleton className="h-9 w-full" /><Skeleton className="h-3 w-2/3" /></div>}
        {file && (
          <div className="flex items-center gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] px-3 py-2">
            <StatusLetter code={file.conflict ? "U" : file.untracked ? "?" : file.staged && !file.unstaged ? file.index : file.worktree} />
            <span className="min-w-0 flex-1 truncate font-mono text-[12px]" title={link.path}>{link.path}</span>
            {file.staged && <Badge tone="ok">Staged</Badge>}
            {file.conflict && <Badge tone="err">Conflict</Badge>}
          </div>
        )}
        {nothing && <div className="text-[var(--muted)]">This notebook has no uncommitted changes.</div>}
        {file?.conflict && <ErrorBox>This file has a merge conflict. Resolve it in the Git folder first.</ErrorBox>}
        {others.length > 0 && (
          <div className="rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2">
            {others.length} other file{others.length === 1 ? " is" : "s are"} already staged in this repository and will be part of this commit: {others.map((f) => f.path).join(", ")}.
          </div>
        )}
        <Field label="Commit message" required>
          <TextArea value={message} onChange={(e) => setMessage(e.target.value)} rows={3} placeholder="Describe the change" />
        </Field>
        <label className="flex cursor-pointer items-center gap-2"><input type="checkbox" checked={push} onChange={(e) => setPush(e.target.checked)} className="size-4 accent-[var(--accent)]" />Push after commit</label>
      </form>
    </Dialog>
  );
}

/** Git status chip for a notebook that lives in a Git folder; renders nothing for other notebooks. */
export default function NotebookGitControl({ nodeId }: { nodeId: string }) {
  const q = useLoad(`nb-link:${nodeId}`, () => get<{ link: NodeLink | null }>(`/links/node/${nodeId}`).then((r) => r.link), { focus: true, interval: 15000 });
  const [open, setOpen] = useState(false);
  const link = q.data;
  const canChange = useCanChangeGit();
  if (!link) return null;
  const dirty = link.changed || link.staged;
  return (
    <>
      <Link href={`/workspace/repos?repo=${link.repo_id}&tab=changes`} className="flex h-6 max-w-[320px] items-center gap-2 rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-2 text-[13px] transition-colors hover:border-[var(--muted)] hover:bg-[var(--surface-3)]"
        title={`${link.repo_name}, branch ${link.branch ?? "detached"}. Open the Git folder.`}>
        <GitBranch size={14} className="shrink-0 text-[var(--accent-5)]" />
        <span className="min-w-0 truncate">{link.repo_name} / {link.branch ?? "detached"}</span>
        {link.conflict ? <Badge tone="err">Conflict</Badge> : dirty ? <Badge tone="warn">{link.staged && !link.changed ? "Staged" : "Modified"}</Badge> : <span className="inline-flex shrink-0 items-center gap-1.5 text-[var(--muted)]"><StatusDot tone="ok" />Clean</span>}
        {link.ahead > 0 && <span className="inline-flex shrink-0 items-center text-[var(--ok)]"><ArrowUp size={12} />{link.ahead}</span>}
        {link.behind > 0 && <span className="inline-flex shrink-0 items-center text-[var(--warn)]"><ArrowDown size={12} />{link.behind}</span>}
      </Link>
      <Button size="sm" icon={<GitCommitHorizontal />} disabled={!dirty || link.conflict || !canChange} title={canChange ? undefined : GIT_WRITE_REASON} onClick={() => setOpen(true)}>Commit</Button>
      {open && <CommitDialog link={link} onClose={() => setOpen(false)} onDone={q.reload} />}
    </>
  );
}
