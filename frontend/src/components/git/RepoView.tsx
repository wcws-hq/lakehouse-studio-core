// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { ArrowDown, ArrowUp, CloudDownload, EllipsisVertical, FolderOpen, GitBranch, GitBranchPlus, GitMerge, KeyRound, Pencil, RefreshCw, Trash2 } from "lucide-react";
import { Button, Dialog, EmptyState, Field, IconButton, Input, Menu, Page, PageHeader, Select, Skeleton, Tabs, toast, type MenuEntry } from "@/components/shell";
import ChangesTab from "./ChangesTab";
import { useCredentials } from "./Credentials";
import { ConfirmDialog, PromptDialog } from "./Dialogs";
import FilesTab from "./FilesTab";
import HistoryTab from "./HistoryTab";
import WebhooksTab from "./WebhooksTab";
import { AheadBehind } from "./RepoList";
import type { RepoCtx, RepoTab } from "./ctx";
import type { Branches, MergeResult, Repo, Status } from "./types";
import { ErrorBox, GIT_WRITE_REASON, PaneSkeleton, get, send, useCanChangeGit, useLoad } from "./ui";

type Busy = "fetch" | "pull" | "push" | "checkout" | "refresh" | null;

const TABS: { value: RepoTab; label: string }[] = [
  { value: "changes", label: "Changes" },
  { value: "history", label: "History" },
  { value: "files", label: "Files" },
  { value: "webhooks", label: "Webhooks" },
];

function NewBranchDialog({ id, branches, current, onClose, onCreated }: { id: string; branches: Branches | null; current: string | null; onClose: () => void; onCreated: (s: Status, name: string) => void }) {
  const [name, setName] = useState("");
  const [start, setStart] = useState(current ?? "");
  const [busy, setBusy] = useState(false);
  const options = [...(branches?.local.map((b) => b.name) ?? []), ...(branches?.remote ?? [])];
  const submit = async () => {
    if (!name.trim() || busy) return;
    setBusy(true);
    try { onCreated(await send<Status>("POST", `/repos/${id}/branches`, { name: name.trim(), start: start || undefined }), name.trim()); onClose(); }
    catch (e) { toast.error(e); setBusy(false); }
  };
  return (
    <Dialog title="New branch" onClose={onClose} width={480} footer={<>
      <Button onClick={onClose} disabled={busy}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!name.trim()} onClick={submit}>Create and switch</Button>
    </>}>
      <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <Field label="Branch name" required><Input value={name} onChange={(e) => setName(e.target.value)} placeholder="feature/my-change" wrapperClassName="w-full" /></Field>
        <Field label="Create from"><Select value={start} onChange={setStart} className="w-full" options={options.map((b) => ({ value: b, label: b }))} /></Field>
      </form>
    </Dialog>
  );
}

function BranchPickDialog({ title, action, description, danger, force, options, onClose, onSubmit }:
  { title: string; action: string; description: string; danger?: boolean; force?: string; options: string[]; onClose: () => void; onSubmit: (branch: string, force: boolean) => Promise<void> }) {
  const [branch, setBranch] = useState(options[0] ?? "");
  const [forced, setForced] = useState(false);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    try { await onSubmit(branch, forced); onClose(); } catch (e) { toast.error(e); setBusy(false); }
  };
  return (
    <Dialog title={title} onClose={onClose} width={480} description={description} footer={<>
      <Button onClick={onClose} disabled={busy}>Cancel</Button>
      <Button variant={danger ? "danger" : "primary"} loading={busy} disabled={!branch} onClick={submit}>{action}</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <Select value={branch} onChange={setBranch} className="w-full" aria-label="Branch" placeholder="No other branches" options={options.map((b) => ({ value: b, label: b }))} />
        {force && <label className="flex cursor-pointer items-center gap-2"><input type="checkbox" checked={forced} onChange={(e) => setForced(e.target.checked)} className="size-4 accent-[var(--accent)]" />{force}</label>}
      </div>
    </Dialog>
  );
}

function CredentialDialog({ repo, onClose, onSaved }: { repo: Repo; onClose: () => void; onSaved: () => void }) {
  const creds = useCredentials();
  const [value, setValue] = useState(repo.credential_id ?? "");
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    try { await send("PATCH", `/repos/${repo.id}`, { credential_id: value || null }); onSaved(); onClose(); } catch (e) { toast.error(e); setBusy(false); }
  };
  return (
    <Dialog title="Change credential" onClose={onClose} width={480} description="The credential is used for fetch, pull and push." footer={<>
      <Button onClick={onClose} disabled={busy}>Cancel</Button>
      <Button variant="primary" loading={busy} onClick={submit}>Save</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <Select value={value} onChange={setValue} className="w-full" aria-label="Credential"
          options={[{ value: "", label: "None (public repository)" }, ...(creds.data ?? []).map((c) => ({ value: c.id, label: c.name }))]} />
        {creds.error && <ErrorBox onRetry={creds.reload}>{creds.error}</ErrorBox>}
      </div>
    </Dialog>
  );
}

type Dlg = "branch" | "rename" | "credential" | "merge" | "delete-branch" | "delete-repo" | null;

export default function RepoView({ id, tab }: { id: string; tab: RepoTab }) {
  const router = useRouter();
  const repoQ = useLoad(`repo:${id}`, () => get<Repo>(`/repos/${id}`));
  const statusQ = useLoad(`status:${id}`, () => get<Status>(`/repos/${id}/status`), { focus: true });
  const branchesQ = useLoad(`branches:${id}`, () => get<Branches>(`/repos/${id}/branches`), { focus: true });
  const [busy, setBusy] = useState<Busy>(null);
  const [dlg, setDlg] = useState<Dlg>(null);
  const canChange = useCanChangeGit();

  const repo = repoQ.data;
  const status = statusQ.data;
  const goTab = (t: RepoTab) => router.replace(`/workspace/repos?repo=${id}&tab=${t}`);
  const reloadRepoState = () => { repoQ.reload(); statusQ.reload(); branchesQ.reload(); };
  const applyStatus = (s: Status) => { statusQ.set(s); branchesQ.reload(); repoQ.reload(); };

  if (repoQ.error && !repo) {
    return (
      <Page><EmptyState title="This Git folder could not be opened" description={repoQ.error}
        action={<div className="flex gap-2"><Button variant="primary" onClick={repoQ.reload}>Retry</Button><Button href="/workspace/repos">Back to Git folders</Button></div>} /></Page>
    );
  }
  if (!repo) {
    return (
      <div role="status" aria-label="Loading Git folder" className="flex h-full min-h-[640px] flex-col p-4">
        <div className="mb-4 flex items-start gap-3">
          <Skeleton className="size-10 shrink-0 rounded-[10px]" />
          <div className="flex flex-1 flex-col gap-2 pt-1"><Skeleton className="h-5 w-56" /><Skeleton className="h-3 w-96 max-w-full" /></div>
        </div>
        <div className="mb-4 flex gap-5 border-b border-[var(--divider)] pb-3">{[64, 56, 40, 76].map((w, i) => <Skeleton key={i} className="h-3.5" style={{ width: w }} />)}</div>
        <div className="min-h-0 flex-1 rounded-lg border border-[var(--line)] bg-[var(--surface-1)]"><PaneSkeleton label="Loading" lines={7} /></div>
      </div>
    );
  }

  const ctx: RepoCtx = { id, repo, status, setStatus: applyStatus, refresh: reloadRepoState, canChange, goTab };
  const behind = status?.behind ?? repo.behind;
  const ahead = status?.ahead ?? repo.ahead;
  const current = status?.branch ?? branchesQ.data?.current ?? repo.branch;

  const run = async (kind: Exclude<Busy, null>, fn: () => Promise<void>) => {
    setBusy(kind);
    try { await fn(); } catch (e) { toast.error(e); reloadRepoState(); } finally { setBusy(null); }
  };

  const fetchRemote = () => run("fetch", async () => {
    const s = await send<Status>("POST", `/repos/${id}/fetch`);
    applyStatus(s);
    toast.success(s.behind > 0 ? `Fetched. ${s.behind} new commit${s.behind === 1 ? "" : "s"} on ${s.upstream ?? "the remote"}.` : "Fetched. Already up to date with the remote.");
  });

  const afterMerge = (r: MergeResult, verb: string) => {
    applyStatus(r.status);
    if (r.conflicts.length > 0) {
      toast.warning(`${verb} stopped with ${r.conflicts.length} conflict${r.conflicts.length === 1 ? "" : "s"}. Resolve them in Changes.`);
      goTab("changes");
    } else toast.success(r.message || `${verb} complete`);
  };

  const pull = () => run("pull", async () => afterMerge(await send<MergeResult>("POST", `/repos/${id}/pull`), "Pull"));
  const push = () => run("push", async () => {
    const r = await send<{ message: string; status: Status }>("POST", `/repos/${id}/push`);
    applyStatus(r.status);
    toast.success(r.message || "Pushed to the remote");
  });
  const checkout = (branch: string) => run("checkout", async () => {
    const s = await send<Status>("POST", `/repos/${id}/checkout`, { branch: branch.replace(/^origin\//, "") });
    applyStatus(s);
    toast.success(`Switched to ${s.branch ?? branch}`);
  });

  const local = branchesQ.data?.local.map((b) => b.name) ?? [];
  const remoteOnly = (branchesQ.data?.remote ?? []).filter((r) => !local.includes(r.replace(/^origin\//, "")) && !r.endsWith("/HEAD"));
  const branchOptions = [...local.map((b) => ({ value: b, label: b })), ...remoteOnly.map((b) => ({ value: b, label: b, description: "Remote branch" }))];
  const others = local.filter((b) => b !== current);

  const needs = canChange ? undefined : "Needs the catalog.write permission";
  const menu: MenuEntry[] = [
    { label: "Open workspace folder", icon: <FolderOpen />, href: `/workspace?f=${repo.folder_id}` },
    { label: "Rename", icon: <Pencil />, disabled: !canChange, description: needs, onSelect: () => setDlg("rename") },
    { label: "Change credential", icon: <KeyRound />, disabled: !canChange, description: needs, onSelect: () => setDlg("credential") },
    { type: "separator" },
    { label: "Merge branch into current", icon: <GitMerge />, disabled: !canChange || others.length === 0, description: needs, onSelect: () => setDlg("merge") },
    { label: "Delete branch", icon: <Trash2 />, disabled: !canChange || others.length === 0, description: needs, onSelect: () => setDlg("delete-branch") },
    { type: "separator" },
    { label: "Delete Git folder", icon: <Trash2 />, danger: true, disabled: !canChange, description: needs, onSelect: () => setDlg("delete-repo") },
  ];

  const disabled = busy !== null;
  const locked = disabled || !canChange;
  const why = canChange ? undefined : GIT_WRITE_REASON;

  return (
    <div className="flex h-full min-h-[640px] flex-col p-4">
      <PageHeader className="mb-3 shrink-0" icon={<GitBranch />} iconHue="amber"
        breadcrumb={[{ label: "Git folders", href: "/workspace/repos" }, { label: repo.name }]}
        title={repo.name}
        description={<span className="flex flex-wrap items-center gap-x-3 gap-y-1"><span className="truncate" title={repo.url}>{repo.url}</span><AheadBehind ahead={ahead} behind={behind} />{repo.credential_name && <span>Credential: {repo.credential_name}</span>}</span>}
        actions={<>
          <span title={why} className="inline-flex"><Select value={current ?? ""} onChange={checkout} disabled={locked} aria-label="Branch" placeholder={repo.detached ? "Detached HEAD" : "No branch"} className="w-[200px]"
            prefix={<GitBranch size={14} className="text-[var(--muted)]" />} options={branchOptions} /></span>
          <IconButton label="New branch" icon={<GitBranchPlus />} disabled={locked} title={why} onClick={() => setDlg("branch")} />
          <Button icon={<CloudDownload />} loading={busy === "fetch"} disabled={locked} title={why} onClick={fetchRemote}>Fetch</Button>
          <Button icon={<ArrowDown />} loading={busy === "pull"} disabled={locked} title={why} onClick={pull}>Pull{behind > 0 ? ` (${behind})` : ""}</Button>
          <Button icon={<ArrowUp />} loading={busy === "push"} disabled={locked} title={why} onClick={push}>Push{ahead > 0 ? ` (${ahead})` : ""}</Button>
          <IconButton label="Refresh status" icon={<RefreshCw />} disabled={disabled} onClick={reloadRepoState} />
          <Menu align="end" items={menu} trigger={<IconButton label="More actions" icon={<EllipsisVertical />} />} />
        </>}
        tabs={<Tabs value={tab} tabs={TABS.map((t) => ({ ...t, href: `/workspace/repos?repo=${id}&tab=${t.value}`,
          count: t.value === "changes" && status && status.files.length > 0 ? status.files.length : undefined }))} />} />
      {repo.missing && <div className="mb-3 shrink-0"><ErrorBox>The files of this Git folder are missing on the server. Delete the Git folder and add it again.</ErrorBox></div>}
      {(statusQ.error || branchesQ.error) && <div className="mb-3 shrink-0"><ErrorBox onRetry={reloadRepoState}>{statusQ.error ?? branchesQ.error}</ErrorBox></div>}
      <div className="min-h-0 flex-1">
        {tab === "changes" && <ChangesTab ctx={ctx} />}
        {tab === "history" && <HistoryTab ctx={ctx} />}
        {tab === "files" && <FilesTab ctx={ctx} />}
        {tab === "webhooks" && <WebhooksTab ctx={ctx} />}
      </div>
      {dlg === "branch" && <NewBranchDialog id={id} branches={branchesQ.data} current={current} onClose={() => setDlg(null)} onCreated={(s, name) => { applyStatus(s); toast.success(`Created and switched to ${name}`); }} />}
      {dlg === "rename" && (
        <PromptDialog title="Rename Git folder" label="Name" initial={repo.name} action="Rename" onClose={() => setDlg(null)}
          onSubmit={async (name) => { await send("PATCH", `/repos/${id}`, { name }); repoQ.reload(); toast.success(`Renamed to ${name}`); }} />
      )}
      {dlg === "credential" && <CredentialDialog repo={repo} onClose={() => setDlg(null)} onSaved={() => { repoQ.reload(); toast.success("Credential updated"); }} />}
      {dlg === "merge" && (
        <BranchPickDialog title="Merge branch" action="Merge" description={`Merge another branch into ${current ?? "the current branch"}.`} options={others} onClose={() => setDlg(null)}
          onSubmit={async (branch) => afterMerge(await send<MergeResult>("POST", `/repos/${id}/merge`, { branch }), `Merge of ${branch}`)} />
      )}
      {dlg === "delete-branch" && (
        <BranchPickDialog title="Delete branch" action="Delete" danger description="Deletes the local branch. The remote branch is not touched." force="Delete even if it has commits that are not merged" options={others} onClose={() => setDlg(null)}
          onSubmit={async (branch, force) => { await send("DELETE", `/repos/${id}/branches/${encodeURIComponent(branch)}${force ? "?force=true" : ""}`); branchesQ.reload(); toast.success(`Deleted branch ${branch}`); }} />
      )}
      {dlg === "delete-repo" && (
        <ConfirmDialog title="Delete Git folder" action="Delete" danger onClose={() => setDlg(null)}
          onConfirm={async () => { await send("DELETE", `/repos/${id}`); toast.success(`Deleted ${repo.name}`); router.push("/workspace/repos"); }}>
          Delete {repo.name}? The local clone, its workspace folder and the notebooks opened from it are removed from the server. The remote repository is not touched.
        </ConfirmDialog>
      )}
    </div>
  );
}
