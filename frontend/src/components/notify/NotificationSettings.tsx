// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Bell, History, Info, Mail, RefreshCw, Send } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Page, Section, SettingRow } from "@/components/admin/SettingsShell";
import { Check, ConfirmDialog, ErrorBanner, useFetch } from "@/components/admin/ui";
import { Badge, Button, EmptyState, Input, Table, Tooltip, toast, type Column } from "@/components/shell";
import DestinationsSection from "./DestinationsSection";
import PushSection from "./PushSection";
import { BrowserSection, ToastSection } from "./ToastSettings";
import { CHANNEL_SHORT, announceNotificationChange, fullTime } from "./format";
import type { AppriseDestination, DeliveryRow, NotifyEvent, NotifySettings, Prefs, PushSubscriptionRow, TestResult } from "./types";

interface Draft { email: string; prefs: Prefs }
interface MailServer { configured: boolean; masked: string | null }

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

const canonical = (d: Draft, s: NotifySettings): string => JSON.stringify({
  email: d.email.trim(),
  prefs: s.events.map((e) => [e.id, s.channels.filter((c) => (d.prefs[e.id] ?? []).includes(c.id)).map((c) => c.id)]),
});

const TEST_COLUMNS: Column<TestResult>[] = [
  { key: "channel", header: "Channel", width: "20%", cell: (r) => CHANNEL_SHORT[r.channel] ?? r.channel },
  { key: "target", header: "Target", width: "40%", cell: (r) => <span className="mono text-[12px]">{r.target || "-"}</span> },
  { key: "result", header: "Result", className: "whitespace-normal!", cell: (r) => (r.ok ? <Badge tone="ok" dot>Delivered</Badge> : <span className="text-[var(--err)]">{r.error || "Delivery failed"}</span>) },
];

function TestResults({ results }: { results: TestResult[] }) {
  return <Table className="mt-3" columns={TEST_COLUMNS} rows={results} rowKey={(r, i) => `${r.channel}-${r.target}-${i}`} />;
}

function MailServerRow({ mail, isAdmin, reload, savedEmail, emailDirty }: { mail: MailServer | null; isAdmin: boolean; reload: () => void; savedEmail: string; emailDirty: boolean }) {
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [results, setResults] = useState<TestResult[] | null>(null);
  const [testing, setTesting] = useState(false);

  async function save() {
    setBusy(true);
    try {
      await api("/api/notifications/mail-server", { method: "PUT", body: JSON.stringify({ url: url.trim() }) });
      toast.success("Mail server saved");
      setUrl("");
      reload();
    } catch {
      // the failure is already on screen as a toast
    }
    setBusy(false);
  }

  async function test() {
    setTesting(true);
    try {
      const r = await api<{ results: TestResult[] }>("/api/notifications/test", { method: "POST", body: JSON.stringify({ channels: ["email"] }) });
      setResults(r.results);
    } catch {
      // the failure is already on screen as a toast
    }
    setTesting(false);
  }

  const testBlocked = !mail?.configured ? "Set the mail server first" : !savedEmail ? "Save your email address first" : emailDirty ? "Save your email change first" : null;

  return (
    <div className="border-b border-[var(--divider)] py-4 last:border-b-0">
      <div className="text-[13px] font-medium leading-5">Workspace mail server</div>
      <div className="text-[13px] leading-5 text-[var(--muted)]">
        {mail === null ? "Loading..." : mail.configured ? <>Email is sent through <span className="mono">{mail.masked}</span>.</> : "Not configured. Email notifications cannot be sent until an admin sets one."}
      </div>
      {isAdmin ? (
        <div className="mt-3">
          <div className="flex gap-2">
            <Input wrapperClassName="min-w-0 flex-1" value={url} onChange={(e) => setUrl(e.target.value)} aria-label="Mail server URL" placeholder="mailtos://user:app-password@smtp.example.com:587" spellCheck={false} autoComplete="off" />
            <Button variant="primary" loading={busy} disabled={!url.trim()} onClick={save}>{mail?.configured ? "Replace" : "Set"}</Button>
            {mail?.configured && <Button variant="danger" onClick={() => setRemoving(true)}>Remove</Button>}
          </div>
          <div className="mt-1 text-[12px] text-[var(--muted)]">Any Apprise email URL, for example <span className="mono">mailtos://user:app-password@smtp.example.com:587</span>. The password is stored on the server and never shown again.</div>
        </div>
      ) : (
        mail !== null && !mail.configured && <div className="mt-1 text-[12px] text-[var(--muted)]">Ask a workspace admin to set one up.</div>
      )}
      <div className="mt-3 flex items-center gap-3">
        <Button icon={<Send />} loading={testing} disabled={testBlocked !== null} onClick={test} title={testBlocked ?? undefined}>Send test</Button>
        {testBlocked && <span className="text-[12px] text-[var(--muted)]">{testBlocked}.</span>}
      </div>
      {results && <TestResults results={results} />}
      {removing && (
        <ConfirmDialog title="Remove mail server" confirmLabel="Remove" danger onClose={() => setRemoving(false)}
          body={<>Remove the workspace mail server? Nobody will receive email notifications until a new one is set.</>}
          onConfirm={async () => { await api("/api/notifications/mail-server", { method: "DELETE" }); toast.success("Mail server removed"); setResults(null); reload(); }} />
      )}
    </div>
  );
}

export default function NotificationSettings() {
  const settings = useFetch<NotifySettings>("/api/notifications/settings");
  const mail = useFetch<MailServer>("/api/notifications/mail-server");
  const dests = useFetch<{ items: AppriseDestination[] }>("/api/notifications/destinations");
  const subs = useFetch<{ items: PushSubscriptionRow[] }>("/api/notifications/push/subscriptions");
  const deliveries = useFetch<{ items: DeliveryRow[] }>("/api/notifications/deliveries?limit=30");
  const me = useFetch<{ permissions?: string[] }>("/api/settings/whoami");

  const [draft, setDraft] = useState<Draft | null>(null);
  const [saved, setSaved] = useState<NotifySettings | null>(null);
  const [saving, setSaving] = useState(false);
  const [testPick, setTestPick] = useState<string[] | null>(null);
  const [testing, setTesting] = useState(false);
  const [results, setResults] = useState<TestResult[] | null>(null);

  const base = saved ?? settings.data;
  const isAdmin = !!me.data?.permissions?.includes("admin.manage");
  const current: Draft | null = base ? (draft ?? { email: base.email, prefs: base.prefs }) : null;
  const dirty = !!base && !!current && !!draft && canonical(draft, base) !== canonical({ email: base.email, prefs: base.prefs }, base);
  const emailText = current?.email.trim() ?? "";
  const emailInvalid = emailText !== "" && !EMAIL.test(emailText);

  const mailConfigured = mail.data?.configured ?? false;
  const destCount = dests.data?.items.length ?? 0;
  const subCount = subs.data?.items.length ?? 0;
  const hints: Record<string, string | null> = {
    in_app: null,
    email: !emailText ? "Add your email address above to receive email." : !mailConfigured ? "The workspace mail server is not configured, so email cannot be sent yet." : null,
    webhook: destCount === 0 ? "You have no destinations yet. Add one below." : null,
    push: subCount === 0 ? "No browsers are subscribed. Enable browser notifications below." : null,
  };
  const usable = (id: string) => !hints[id];

  const edit = (next: Draft) => { if (current) setDraft(next); };
  const toggle = (event: string, channel: string, on: boolean) => {
    if (!current) return;
    const have = current.prefs[event] ?? [];
    edit({ ...current, prefs: { ...current.prefs, [event]: on ? [...have.filter((c) => c !== channel), channel] : have.filter((c) => c !== channel) } });
  };

  async function save() {
    if (!current) return;
    setSaving(true);
    try {
      const next = await api<NotifySettings>("/api/notifications/settings", { method: "PUT", body: JSON.stringify({ email: current.email.trim(), prefs: current.prefs }) });
      setSaved(next);
      setDraft(null);
      toast.success("Notification settings saved");
      mail.reload();
    } catch {
      // the failure is already on screen as a toast
    }
    setSaving(false);
  }

  const picked = testPick ?? (base?.channels.map((c) => c.id).filter(usable) ?? []);
  async function sendTest() {
    setTesting(true);
    try {
      const r = await api<{ results: TestResult[] }>("/api/notifications/test", { method: "POST", body: JSON.stringify({ channels: picked }) });
      setResults(r.results);
    } catch {
      // the failure is already on screen as a toast
    }
    setTesting(false);
    deliveries.reload();
    announceNotificationChange();
  }

  const refreshAll = deliveries.reload;
  const eventLabel = (id: string) => base?.events.find((e) => e.id === id)?.label ?? id;

  const eventColumns: Column<NotifyEvent>[] = [
    { key: "event", header: "Event", className: "whitespace-normal!", cell: (ev) => <><div className="font-medium">{ev.label}</div><div className="text-[12px] text-[var(--muted)]">{ev.description}</div></> },
    ...(base?.channels ?? []).map((c): Column<NotifyEvent> => ({
      key: c.id, align: "center", width: "112px",
      header: (
        <span className="inline-flex items-center justify-center gap-1">
          {CHANNEL_SHORT[c.id] ?? c.label}
          {hints[c.id] && (
            <Tooltip label={hints[c.id]} side="top">
              <span tabIndex={0} role="img" aria-label={hints[c.id] ?? undefined} className="inline-flex text-[var(--warn)]"><Info size={14} /></span>
            </Tooltip>
          )}
        </span>
      ),
      cell: (ev) => (
        <span className="inline-flex align-middle">
          <Check checked={(current?.prefs[ev.id] ?? []).includes(c.id)} onChange={(on) => toggle(ev.id, c.id, on)}><span className="sr-only">{`${ev.label} by ${CHANNEL_SHORT[c.id] ?? c.label}`}</span></Check>
        </span>
      ),
    })),
  ];
  const deliveryColumns: Column<DeliveryRow>[] = [
    { key: "time", header: "Time", width: "150px", cell: (d) => fullTime(d.ts) },
    { key: "event", header: "Event", width: "17%", cell: (d) => <span title={d.title}>{eventLabel(d.event)}</span> },
    { key: "channel", header: "Channel", width: "100px", cell: (d) => CHANNEL_SHORT[d.channel] ?? d.channel },
    { key: "target", header: "Target", width: "20%", cell: (d) => <span className="mono text-[12px]" title={d.target}>{d.target}</span> },
    { key: "status", header: "Status", width: "104px", cell: (d) => <Badge tone={d.ok ? "ok" : "err"} dot>{d.ok ? "Delivered" : "Failed"}</Badge> },
    { key: "error", header: "Error", className: "whitespace-normal! break-words text-[var(--err)]", cell: (d) => d.error },
  ];
  const saveBar = (
    <div className="flex items-center gap-3">
      {dirty && <span className="text-[var(--muted)]">Unsaved changes</span>}
      <Button disabled={!dirty || saving} onClick={() => setDraft(null)}>Discard</Button>
      <Button variant="primary" loading={saving} disabled={!dirty || emailInvalid} onClick={save}>Save changes</Button>
    </div>
  );

  return (
    <Page narrow title="Notifications" icon={<Bell />} iconHue="amber" description="Choose which events notify you and where they are delivered. These settings only apply to you.">
      {(settings.error || me.error) && <ErrorBanner>{settings.error ?? me.error}</ErrorBanner>}

      <Section title="Channels" icon={<Send />} hue="blue">
        <SettingRow title="In-app" icon={<Bell />} hue="blue" description="Notifications appear in the bell in the top bar. This channel is always on." >
          <Badge tone="ok" dot>Always on</Badge>
        </SettingRow>
        <SettingRow title="Email" icon={<Mail />} hue="violet" description="The address that receives your email notifications. Saved together with the event choices below."
          hint={emailInvalid ? <div role="alert" className="mt-1 text-[var(--err)]">Enter a valid email address.</div> : base && current && current.email.trim() !== base.email ? <div className="mt-1 text-[var(--muted)]">Not saved yet. Use Save changes in the Events section.</div> : undefined}>
          <Input wrapperClassName="w-[300px]" type="email" aria-label="Email address" placeholder="you@example.com" value={current?.email ?? ""} disabled={!current}
            invalid={emailInvalid} onChange={(e) => current && edit({ ...current, email: e.target.value })} />
        </SettingRow>
        <MailServerRow mail={mail.data} isAdmin={isAdmin} reload={mail.reload} savedEmail={base?.email ?? ""} emailDirty={!!current && !!base && current.email.trim() !== base.email} />
      </Section>

      <DestinationsSection items={dests.data?.items ?? null} error={dests.error} reload={dests.reload} onChanged={refreshAll} />
      <BrowserSection />
      <PushSection items={subs.data?.items ?? null} error={subs.error} reload={subs.reload} onChanged={refreshAll} />

      <Section title="Events" icon={<Bell />} hue="amber" bare
        actions={saveBar}
        description="Pick the channels that deliver each event. Channels marked with an info icon cannot deliver yet, but you can still choose them. In-app notifications also pop up as a toast the moment they arrive.">
        {!base && !settings.error && <Table columns={eventColumns} rows={[]} rowKey={() => ""} loading />}
        {base && current && <Table columns={eventColumns} rows={base.events} rowKey={(ev) => ev.id} />}
      </Section>

      <ToastSection events={base?.events ?? []} />

      <Section title="Send a test notification" icon={<Send />} hue="cyan">
        <SettingRow title="Test your channels" description="Sends a test message to yourself through the channels you tick.">
          <Button variant="primary" icon={<Send />} loading={testing} disabled={picked.length === 0} onClick={sendTest}>Send test notification</Button>
        </SettingRow>
        <div className="flex flex-wrap gap-x-5 gap-y-2 border-t border-[var(--divider)] py-4">
          {base?.channels.map((c) => (
            <Check key={c.id} checked={picked.includes(c.id)} onChange={(on) => setTestPick(on ? [...picked, c.id] : picked.filter((x) => x !== c.id))}>
              {CHANNEL_SHORT[c.id] ?? c.label}
              {hints[c.id] && <span className="ml-2 text-[12px] text-[var(--muted)]">(not ready)</span>}
            </Check>
          ))}
        </div>
        {results && (results.length === 0 ? <EmptyState compact art="list" title="Nothing was sent" description="Tick at least one channel." /> : <div className="pb-3"><TestResults results={results} /></div>)}
      </Section>

      <Section title="Recent deliveries" icon={<History />} hue="violet" bare
        actions={<Button icon={<RefreshCw />} onClick={deliveries.reload}>Refresh</Button>}
        description="The last 30 messages sent to you, newest first.">
        {deliveries.error && <ErrorBanner>{deliveries.error}</ErrorBanner>}
        <Table columns={deliveryColumns} rows={deliveries.data?.items ?? []} rowKey={(d) => String(d.id)} loading={!deliveries.data && !deliveries.error}
          empty={<EmptyState compact art="list" title="No deliveries yet" description="Messages sent to you show up here." />} />
      </Section>
    </Page>
  );
}
