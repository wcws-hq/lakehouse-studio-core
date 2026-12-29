// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { Check, Pencil } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, IconButton, SearchInput, cx, toast } from "@/components/shell";
import { ErrorBox } from "./extra";
import type { IdentityKind, Job, Run, RunAsOption } from "./types";

/** An identity's name, with a small badge when it is a service principal. */
export function Identity({ name, kind }: { name: string; kind: IdentityKind | null }) {
  return (
    <span className="inline-flex min-w-0 max-w-full items-center gap-1.5">
      <span className="truncate" title={name}>{name}</span>
      {kind === "service_principal" && <Badge tone="violet" className="shrink-0">Service principal</Badge>}
    </span>
  );
}

/** Who a run executed as; who started it too when that is someone else (a schedule or trigger has no starter). */
export function RunAsCell({ run }: { run: Pick<Run, "run_as" | "run_as_kind" | "started_by"> }) {
  const starter = run.started_by && run.started_by !== run.run_as ? run.started_by : null;
  return (
    <span className="inline-flex min-w-0 max-w-full items-center gap-1.5">
      <Identity name={run.run_as} kind={run.run_as_kind} />
      {starter && <span className="truncate text-[12px] text-[var(--muted)]" title={`Started by ${starter}`}>started by {starter}</span>}
    </span>
  );
}

/** The identity a job runs as; `Whoever starts the run` when none is set. */
export function JobRunAs({ job }: { job: Pick<Job, "run_as" | "run_as_kind" | "run_as_display"> }) {
  return job.run_as ? <Identity name={job.run_as_display ?? job.run_as} kind={job.run_as_kind} /> : <span className="text-[var(--muted)]">Whoever starts the run</span>;
}

function Choice({ selected, title, detail, badge, onClick }: { selected: boolean; title: string; detail: string; badge?: { text: string; tone: "violet" | "neutral" }; onClick: () => void }) {
  return (
    <button type="button" role="radio" aria-checked={selected} onClick={onClick}
      className={cx("flex min-h-10 w-full cursor-pointer items-center gap-2 rounded-md px-2.5 py-1.5 text-left hover:bg-[var(--hover)] focus-visible:bg-[var(--hover)] focus-visible:outline-none", selected && "text-[var(--accent-text)]")}>
      <span className="min-w-0 flex-1">
        <span className="flex items-center gap-1.5"><span className="truncate font-medium">{title}</span>{badge && <Badge tone={badge.tone} className="shrink-0">{badge.text}</Badge>}</span>
        <span className="block truncate text-[12px] font-normal text-[var(--muted)]">{detail}</span>
      </span>
      {selected && <Check size={14} className="shrink-0" />}
    </button>
  );
}

/** Pick the identity a job runs as, or clear it. The server decides whether the person may use the identity and answers with its reason in plain words. */
function RunAsDialog({ job, options, onSaved, onClose }: { job: Job; options: RunAsOption[]; onSaved: (job: Job) => void; onClose: () => void }) {
  const [choice, setChoice] = useState<string | null>(job.run_as);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const lock = useRef(false);

  // The current identity stays pickable when the person may no longer choose it for others.
  const all: RunAsOption[] = job.run_as && !options.some((o) => o.username === job.run_as)
    ? [{ username: job.run_as, display_name: job.run_as_display ?? job.run_as, kind: job.run_as_kind ?? "user", self: false }, ...options]
    : options;
  const q = query.trim().toLowerCase();
  const shown = all.filter((o) => !q || o.display_name.toLowerCase().includes(q) || o.username.toLowerCase().includes(q));

  async function save() {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError(null);
    try {
      const saved = await api<Job>(`/api/jobs/${job.id}/run-as`, { method: "POST", quiet: true, body: JSON.stringify({ username: choice }) });
      onSaved(saved);
      toast.success(choice ? "Run as changed" : "Run as reset to the default");
      onClose();
    } catch (e) {
      setError((e as Error).message);
      lock.current = false;
      setBusy(false);
    }
  }

  return (
    <Dialog title="Run as" width={520} onClose={onClose} dismissOnBackdrop={!busy}
      description="Choose the identity this job's runs execute as. By default a run uses whoever started it, and scheduled or triggered runs use the owner."
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" onClick={save} loading={busy} disabled={choice === job.run_as}>Save</Button></>}>
      {all.length > 6 && <SearchInput autoFocus aria-label="Search identities" placeholder="Search people and service principals" value={query} onValueChange={setQuery} wrapperClassName="mb-2 w-full" />}
      <div role="radiogroup" aria-label="Run as" className="max-h-[300px] overflow-auto rounded-lg border border-[var(--line)] p-1">
        <Choice selected={choice === null} title="Default (whoever starts the run)" detail={`Scheduled and triggered runs use the owner, ${job.owner}`} onClick={() => setChoice(null)} />
        {shown.map((o) => (
          <Choice key={o.username} selected={choice === o.username} title={o.display_name} detail={o.username}
            badge={o.kind === "service_principal" ? { text: "Service principal", tone: "violet" } : o.self ? { text: "You", tone: "neutral" } : undefined} onClick={() => setChoice(o.username)} />
        ))}
        {shown.length === 0 && q !== "" && <div className="px-3 py-2 text-[var(--muted)]">No one matches &quot;{query.trim()}&quot;.</div>}
      </div>
      {error && (
        <div className="mt-3 flex flex-wrap items-start gap-2">
          <div className="min-w-0 flex-1"><ErrorBox>{error}</ErrorBox></div>
          <Button size="sm" onClick={save} disabled={busy}>Retry</Button>
        </div>
      )}
    </Dialog>
  );
}

/** What a job runs as, with a pencil that opens the picker for people who can manage the job. */
export function RunAsControl({ job, options, onChange }: { job: Job; options: RunAsOption[]; onChange: (job: Job) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <span className="inline-flex min-w-0 max-w-full items-center gap-1">
        <JobRunAs job={job} />
        {job.can_manage && <IconButton label="Change run as" size="sm" icon={<Pencil />} onClick={() => setOpen(true)} />}
      </span>
      {open && <RunAsDialog job={job} options={options} onSaved={onChange} onClose={() => setOpen(false)} />}
    </>
  );
}
