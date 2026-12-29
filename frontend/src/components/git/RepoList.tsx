// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { ArrowDown, ArrowUp, GitBranch, Plus } from "lucide-react";
import { Badge, Button, Dialog, EmptyState, Field, IconTile, Input, Page, PageHeader, Select, Spinner, StatusDot, Table, Tabs, toast, type Column } from "@/components/shell";
import { CredentialForm, CredentialsPanel, useCredentials, useMeta } from "./Credentials";
import type { Credential, Meta, Repo } from "./types";
import { ErrorBox, GIT_WRITE_REASON, fullTime, get, relTime, send, useCanChangeGit, useLoad, type Loaded } from "./ui";

export function AheadBehind({ ahead, behind }: { ahead: number; behind: number }) {
  if (!ahead && !behind) return <span className="text-[var(--muted)]">In sync</span>;
  return (
    <span className="inline-flex items-center gap-2">
      {ahead > 0 && <span className="inline-flex items-center text-[var(--ok)]" title={`${ahead} commit${ahead === 1 ? "" : "s"} to push`}><ArrowUp size={13} />{ahead}</span>}
      {behind > 0 && <span className="inline-flex items-center text-[var(--warn)]" title={`${behind} commit${behind === 1 ? "" : "s"} to pull`}><ArrowDown size={13} />{behind}</span>}
    </span>
  );
}

function AddRepoDialog({ meta, creds, onClose, onCreated }: { meta: Meta | null; creds: Loaded<Credential[]>; onClose: () => void; onCreated: (r: Repo) => void }) {
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [branch, setBranch] = useState("");
  const [credential, setCredential] = useState("");
  const [newCred, setNewCred] = useState(false);
  const [busy, setBusy] = useState(false);

  const clone = async () => {
    if (!url.trim() || busy) return;
    setBusy(true);
    try {
      const repo = await send<Repo>("POST", "/repos", { url: url.trim(), name: name.trim() || undefined, branch: branch.trim() || undefined, credential_id: credential || undefined });
      onCreated(repo);
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  };

  if (newCred && meta) {
    return (
      <Dialog title="New credential" onClose={() => setNewCred(false)} width={560} dismissOnBackdrop={false}>
        <CredentialForm meta={meta} onCancel={() => setNewCred(false)} onSaved={(c) => { creds.reload(); setCredential(c.id); setNewCred(false); }} />
      </Dialog>
    );
  }

  return (
    <Dialog title="Add Git folder" onClose={() => { if (!busy) onClose(); }} width={560} dismissOnBackdrop={false}
      description="Clone a repository into the workspace. It is cloned on the server, so large repositories can take a while."
      footer={<>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!url.trim()} onClick={clone}>{busy ? "Cloning" : "Clone"}</Button>
      </>}>
      <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); clone(); }}>
        <Field label="Repository URL" required hint="https://, ssh:// or git@host:path. Hosts on a private network or on this machine need an administrator to allow them; file:// and server paths are for admins.">
          <Input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://github.com/org/repo.git" wrapperClassName="w-full" disabled={busy} />
        </Field>
        <div className="flex gap-3">
          <Field label="Name" hint="Optional. Defaults to the repository name." className="min-w-0 flex-1">
            <Input value={name} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" disabled={busy} />
          </Field>
          <Field label="Branch" hint="Optional. Defaults to the remote default." className="min-w-0 flex-1">
            <Input value={branch} onChange={(e) => setBranch(e.target.value)} placeholder="main" wrapperClassName="w-full" disabled={busy} />
          </Field>
        </div>
        <div className="flex flex-col gap-1">
          <span className="font-semibold">Credential</span>
          <div className="flex items-center gap-2">
            <Select value={credential} onChange={setCredential} disabled={busy} className="min-w-0 flex-1" aria-label="Credential"
              options={[{ value: "", label: "None (public repository)" }, ...(creds.data ?? []).map((c) => ({ value: c.id, label: c.name, description: `${c.provider}, ${c.auth_type === "ssh" ? "SSH key" : "token"}` }))]} />
            <Button icon={<Plus />} disabled={busy || !meta} onClick={() => setNewCred(true)}>New credential</Button>
          </div>
        </div>
        {busy && <div className="flex items-center gap-2 text-[var(--muted)]"><Spinner />Cloning the repository. Keep this window open.</div>}
        <button type="submit" hidden />
      </form>
    </Dialog>
  );
}

export default function RepoList({ section, openNew }: { section: "repos" | "credentials"; openNew: boolean }) {
  const router = useRouter();
  const canChange = useCanChangeGit();
  // The New menu opens this page with ?new=1. The dialog follows the URL (the page is kept alive between visits, so state set only at first render would never open it again).
  const [opened, setAdding] = useState(false);
  const adding = opened || openNew;
  const repos = useLoad("git-repos", () => get<{ items: Repo[] }>("/repos").then((r) => r.items), { focus: true });
  const meta = useMeta();
  const creds = useCredentials();

  const columns: Column<Repo>[] = [
    { key: "name", header: "Name", width: "20%", cell: (r) => <Link href={`/workspace/repos?repo=${r.id}`} className="inline-flex max-w-full items-center gap-2.5 font-semibold hover:text-[var(--accent-text)] hover:underline"><IconTile icon={<GitBranch />} hue="amber" size="sm" /><span className="truncate">{r.name}</span></Link> },
    { key: "url", header: "Remote", width: "26%", cell: (r) => <span title={r.url} className="font-mono text-[12px] text-[var(--muted)]">{r.url}</span> },
    { key: "branch", header: "Branch", width: "13%", cell: (r) => r.missing ? <Badge tone="err">Missing on disk</Badge> : r.detached ? <Badge tone="warn">Detached</Badge> : <Badge icon={<GitBranch />} className="max-w-full font-mono">{r.branch ?? "none"}</Badge> },
    {
      key: "changed", header: "Changes", width: "13%", cell: (r) => (
        <span className="inline-flex items-center gap-2">
          {r.changed > 0 ? <Badge tone="warn" dot>{r.changed} changed</Badge> : <span className="inline-flex items-center gap-1.5 text-[var(--muted)]"><StatusDot tone="ok" />Clean</span>}
          {r.conflicts > 0 && <Badge tone="err">{r.conflicts} conflict{r.conflicts === 1 ? "" : "s"}</Badge>}
        </span>
      ),
    },
    { key: "sync", header: "Ahead / behind", width: "14%", cell: (r) => <AheadBehind ahead={r.ahead} behind={r.behind} /> },
    { key: "fetch", header: "Last fetch", width: "15%", cell: (r) => <span title={fullTime(r.last_fetch_at)}>{relTime(r.last_fetch_at)}</span> },
  ];

  return (
    <Page>
      <PageHeader title="Git folders" icon={<GitBranch />} iconHue="amber" description="Repositories cloned into the workspace. Edit files, commit, push and open notebooks straight from Git."
        actions={<Button variant="primary" icon={<Plus />} disabled={!canChange} title={canChange ? undefined : GIT_WRITE_REASON} onClick={() => setAdding(true)}>Add Git folder</Button>}
        tabs={<Tabs value={section} tabs={[
          { value: "repos", label: "Repositories", count: repos.data?.length, href: "/workspace/repos" },
          { value: "credentials", label: "Credentials", count: creds.data?.length, href: "/workspace/repos?tab=credentials" },
        ]} />} />
      {section === "repos" ? (
        <div className="flex flex-col gap-3">
          <Table columns={columns} rows={repos.data ?? []} rowKey={(r) => r.id} loading={repos.loading} onRowClick={(r) => router.push(`/workspace/repos?repo=${r.id}`)}
            error={repos.error ? <ErrorBox onRetry={repos.reload}>{repos.error}</ErrorBox> : undefined}
            empty={<EmptyState art="folder" title="No Git folders yet" description="Add a repository to edit its files in the workspace and sync with the remote."
              action={<Button variant="primary" icon={<Plus />} disabled={!canChange} title={canChange ? undefined : GIT_WRITE_REASON} onClick={() => setAdding(true)}>Add Git folder</Button>} />} />
        </div>
      ) : (
        <CredentialsPanel creds={creds} meta={meta.data} />
      )}
      {section === "credentials" && meta.error && <ErrorBox onRetry={meta.reload}>{meta.error}</ErrorBox>}
      {adding && (
        <AddRepoDialog meta={meta.data} creds={creds} onClose={() => { setAdding(false); if (openNew) router.replace("/workspace/repos"); }}
          onCreated={(r) => { setAdding(false); toast.success(`Git folder ${r.name} added`); router.push(`/workspace/repos?repo=${r.id}`); }} />
      )}
    </Page>
  );
}
