// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Send } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { SettingRow } from "@/components/admin/SettingsShell";
import { ConfirmDialog, ErrorBanner, useFetch } from "@/components/admin/ui";
import { Badge, Button, Input, Skeleton, toast } from "@/components/shell";
import { useAuth } from "@/components/auth/session";
import type { MailServer } from "./SettingsTypes";

/** The account mail server used for invitations, password reset links and sign-in notices. */
export function MailServerCard() {
  const mail = useFetch<MailServer>("/api/account/mail-server");
  const { status } = useAuth();
  const [url, setUrl] = useState("");
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [to, setTo] = useState(status.user?.username.includes("@") ? status.user.username : "");
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; error: string | null } | null>(null);
  const [removing, setRemoving] = useState(false);
  const m = mail.data;

  async function saveUrl() {
    setBusy(true);
    setError(null);
    try {
      await api("/api/account/mail-server", { method: "PUT", quiet: true, body: JSON.stringify({ url: url.trim() }) });
      toast.success("Mail server saved");
      setUrl(""); setEditing(false); setTestResult(null);
      mail.reload();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }

  async function sendTest() {
    setTesting(true);
    setTestResult(null);
    try {
      const r = await api<{ ok: boolean; error: string | null }>("/api/account/mail-server/test", { method: "POST", quiet: true, body: JSON.stringify({ to: to.trim() }) });
      setTestResult(r);
      if (r.ok) toast.success(`Test email sent to ${to.trim()}`);
    } catch (e) { setTestResult({ ok: false, error: e instanceof Error ? e.message : String(e) }); } finally { setTesting(false); }
  }

  if (!m) return mail.error ? <div className="pt-4"><ErrorBanner onRetry={mail.reload}>{mail.error}</ErrorBanner></div> : <div role="status" aria-label="Loading" className="flex flex-col gap-3 py-4"><Skeleton className="h-4 w-48" /><Skeleton className="h-8 w-80" /></div>;
  return (
    <>
      <SettingRow title="Status" description={m.configured ? <>Sending through <span className="mono">{m.masked ?? "a configured server"}</span>.</> : "No mail server is set up. Invitations and reset links cannot be emailed, so you share the link yourself."}>
        <Badge tone={m.configured ? "ok" : "neutral"} dot>{m.configured ? "Configured" : "Not set up"}</Badge>
        {!editing && <Button onClick={() => setEditing(true)}>{m.configured ? "Replace" : "Set up"}</Button>}
        {m.configured && !editing && <Button variant="danger" onClick={() => setRemoving(true)}>Remove</Button>}
      </SettingRow>
      {editing && (
        <form className="border-b border-[var(--divider)] py-4" onSubmit={(e) => { e.preventDefault(); if (url.trim() && !busy) void saveUrl(); }}>
          <label htmlFor="mail-url" className="mb-1 block text-[13px] font-medium">Mail server URL</label>
          <Input id="mail-url" name="mail-url" type="password" autoComplete="off" autoFocus value={url} onChange={(e) => setUrl(e.target.value)} placeholder="mailtos://user:app-password@smtp.example.com?from=studio@example.com" wrapperClassName="w-full" className="mono" invalid={!!error} />
          <div className="mt-1 text-[12px] text-[var(--muted)]">An Apprise mailto:// or mailtos:// address, the same format as the notification settings. It contains a password, so it is only ever shown masked.</div>
          {error && <div role="alert" className="mt-2 text-[13px] text-[var(--err)]">{error}</div>}
          <div className="mt-3 flex gap-2">
            <Button type="submit" variant="primary" loading={busy} disabled={!url.trim()}>Save mail server</Button>
            <Button disabled={busy} onClick={() => { setEditing(false); setUrl(""); setError(null); }}>Cancel</Button>
          </div>
        </form>
      )}
      {m.configured && (
        <div className="py-4">
          <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); if (to.trim() && !testing) void sendTest(); }}>
            <div className="flex flex-col gap-1">
              <label htmlFor="mail-to" className="text-[13px] font-medium">Send a test email to</label>
              <Input id="mail-to" name="email" type="email" autoComplete="email" value={to} onChange={(e) => setTo(e.target.value)} wrapperClassName="w-[300px] max-w-full" />
            </div>
            <Button type="submit" icon={<Send />} loading={testing} disabled={!to.trim()}>Send test</Button>
          </form>
          <div aria-live="polite" className="mt-2 text-[13px]">
            {testResult && (testResult.ok ? <span className="text-[var(--ok)]">The server accepted the test email. Check the inbox.</span> : <span role="alert" className="text-[var(--err)]">The test failed: {testResult.error ?? "the server gave no reason"}</span>)}
          </div>
        </div>
      )}
      {removing && (
        <ConfirmDialog title="Remove mail server" confirmLabel="Remove" danger onClose={() => setRemoving(false)}
          body={<>Remove the mail server? Invitations, password reset links and sign-in notices are no longer emailed. You will share links yourself.</>}
          onConfirm={async () => { await api("/api/account/mail-server", { method: "DELETE" }); toast.success("Mail server removed"); setTestResult(null); mail.reload(); }} />
      )}
    </>
  );
}
