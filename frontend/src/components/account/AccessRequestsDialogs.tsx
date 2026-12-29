// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CheckCircle2, Copy, TriangleAlert } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { ErrorBanner } from "@/components/admin/ui";
import { Badge, Button, Dialog, Field, Skeleton, TextArea, copyText, toast } from "@/components/shell";
import CopyLink from "./CopyLink";
import { MESSAGE_MAX, STATUS, accessRequestsApi, fmtWhen, type AccessRequest, type ApproveResponse, type BulkAction, type BulkItem } from "./AccessRequestsApi";

const HISTORY_LABEL: Record<string, string> = {
  created: "Request received", approved: "Approved", invited: "Invitation created", declined: "Declined",
  email_sent: "Email sent", email_failed: "Email could not be sent", expired: "Expired",
};

function MessageField({ action, value, onChange, disabled }: { action: BulkAction; value: string; onChange: (v: string) => void; disabled: boolean }) {
  return (
    <Field label="Message (optional)" hint={action === "approve"
      ? `Added to the invitation email. ${value.length} of ${MESSAGE_MAX} characters.`
      : `Emailed to the person when a mail server is set up. Leave it empty to decline without an email. ${value.length} of ${MESSAGE_MAX} characters.`}>
      <TextArea value={value} maxLength={MESSAGE_MAX} rows={3} disabled={disabled} onChange={(e) => onChange(e.target.value)} />
    </Field>
  );
}

/** Approve or decline one request, with an optional message. The buttons stay disabled while the call runs, so a double click sends one request. */
export function DecisionDialog({ action, request, onClose, onApproved, onDeclined }:
  { action: BulkAction; request: AccessRequest; onClose: () => void; onApproved: (r: ApproveResponse) => void; onDeclined: () => void }) {
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const approve = action === "approve";

  async function submit() {
    if (busy) return;
    setBusy(true);
    try {
      if (approve) onApproved(await accessRequestsApi.approve(request.id, message.trim()));
      else {
        const r = await accessRequestsApi.decline(request.id, message.trim());
        toast.success(r.emailed ? `Declined ${request.email}. They were emailed your message.` : `Declined ${request.email}`);
        onDeclined();
      }
      onClose();
    } catch { setBusy(false); /* api() already showed the failure */ }
  }

  return (
    <Dialog title={approve ? "Approve request" : "Decline request"} width={520} dismissOnBackdrop={!busy} onClose={onClose}
      description={<>{request.name}, {request.email}{request.company ? `, ${request.company}` : ""}</>}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant={approve ? "primary" : "danger"} loading={busy} onClick={() => void submit()}>{approve ? "Approve and invite" : "Decline"}</Button></>}>
      <form className="flex flex-col gap-3 text-[13px]" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        <p className="text-[var(--muted)]">{approve
          ? "This creates an invitation with the default role from Settings and emails it. If no email can be sent, you get a link to share yourself."
          : "The person is not told unless you add a message. Declined requests can be deleted later."}</p>
        <MessageField action={action} value={message} onChange={setMessage} disabled={busy} />
        <button type="submit" hidden />
      </form>
    </Dialog>
  );
}

/** Shown when approving could not send the email: the one-time link and why. */
export function ApproveLinkDialog({ result, onClose }: { result: ApproveResponse; onClose: () => void }) {
  const { request, link } = result;
  return (
    <Dialog title="Share the invitation link" width={560} onClose={onClose} footer={<Button variant="primary" onClick={onClose}>Done</Button>}>
      <div className="flex flex-col gap-3 text-[13px]">
        <p className="text-[var(--muted)]">{request.email} is approved, but the invitation email was not sent. Share this link yourself. It is shown once and is not stored.</p>
        {result.email_error && <p role="status" className="text-[12px] text-[var(--muted)]">Email problem: {result.email_error}</p>}
        {link && <CopyLink link={link} label="Invite link" name={request.email} />}
      </div>
    </Dialog>
  );
}

/** Approve or decline many requests at once, then list the result of each one. */
export function BulkDialog({ action, ids, labels, onClose, onDone }:
  { action: BulkAction; ids: string[]; labels: Record<string, string>; onClose: () => void; onDone: () => void }) {
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [results, setResults] = useState<BulkItem[] | null>(null);
  const approve = action === "approve";
  const label = (id: string) => labels[id] ?? id;

  async function submit() {
    if (busy || results) return;
    setBusy(true);
    try {
      const r = await accessRequestsApi.bulk(action, ids, message.trim());
      setResults(r.results);
      onDone();
    } catch { /* api() already showed the failure */ } finally { setBusy(false); }
  }

  const manual = (results ?? []).filter((r) => r.ok && r.link);
  const okCount = (results ?? []).filter((r) => r.ok).length;
  const failed = (results ?? []).length - okCount;
  const noun = ids.length === 1 ? "request" : "requests";

  return (
    <Dialog title={results ? `${approve ? "Approval" : "Decline"} results` : `${approve ? "Approve" : "Decline"} ${ids.length} ${noun}`} width={560} dismissOnBackdrop={!busy} onClose={onClose}
      footer={results ? <Button variant="primary" onClick={onClose}>Done</Button>
        : <><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant={approve ? "primary" : "danger"} loading={busy} onClick={() => void submit()}>{approve ? `Approve ${ids.length}` : `Decline ${ids.length}`}</Button></>}>
      {!results ? (
        <form className="flex flex-col gap-3 text-[13px]" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
          <p className="text-[var(--muted)]">{approve ? "Each person gets an invitation with the default role from Settings. One failure does not stop the others." : "One failure does not stop the others. People are only emailed when you add a message."}</p>
          <MessageField action={action} value={message} onChange={setMessage} disabled={busy} />
          <button type="submit" hidden />
        </form>
      ) : (
        <div className="flex flex-col gap-3 text-[13px]">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone="ok" dot>{okCount} done</Badge>
            {failed > 0 && <Badge tone="err" dot>{failed} failed</Badge>}
            {manual.length > 1 && <Button size="sm" className="ml-auto" icon={<Copy />} onClick={() => void copyText(manual.map((r) => `${label(r.id)}\t${r.link}`).join("\n"), "Links")}>Copy all links</Button>}
          </div>
          {manual.length > 0 && <p className="text-[var(--muted)]">Some emails could not be sent. Share these links yourself. They are shown once and are not stored.</p>}
          <ul className="flex flex-col gap-2" aria-label="Results">
            {results.map((r) => (
              <li key={r.id} className="rounded-lg border border-[var(--line)] p-2.5">
                <div className="flex items-center gap-2">
                  {r.ok ? <CheckCircle2 size={16} className="shrink-0 text-[var(--ok)]" aria-hidden /> : <TriangleAlert size={16} className="shrink-0 text-[var(--err)]" aria-hidden />}
                  <span className="min-w-0 flex-1 truncate font-medium" title={label(r.id)}>{label(r.id)}</span>
                  <span className={r.ok ? "text-[var(--ok)]" : "text-[var(--err)]"}>{r.ok ? (r.link ? "Link ready" : approve ? (r.emailed ? "Invited, email sent" : "Invited") : r.emailed ? "Declined, emailed" : "Declined") : "Not done"}</span>
                </div>
                {!r.ok && r.error && <div role="alert" className="mt-1 pl-6 text-[var(--err)]">{r.error}</div>}
                {r.ok && r.link && <div className="mt-2"><CopyLink link={r.link} label="Invite link" name={label(r.id)} /></div>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </Dialog>
  );
}

function Detail({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[110px_minmax(0,1fr)] gap-3 py-1.5">
      <dt className="text-[var(--muted)]">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  );
}

/** One request in full: what the person wrote, who decided, and the status history. Approve and decline stay available while it is pending. */
export function DetailDialog({ id, onClose, onApprove, onDecline }: { id: string; onClose: () => void; onApprove: (r: AccessRequest) => void; onDecline: (r: AccessRequest) => void }) {
  const [state, setState] = useState<{ id: string; req?: AccessRequest; error?: string }>({ id });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let alive = true;
    accessRequestsApi.get(id).then((req) => { if (alive) setState({ id, req }); }, (e: unknown) => { if (alive) setState({ id, error: e instanceof Error ? e.message : String(e) }); });
    return () => { alive = false; };
  }, [id, attempt]);
  const r = state.id === id ? state.req : undefined;
  const error = state.id === id ? state.error : undefined;

  return (
    <Dialog title={r ? r.name : "Request details"} width={600} onClose={onClose}
      footer={<>
        {r?.status === "pending" && <><Button variant="danger" onClick={() => onDecline(r)}>Decline</Button><Button variant="primary" onClick={() => onApprove(r)}>Approve</Button></>}
        <Button onClick={onClose}>Close</Button>
      </>}>
      {error && <><ErrorBanner>{error}</ErrorBanner><Button onClick={() => { setState({ id }); setAttempt((n) => n + 1); }}>Retry</Button></>}
      {!r && !error && <div role="status" aria-label="Loading" className="flex flex-col gap-3"><Skeleton className="h-4 w-48" /><Skeleton className="h-4 w-64" /><Skeleton className="h-16 w-full" /></div>}
      {r && (
        <div className="flex flex-col gap-4 text-[13px]">
          <dl className="divide-y divide-[var(--divider)]">
            <Detail label="Status"><Badge tone={STATUS[r.status].tone} dot>{STATUS[r.status].label}</Badge>{r.invite_status && <span className="ml-2 text-[var(--muted)]">Invitation {r.invite_status}</span>}</Detail>
            <Detail label="Email"><a className="text-[var(--link)] hover:underline" href={`mailto:${r.email}`}>{r.email}</a></Detail>
            <Detail label="Company">{r.company || "-"}</Detail>
            <Detail label="Role">{r.role || "-"}</Detail>
            <Detail label="Team size">{r.team_size || "-"}</Detail>
            <Detail label="Requested">{fmtWhen(r.created_at)}</Detail>
            {r.decided_at ? <Detail label="Decided">{fmtWhen(r.decided_at)}{r.decided_by ? ` by ${r.decided_by.name}` : ""}</Detail> : null}
            {r.decision_message && <Detail label="Your message">{r.decision_message}</Detail>}
          </dl>
          <div>
            <h3 className="mb-1 font-semibold">What they want to do</h3>
            {r.intent ? <p className="whitespace-pre-wrap break-words rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3">{r.intent}</p> : <p className="text-[var(--muted)]">They did not say.</p>}
          </div>
          <div>
            <h3 className="mb-2 font-semibold">History</h3>
            {(r.history ?? []).length === 0 ? <p className="text-[var(--muted)]">No history yet.</p> : (
              <ol className="flex flex-col gap-2.5 border-l border-[var(--line)] pl-4" aria-label="Status history">
                {(r.history ?? []).map((h, i) => (
                  <li key={`${h.at}-${i}`} className="relative">
                    <span aria-hidden className="absolute -left-[21px] top-1.5 size-2 rounded-full bg-[var(--accent)]" />
                    <div className="flex flex-wrap items-baseline gap-x-2">
                      <span className="font-medium">{HISTORY_LABEL[h.action] ?? h.action}</span>
                      <span className="text-[12px] text-[var(--muted)]">{fmtWhen(h.at)}, {h.actor}</span>
                    </div>
                    {h.note && <div className="break-words text-[var(--muted)]">{h.note}</div>}
                  </li>
                ))}
              </ol>
            )}
          </div>
        </div>
      )}
    </Dialog>
  );
}
