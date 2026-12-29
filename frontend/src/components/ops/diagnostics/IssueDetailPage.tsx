// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Ban, Bug, CircleCheck, ClipboardCopy, MoreHorizontal, RotateCcw, Search, Trash2, UserMinus } from "lucide-react";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useState, type ReactNode } from "react";
import { ConfirmDialog } from "@/components/admin/ui";
import { Badge, Button, EmptyState, IconButton, Input, Menu, Page, PageHeader, Skeleton, SkeletonText, copyText, toast } from "@/components/shell";
import { DIAG_HREF, MANAGE_HINT, dx, issueHref, qs, traceHref, useBusy, useDx, type DiagAccess } from "./api";
import { DiagGate } from "./Gate";
import { AffectedUsers, Comments, History, OccurrenceList, RelatedAudit } from "./IssueSidePanels";
import { OccurrencePanel } from "./OccurrencePanel";
import type { IssueDetail, IssuePatch } from "./types";
import { GatedButton, LoadError, Section, Sparkline, StatusBadge, TypeBadge, When } from "./ui";
import { UserPicker } from "./UserPicker";

const FIX_REF_MAX = 500;

function Stat({ label, children }: { label: string; children: ReactNode }) {
  return <div className="min-w-0"><div className="text-[12px] text-[var(--muted)]">{label}</div><div className="mt-0.5 min-w-0 break-words text-[13px] font-medium">{children}</div></div>;
}

/** The fix reference is saved with the Save button or Enter, never on a stray blur. The parent remounts it with a new `key` when the saved value changes. */
function FixRef({ saved, disabled, busy, onSave }: { saved: string; disabled: boolean; busy: boolean; onSave: (v: string | null) => void }) {
  const [draft, setDraft] = useState(saved);
  const value = draft.trim();
  const dirty = value !== saved;
  return (
    <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); if (dirty) onSave(value === "" ? null : value); }}>
      <Input value={draft} onChange={(e) => setDraft(e.target.value)} maxLength={FIX_REF_MAX} disabled={disabled || busy} aria-label="Fix reference" placeholder="Pull request URL, commit or note" wrapperClassName="w-full sm:w-[320px]" />
      <GatedButton allowed={!disabled} hint={MANAGE_HINT}><Button type="submit" size="sm" loading={busy} disabled={disabled || !dirty}>Save</Button></GatedButton>
    </form>
  );
}

function Body({ id, access }: { id: number; access: DiagAccess }) {
  const router = useRouter();
  const params = useSearchParams();
  const detail = useDx<IssueDetail>(`/issues/${id}`);
  const { data: issue, error } = detail;
  const { busy, run } = useBusy();
  const [picked, setPicked] = useState<number | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const asked = Number(params.get("occurrence"));
  const selected = picked ?? (Number.isInteger(asked) && asked > 0 ? asked : null) ?? issue?.occurrences[0]?.id ?? null;
  const selectedRow = issue?.occurrences.find((o) => o.id === selected) ?? null;
  const back = `${DIAG_HREF}${qs({ tab: "issues" })}`;

  const crumbs = [{ label: "Operations", href: "/ops" }, { label: "Diagnostics", href: DIAG_HREF }, { label: "Issues", href: back }, { label: issue?.short_id ?? `Issue ${id}` }];
  if (error?.status === 404) {
    return (
      <Page>
        <PageHeader icon={<Bug />} iconHue="rose" title={`Issue ${id}`} breadcrumb={crumbs} />
        <EmptyState title="This issue no longer exists" description="It was deleted, or the link is wrong. Its occurrences went with it." action={<Button href={back}>Back to issues</Button>} />
      </Page>
    );
  }
  if (!issue) {
    return (
      <Page>
        <PageHeader icon={<Bug />} iconHue="rose" title={error ? `Issue ${id}` : <Skeleton className="h-6 w-64" />} breadcrumb={crumbs} />
        {error ? <LoadError error={error} onRetry={detail.refresh} what="this issue" /> : <SkeletonText lines={5} />}
      </Page>
    );
  }

  const patch = (body: IssuePatch, done: string) => run(async () => {
    await dx.patchIssue(issue.id, body);
    toast.success(done);
    detail.refresh();
  });
  const status = issue.status;
  const closed = status === "resolved" || status === "ignored";
  const copyForFixer = () => run(async () => {
    const r = await dx.fixer(issue.id, selected);
    await copyText(r.markdown, "Report for the fixer");
  });
  const view = selectedRow?.trace_id ?? null;

  return (
    <Page>
      <PageHeader icon={<Bug />} iconHue="rose" breadcrumb={crumbs} title={<span title={issue.title}>{issue.title}</span>}
        description={<span className="flex flex-wrap items-center gap-2"><span className="mono text-[12px]">{issue.short_id}</span><TypeBadge type={issue.type} /><Badge>{issue.source}</Badge><StatusBadge status={status} />{issue.level === "warning" && <Badge tone="warn">warning</Badge>}<span className="mono break-all text-[12px]">{issue.culprit}</span></span>}
        actions={(
          <>
            <GatedButton allowed={access.manage} hint={MANAGE_HINT}>
              <span className="flex flex-wrap gap-2">
                {!closed && <Button icon={<CircleCheck />} loading={busy} disabled={!access.manage} onClick={() => void patch({ status: "resolved" }, "Issue resolved")}>Resolve</Button>}
                {!closed && <Button icon={<Ban />} loading={busy} disabled={!access.manage} onClick={() => void patch({ status: "ignored" }, "Issue ignored")}>Ignore</Button>}
                {closed && <Button icon={<RotateCcw />} loading={busy} disabled={!access.manage} onClick={() => void patch({ status: "ongoing" }, "Issue reopened")}>Reopen</Button>}
              </span>
            </GatedButton>
            <Menu align="end" trigger={<IconButton label="More actions" icon={<MoreHorizontal />} />}
              items={[{ label: "Delete issue", icon: <Trash2 />, danger: true, disabled: !access.manage, description: access.manage ? undefined : MANAGE_HINT, onSelect: () => setConfirmDelete(true) }]} />
          </>
        )} />

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <Button icon={<ClipboardCopy />} loading={busy} onClick={() => void copyForFixer()}>Copy for the fixer</Button>
        {view ? <Button icon={<Search />} href={traceHref(view)}>Look up trace</Button> : <Button icon={<Search />} disabled>Look up trace</Button>}
        <span className="text-[12px] text-[var(--muted)]">{selected === null ? "The report uses the newest occurrence." : `Uses occurrence ${selected}.`}</span>
      </div>

      <Section title="Summary" className="mb-4">
        <div className="grid grid-cols-2 gap-x-6 gap-y-3 md:grid-cols-4 xl:grid-cols-6">
          <Stat label="First seen"><When iso={issue.first_seen} /></Stat>
          <Stat label="Last seen"><When iso={issue.last_seen} /></Stat>
          <Stat label="Events"><span className="tnum">{issue.count.toLocaleString()}</span></Stat>
          <Stat label="People affected"><span className="tnum">{issue.users.toLocaleString()}</span></Stat>
          <Stat label="Environments">{issue.environments.join(", ") || "none"}</Stat>
          <Stat label="Releases">{issue.releases.join(", ") || "none"}</Stat>
          <Stat label="Last 24 hours"><Sparkline values={issue.trend} /></Stat>
          <Stat label="Regressions"><span className="tnum">{issue.regressions}</span></Stat>
          {issue.resolved_at && <Stat label="Resolved">{<When iso={issue.resolved_at} />}{issue.resolved_release ? ` in ${issue.resolved_release}` : ""}</Stat>}
          <div className="col-span-2 min-w-0 md:col-span-2">
            <div className="mb-1 text-[12px] text-[var(--muted)]">Assignee</div>
            <div className="flex flex-wrap items-center gap-2 text-[13px]">
              {issue.assignee ? (
                <>
                  <span className="font-medium">{issue.assignee}</span>
                  <GatedButton allowed={access.manage} hint={MANAGE_HINT}>
                    <Button variant="ghost" size="sm" icon={<UserMinus />} loading={busy} disabled={!access.manage} onClick={() => void patch({ assignee: null }, "Assignee removed")}>Unassign</Button>
                  </GatedButton>
                </>
              ) : <span className="text-[var(--muted)]">Nobody</span>}
              <UserPicker label="Assign to" placeholder={issue.assignee ? "Reassign to" : "Assign to"} disabled={!access.manage || busy} className="w-full sm:w-[240px]" onPick={(u) => void patch({ assignee: u.username }, `Assigned to ${u.username}`)} />
            </div>
          </div>
          <div className="col-span-2 min-w-0 md:col-span-2">
            <div className="mb-1 text-[12px] text-[var(--muted)]">Fix reference</div>
            <FixRef key={issue.fix_ref ?? ""} saved={issue.fix_ref ?? ""} disabled={!access.manage} busy={busy} onSave={(v) => void patch({ fix_ref: v }, v === null ? "Fix reference cleared" : "Fix reference saved")} />
          </div>
        </div>
      </Section>

      <div className="grid gap-4 xl:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <div className="min-w-0">
          {selected !== null
            ? <OccurrencePanel key={selected} issueId={issue.id} occurrenceId={selected} />
            : <Section title="Occurrence"><p className="text-[var(--muted)]">No occurrence is retained for this issue, so there is no stack or context to show.</p></Section>}
        </div>
        <div className="min-w-0 space-y-4">
          <OccurrenceList items={issue.occurrences} selected={selected} onSelect={(oid) => { setPicked(oid); router.replace(issueHref(issue.id, oid), { scroll: false }); }} />
          <AffectedUsers items={issue.affected_users} canOpen={access.users} />
          <Comments issueId={issue.id} comments={issue.comments} access={access} onAdded={detail.refresh} />
          <History items={issue.history} />
        </div>
      </div>
      <div className="mt-4"><RelatedAudit items={issue.audit} /></div>

      {confirmDelete && (
        <ConfirmDialog title={`Delete ${issue.short_id}`} danger confirmLabel="Delete issue" onClose={() => setConfirmDelete(false)}
          body={<p>Delete this issue and all {issue.count.toLocaleString()} of its events? If the same error happens again it starts a new issue. This cannot be undone.</p>}
          onConfirm={async () => {
            await dx.deleteIssue(issue.id);
            toast.success("Issue deleted");
            router.replace(back);
          }} />
      )}
    </Page>
  );
}

export default function IssueDetailPage() {
  const { id } = useParams<{ id: string }>();
  const num = Number(id);
  return (
    <DiagGate need="read">
      {(access) => (Number.isInteger(num) && num > 0 ? <Body id={num} access={access} /> : (
        <Page><EmptyState title="That is not an issue number" description="Issue links look like /ops/diagnostics/issues/12." action={<Button href={DIAG_HREF}>Back to Diagnostics</Button>} /></Page>
      ))}
    </DiagGate>
  );
}
