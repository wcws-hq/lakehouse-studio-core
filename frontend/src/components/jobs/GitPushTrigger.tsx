// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, IconButton, Input, Select, toast } from "@/components/shell";
import { GIT_WRITE_REASON, useCanChangeGit } from "@/components/git/ui";
import { FormRow } from "./FormRow";

type Trigger = { id: number; repo_id: string; repo_name: string | null; job_id: number; branches: string[]; enabled: boolean };
type Repo = { id: string; name: string };

/** "Run on push": a push webhook for a Git folder starts this job. Changes apply immediately; they are not part of the job draft. */
export function GitPushTrigger({ jobId }: { jobId: number }) {
  const [items, setItems] = useState<Trigger[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<Trigger | "new" | null>(null);
  const canChange = useCanChangeGit();
  const why = canChange ? undefined : GIT_WRITE_REASON;

  const load = useCallback(() => api<{ items: Trigger[] }>(`/api/git/triggers?job_id=${jobId}`).then((r) => { setItems(r.items); setError(null); }).catch((e: Error) => setError(e.message)), [jobId]);
  useEffect(() => { void load(); }, [load]);

  async function remove(t: Trigger) {
    try { await api(`/api/git/repos/${t.repo_id}/triggers/${jobId}`, { method: "DELETE" }); toast.success("Push trigger removed"); await load(); } catch (e) { toast.error(e); }
  }
  async function toggle(t: Trigger) {
    try { await api(`/api/git/repos/${t.repo_id}/triggers/${jobId}`, { method: "PUT", body: JSON.stringify({ branches: t.branches, enabled: !t.enabled }) }); toast.success(t.enabled ? "Push trigger paused" : "Push trigger resumed"); await load(); } catch (e) { toast.error(e); }
  }

  return (
    <div className="space-y-2">
      {items === null && !error && <p className="text-[var(--muted)]">Loading</p>}
      {items?.length === 0 && <p className="text-[var(--muted)]">Not triggered by pushes. A Git folder webhook can start this job when someone pushes to a branch.</p>}
      {items?.map((t) => (
        <div key={t.id} className="space-y-1">
          <div className="flex items-center gap-2 font-semibold">
            <Link href={`/workspace/repos?repo=${t.repo_id}&tab=webhooks`} className="text-[var(--link)] hover:underline">{t.repo_name ?? t.repo_id}</Link>
            {t.enabled ? <Badge tone="ok">Active</Badge> : <Badge tone="warn">Paused</Badge>}
          </div>
          <div className="mono break-all text-[12px] text-[var(--muted)]">{t.branches.length ? t.branches.join(", ") : "all branches"}</div>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" disabled={!canChange} title={why} onClick={() => setDialog(t)}>Edit</Button>
            <Button size="sm" disabled={!canChange} title={why} onClick={() => toggle(t)}>{t.enabled ? "Pause" : "Resume"}</Button>
            <IconButton label="Remove push trigger" size="sm" icon={<Trash2 />} disabled={!canChange} title={why} onClick={() => remove(t)} />
          </div>
        </div>
      ))}
      {error && <div role="alert" className="text-[var(--err)]">{error}</div>}
      <Button icon={<Plus />} size="sm" disabled={!canChange} title={why} onClick={() => setDialog("new")}>Add push trigger</Button>
      {dialog && <TriggerDialog jobId={jobId} existing={dialog === "new" ? null : dialog} taken={(items ?? []).map((t) => t.repo_id)} onClose={() => setDialog(null)} onSaved={() => { setDialog(null); void load(); }} />}
    </div>
  );
}

function TriggerDialog({ jobId, existing, taken, onClose, onSaved }: { jobId: number; existing: Trigger | null; taken: string[]; onClose: () => void; onSaved: () => void }) {
  const [repos, setRepos] = useState<Repo[] | null>(null);
  const [repoId, setRepoId] = useState(existing?.repo_id ?? "");
  const [branches, setBranches] = useState(existing?.branches.join(", ") ?? "main");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => { api<{ items: Repo[] }>("/api/git/repos").then((r) => setRepos(r.items)).catch((e: Error) => setError(e.message)); }, []);

  async function save() {
    setBusy(true);
    try {
      await api(`/api/git/repos/${repoId}/triggers/${jobId}`, { method: "PUT", body: JSON.stringify({ branches: branches.split(",").map((b) => b.trim()).filter(Boolean), enabled: existing?.enabled ?? true }) });
      toast.success("Push trigger saved");
      onSaved();
    } catch (e) { toast.error(e); setBusy(false); }
  }

  const options = (repos ?? []).filter((r) => r.id === existing?.repo_id || !taken.includes(r.id)).map((r) => ({ value: r.id, label: r.name }));
  return (
    <Dialog title="Run on git push" width={560} onClose={onClose}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" onClick={save} loading={busy} disabled={!repoId}>Save</Button></>}>
      <div className="space-y-2">
        <FormRow label="Git folder" required hint="Set up the webhook URL and secret on the Git folder's Webhooks tab.">
          <Select<string> className="w-full" value={repoId || null} placeholder={repos === null ? "Loading" : "Select a Git folder"} disabled={!!existing} onChange={setRepoId} options={options} />
        </FormRow>
        <FormRow label="Branches" hint="Comma separated names or patterns such as main, release/*. Leave empty for every branch. A task on a pushed branch runs the pushed commit.">
          <Input className="mono" wrapperClassName="w-full" value={branches} onChange={(e) => setBranches(e.target.value)} />
        </FormRow>
        {error && <div role="alert" className="text-[var(--err)]">{error}</div>}
      </div>
    </Dialog>
  );
}
