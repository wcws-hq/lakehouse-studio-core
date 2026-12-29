// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CheckCircle2, Copy, FileUp, TriangleAlert } from "lucide-react";
import { useRef, useState } from "react";
import { api } from "@/app/lib";
import type { Group } from "@/components/admin/types";
import { DialogError, PickList, useFetch } from "@/components/admin/ui";
import { Badge, Button, Dialog, Field, Select, Skeleton, Tabs, TextArea, copyText, toast } from "@/components/shell";
import { RolePicker } from "@/components/rbac/RolePicker";
import CopyLink from "./CopyLink";
import { EXPIRY_DAYS, MAX_CSV_BYTES, MAX_CSV_ROWS, MAX_EMAILS, fmtDay, parseEmails, previewCsv, type InviteResponse, type InviteResult } from "./InviteTypes";
import type { Workspace } from "./WorkspaceApi";

type Mode = "emails" | "csv";

export const NO_MAIL_COPY = (date: string) => `No email server is set up, or sending failed. Share this link yourself. It works once and expires on ${date}.`;

function Results({ results, expires }: { results: InviteResult[]; expires: string }) {
  const manual = results.filter((r) => r.ok && !r.email_sent && r.link);
  return (
    <div className="flex flex-col gap-3 text-[13px]">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone="ok" dot>{results.filter((r) => r.ok).length} created</Badge>
        {results.some((r) => !r.ok) && <Badge tone="err" dot>{results.filter((r) => !r.ok).length} failed</Badge>}
        {manual.length > 1 && (
          <Button size="sm" className="ml-auto" icon={<Copy />} onClick={() => void copyText(manual.map((r) => `${r.email}\t${r.link}`).join("\n"), "Links")}>Copy all links</Button>
        )}
      </div>
      {manual.length > 0 && <p className="text-[var(--muted)]">{NO_MAIL_COPY(expires)}</p>}
      <ul className="flex flex-col gap-2" aria-label="Invitation results">
        {results.map((r, i) => (
          <li key={`${r.email}-${i}`} className="rounded-lg border border-[var(--line)] p-2.5">
            <div className="flex items-center gap-2">
              {r.ok ? <CheckCircle2 size={16} className="shrink-0 text-[var(--ok)]" aria-hidden /> : <TriangleAlert size={16} className="shrink-0 text-[var(--err)]" aria-hidden />}
              <span className="min-w-0 flex-1 truncate font-medium">{r.email}</span>
              <span className={r.ok ? "text-[var(--ok)]" : "text-[var(--err)]"}>{r.ok ? (r.email_sent ? "Email sent" : "Link ready") : "Not invited"}</span>
            </div>
            {!r.ok && r.error && <div role="alert" className="mt-1 pl-6 text-[var(--err)]">{r.error}</div>}
            {r.ok && !r.email_sent && r.email_error && <div className="mt-1 pl-6 text-[12px] text-[var(--muted)]">Email problem: {r.email_error}</div>}
            {r.ok && !r.email_sent && r.link && <div className="mt-2"><CopyLink link={r.link} label="Invite link" name={r.email} /></div>}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Invite people by email address, one batch or a CSV file. Shows one result row per address afterwards. */
export default function InviteDialog({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [mode, setMode] = useState<Mode>("emails");
  const [emails, setEmails] = useState("");
  const [csv, setCsv] = useState("");
  const [fileName, setFileName] = useState("");
  const [roleIds, setRoleIds] = useState<string[]>([]);
  const [groupIds, setGroupIds] = useState<string[]>([]);
  const [workspaces, setWorkspaces] = useState<string[]>([]);
  const [days, setDays] = useState("7");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [response, setResponse] = useState<InviteResponse | null>(null);
  const [expires, setExpires] = useState("");
  const file = useRef<HTMLInputElement>(null);
  const groups = useFetch<Group[]>("/api/account/groups");
  const spaces = useFetch<{ items: Workspace[] }>("/api/account/workspaces");

  const parsed = parseEmails(emails);
  const preview = previewCsv(csv);
  const overLimit = preview.count > MAX_CSV_ROWS;
  const tooManyEmails = parsed.valid.length > MAX_EMAILS;
  const ready = mode === "emails" ? parsed.valid.length > 0 && parsed.invalid.length === 0 && !tooManyEmails : preview.count > 0 && !overLimit;

  const count = mode === "emails" ? parsed.valid.length : preview.count;
  const sendLabel = count > 0 ? `Send ${count} ${count === 1 ? "invitation" : "invitations"}` : "Send invitations";

  async function send() {
    if (!ready || busy) return;
    setBusy(true);
    setError(null);
    const common = { role_ids: roleIds, group_ids: groupIds, workspaces, expires_days: Number(days) };
    try {
      const res = mode === "emails"
        ? await api<InviteResponse>("/api/auth/invites", { method: "POST", quiet: true, body: JSON.stringify({ emails: parsed.valid, ...common, ...(note.trim() ? { note: note.trim() } : {}) }) })
        : await api<InviteResponse>("/api/auth/invites/bulk", { method: "POST", quiet: true, body: JSON.stringify({ csv, ...common }) });
      setExpires(fmtDay(Date.now() + Number(days) * 86_400_000));
      setResponse(res);
      const ok = res.items.filter((r) => r.ok).length;
      if (ok > 0) toast.success(`${ok} ${ok === 1 ? "invitation" : "invitations"} created`);
      onDone();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function readFile(f: File | undefined) {
    if (!f) return;
    if (f.size > MAX_CSV_BYTES) {
      setError(`${f.name} is ${Math.ceil(f.size / 1024)} KB. A CSV file can be at most ${Math.floor(MAX_CSV_BYTES / 1000)} KB.`);
      return;
    }
    setError(null);
    setFileName(f.name);
    void f.text().then(setCsv, () => setError("That file could not be read."));
  }

  if (response) {
    return (
      <Dialog title="Invitations" width={620} onClose={onClose} footer={<Button variant="primary" onClick={onClose}>Done</Button>}>
        <Results results={response.items} expires={expires} />
      </Dialog>
    );
  }

  return (
    <Dialog title="Invite users" width={620} onClose={onClose} dismissOnBackdrop={!busy}
      description="Each person gets a one-time link to choose a password or sign in with single sign-on."
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!ready} onClick={() => void send()}>
          {sendLabel}
        </Button></>}>
      <div className="flex flex-col gap-4 text-[13px]">
        <Tabs<Mode> value={mode} onChange={setMode} tabs={[{ value: "emails", label: "Email addresses" }, { value: "csv", label: "Bulk CSV" }]} />
        {mode === "emails" ? (
          <Field label="Email addresses" required
            error={parsed.invalid.length > 0 ? `Not an email address: ${parsed.invalid.slice(0, 3).join(", ")}${parsed.invalid.length > 3 ? ` and ${parsed.invalid.length - 3} more` : ""}` : tooManyEmails ? `Too many addresses: ${parsed.valid.length}. Send at most ${MAX_EMAILS} at a time, or use the Bulk CSV tab for up to ${MAX_CSV_ROWS}.` : undefined}
            hint="Separate several with commas, spaces or new lines.">
            <TextArea value={emails} onChange={(e) => setEmails(e.target.value)} rows={3} placeholder="ana@example.com, ben@example.com" disabled={busy} invalid={parsed.invalid.length > 0 || tooManyEmails} name="emails" autoComplete="off" />
          </Field>
        ) : (
          <div className="flex flex-col gap-2">
            <Field label="CSV" required hint={<>Columns: <span className="mono">email[,role][,group][,workspace]</span>. Header row optional. Use ; to give several values in one cell. Up to {MAX_CSV_ROWS} rows. Roles, groups and workspaces below apply to every row.</>}
              error={overLimit ? `Too many rows: ${preview.count}. The limit is ${MAX_CSV_ROWS}.` : undefined}>
              <TextArea value={csv} onChange={(e) => { setCsv(e.target.value); setFileName(""); }} rows={5} className="mono text-[12px]" placeholder={"email,role,group\nana@example.com,Analyst,Data team"} disabled={busy} invalid={overLimit} name="csv" autoComplete="off" />
            </Field>
            <div className="flex flex-wrap items-center gap-2">
              <input ref={file} type="file" accept=".csv,text/csv,text/plain" className="sr-only" tabIndex={-1} aria-label="Upload a CSV file" onChange={(e) => { readFile(e.target.files?.[0]); e.target.value = ""; }} />
              <Button size="sm" icon={<FileUp />} onClick={() => file.current?.click()} disabled={busy}>Upload .csv file</Button>
              {fileName && <span className="text-[var(--muted)]">{fileName}</span>}
              <span className="ml-auto" aria-live="polite">{preview.count > 0 && <Badge tone={overLimit ? "err" : "info"}>{preview.count} {preview.count === 1 ? "row" : "rows"}{preview.header ? " plus header" : ""}</Badge>}</span>
            </div>
            {preview.rows.length > 0 && (
              <div className="overflow-auto rounded-lg border border-[var(--line)]">
                <table className="w-full text-[12px]"><tbody>
                  {preview.rows.map((r, i) => <tr key={i} className="border-b border-[var(--divider)] last:border-b-0">{r.map((c, j) => <td key={j} className="max-w-[200px] truncate px-2 py-1">{c}</td>)}</tr>)}
                </tbody></table>
                {preview.count > preview.rows.length && <div className="px-2 py-1 text-[12px] text-[var(--muted)]">and {preview.count - preview.rows.length} more</div>}
              </div>
            )}
          </div>
        )}

        <div className="flex flex-col gap-1">
          <span className="font-medium">Roles</span>
          <RolePicker multiple scope="account" value={roleIds} onChange={setRoleIds} disabled={busy} />
          <span className="text-[12px] text-[var(--muted)]">Default roles for the new account. People without a role can sign in but see nothing until one is assigned.</span>
        </div>
        <div className="flex flex-col gap-1">
          <span className="font-medium">Groups</span>
          {groups.data ? <PickList placeholder="Filter groups" items={groups.data.map((g) => ({ id: g.id, label: g.name }))} selected={groupIds} onChange={setGroupIds} /> : <Skeleton className="h-[96px] w-full rounded-lg" />}
        </div>
        <div className="flex flex-col gap-1">
          <span className="font-medium">Workspaces</span>
          {spaces.data ? <PickList placeholder="Filter workspaces" items={spaces.data.items.map((w) => ({ id: w.slug, label: w.name, sub: w.slug }))} selected={workspaces} onChange={setWorkspaces} /> : <Skeleton className="h-[96px] w-full rounded-lg" />}
          <span className="text-[12px] text-[var(--muted)]">Workspace access starts as soon as the invitation is accepted, with the roles chosen above.</span>
        </div>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-[180px_1fr]">
          <div className="flex flex-col gap-1">
            <span className="font-medium" id="invite-expiry-label">Link expires after</span>
            <Select aria-label="Link expires after" value={days} onChange={setDays} options={EXPIRY_DAYS.map((d) => ({ value: String(d), label: `${d} ${d === 1 ? "day" : "days"}` }))} />
          </div>
          {mode === "emails" && (
            <Field label="Note" hint="Optional. Shown in the email.">
              <TextArea value={note} onChange={(e) => setNote(e.target.value)} rows={2} maxLength={500} disabled={busy} name="note" autoComplete="off" className="min-h-[32px]" />
            </Field>
          )}
        </div>
        {error && <DialogError>{error}</DialogError>}
      </div>
    </Dialog>
  );
}
