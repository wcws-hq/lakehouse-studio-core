// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Eye, EyeOff, Mail, Send, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { ConfirmDialog } from "@/components/admin/ui";
import { AuthAlert } from "@/components/auth/AuthAlert";
import { useAuth } from "@/components/auth/session";
import { Badge, Button, Field, Input, Skeleton, toast } from "@/components/shell";
import type { MailServer, StepCtx } from "./types";
import { BUTTON, CONTROL, Panel, StepFooter } from "./ui";

type TestResult = { ok: boolean; error: string | null };

/** Step 6: the mail server behind invitations, reset links and sign-in notices, with a test send. */
export default function EmailStep({ mail, error, reload, ctx }: { mail: MailServer | null; error: string | null; reload: () => void; ctx: StepCtx }) {
  const { status } = useAuth();
  const own = status.user?.username ?? "";
  const [url, setUrl] = useState("");
  const [reveal, setReveal] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [removing, setRemoving] = useState(false);
  const [to, setTo] = useState(own.includes("@") ? own : "");
  const [testing, setTesting] = useState(false);
  const [result, setResult] = useState<TestResult | null>(null);

  async function save() {
    if (saving || !url.trim()) return;
    setSaving(true);
    setSaveError(null);
    setResult(null);
    try {
      await api("/api/account/mail-server", { method: "PUT", quiet: true, body: JSON.stringify({ url: url.trim() }) });
      toast.success("Mail server saved");
      setUrl("");
      reload();
    } catch (e) {
      setSaveError((e as Error).message);
    }
    setSaving(false);
  }

  async function sendTest() {
    if (testing || !to.trim()) return;
    setTesting(true);
    setResult(null);
    try {
      setResult(await api<TestResult>("/api/account/mail-server/test", { method: "POST", quiet: true, body: JSON.stringify({ to: to.trim() }) }));
    } catch (e) {
      setResult({ ok: false, error: (e as Error).message });
    }
    setTesting(false);
  }

  const configured = !!mail?.configured;
  return (
    <div className="flex flex-col gap-5">
      <Panel className="py-3">
        <p className="text-[var(--muted)]">Without a mail server, invitations show a link you copy and send yourself, and the Forgot password page cannot send reset emails. With one, both work by email, and people get notices about new sign-ins.</p>
      </Panel>

      {error && <AuthAlert>{error}</AuthAlert>}

      <div aria-live="polite" className="flex min-h-9 items-center gap-3">
        {!mail && !error ? <Skeleton className="h-5 w-48 rounded" /> : mail && (
          <>
            <Badge tone={configured ? "ok" : "neutral"} dot>{configured ? "Configured" : "Not configured"}</Badge>
            {configured && <code className="mono min-w-0 truncate text-[12px] text-[var(--muted)]">{mail.masked}</code>}
            {configured && <Button variant="ghost" size="sm" className="ml-auto" icon={<Trash2 />} onClick={() => setRemoving(true)}>Remove</Button>}
          </>
        )}
      </div>

      <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); void save(); }}>
        {saveError && <AuthAlert>{saveError}</AuthAlert>}
        <Field label={configured ? "Replace the mail server" : "Mail server URL"}
          hint={<>An Apprise email address, for example <span className="mono">mailtos://user:app-password@smtp.example.com:587</span>. It holds a password, so it is stored on the server and never shown again.</>}>
          <Input name="mail-server-url" type={reveal ? "text" : "password"} autoComplete="off" spellCheck={false} placeholder="mailtos://user:app-password@smtp.example.com:587"
            value={url} onChange={(e) => setUrl(e.target.value)} wrapperClassName={CONTROL}
            trailing={
              <button type="button" aria-label={reveal ? "Hide mail server URL" : "Show mail server URL"} onClick={() => setReveal(!reveal)}
                className="-mr-1.5 flex size-7 cursor-pointer items-center justify-center rounded text-[var(--muted)] hover:text-[var(--text)]">
                {reveal ? <EyeOff size={15} /> : <Eye size={15} />}
              </button>
            } />
        </Field>
        <div><Button type="submit" variant={configured ? "default" : "primary"} className={BUTTON} loading={saving} disabled={!url.trim()}>{configured ? "Replace" : "Save mail server"}</Button></div>
      </form>

      <form className="flex flex-col gap-3 border-t border-[var(--divider)] pt-4" onSubmit={(e) => { e.preventDefault(); void sendTest(); }}>
        <Field label="Send a test email to" hint={configured ? "Check the inbox and the spam folder." : "Save a mail server first."}>
          <Input type="email" name="test-email" autoComplete="email" leading={<Mail />} placeholder="you@example.com" value={to}
            onChange={(e) => setTo(e.target.value)} wrapperClassName={CONTROL} />
        </Field>
        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" icon={<Send />} className={BUTTON} loading={testing} disabled={!configured || !to.trim()}>Send test email</Button>
          <div aria-live="polite" className="min-w-0 flex-1">
            {result && (result.ok
              ? <AuthAlert tone="success">Test email sent to {to.trim()}.</AuthAlert>
              : <AuthAlert>{result.error ?? "The test email could not be sent."}</AuthAlert>)}
          </div>
        </div>
      </form>

      <StepFooter onBack={ctx.back} onSkip={configured ? undefined : () => ctx.complete("skipped")} onNext={configured ? () => ctx.complete("done") : undefined} />

      {removing && (
        <ConfirmDialog title="Remove the mail server" confirmLabel="Remove" danger
          body="Invitations will show links to copy again, and password reset by email stops working until you add a mail server."
          onClose={() => setRemoving(false)}
          onConfirm={async () => { await api("/api/account/mail-server", { method: "DELETE" }); toast.success("Mail server removed"); setResult(null); reload(); }} />
      )}
    </div>
  );
}
