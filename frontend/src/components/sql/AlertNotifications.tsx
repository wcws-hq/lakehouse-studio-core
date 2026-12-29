// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";
import { Link2, Send, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Field, Input, StatusDot, TextArea, toast } from "@/components/shell";
import { timeAgo } from "./format";

type Destination = {
  id: string; label: string; service: string; url_masked: string;
  last_status: "SENT" | "FAILED" | null; last_attempt_at: string | null; last_error: string | null;
};
export type PendingUrl = { url: string; label: string };
type Variables = { variables: Record<string, string>; default_subject: string; default_body: string };

const URL_EXAMPLES = "mailtos://user:app-password@gmail.com, slack://TokenA/TokenB/TokenC/#channel, discord://webhook_id/webhook_token, ntfy://topic, json://host:port/path";

/**
 * Destination URLs owned by one alert (any Apprise URL). URLs are write-only: the API returns masked forms.
 * Without `alertId` (a new alert) the URLs are collected in `pending` and sent after the alert is created.
 */
export function AlertDestinations({ alertId, pending, onPending }: { alertId?: string; pending: PendingUrl[]; onPending: (p: PendingUrl[]) => void }) {
  const [dests, setDests] = useState<Destination[]>([]);
  const [url, setUrl] = useState("");
  const [label, setLabel] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(() => {
    if (alertId) api<Destination[]>(`/api/alerts/${alertId}/destinations`).then((d) => { setDests(d); setError(null); }).catch((e: Error) => setError(e.message));
  }, [alertId]);
  useEffect(() => { load(); }, [load]);

  async function run(key: string, fn: () => Promise<void>) {
    setBusy(key);
    try { await fn(); } catch (e) { toast.error(e); }
    setBusy(null);
  }

  const add = () => run("add", async () => {
    if (alertId) {
      await api(`/api/alerts/${alertId}/destinations`, { method: "POST", body: JSON.stringify({ url, label: label || null }) });
      toast.success("Destination URL added");
      load();
    } else {
      onPending([...pending, { url: url.trim(), label: label.trim() }]);
    }
    setUrl("");
    setLabel("");
  });
  const remove = (d: Destination) => run(d.id, async () => { await api(`/api/alerts/${alertId}/destinations/${d.id}`, { method: "DELETE" }); toast.success("Destination URL removed"); load(); });
  const test = (d: Destination) => run(d.id, async () => {
    const r = await api<{ ok: boolean; error: string | null }>(`/api/alerts/${alertId}/destinations/${d.id}/test`, { method: "POST" });
    if (r.ok) toast.success("Test message delivered");
    else toast.error(`Test failed: ${r.error}`);
    load();
  });

  return (
    <div>
      {error && <div role="alert" className="mb-2 text-[var(--err)]">{error}</div>}
      {dests.map((d) => (
        <div key={d.id} className="mb-2 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3">
          <div className="flex items-center gap-2">
            <StatusDot tone={d.last_status === "SENT" ? "ok" : d.last_status === "FAILED" ? "err" : "neutral"} />
            <span className="min-w-0 flex-1 truncate font-medium" title={d.label}>{d.label}</span>
            <Badge tone="info">{d.service}</Badge>
          </div>
          <div className="mono mt-1 truncate text-[12px] text-[var(--muted)]" title="Secrets are hidden. Remove and add the destination to change the URL.">{d.url_masked}</div>
          <div className="mt-1 text-[12px] [overflow-wrap:anywhere]">
            {d.last_status === null && <span className="text-[var(--muted)]">Nothing sent yet</span>}
            {d.last_status === "SENT" && <span className="text-[var(--ok)]">Last message delivered {d.last_attempt_at ? timeAgo(d.last_attempt_at) : ""}</span>}
            {d.last_status === "FAILED" && <span className="text-[var(--err)]">Last attempt failed {d.last_attempt_at ? timeAgo(d.last_attempt_at) : ""}: {d.last_error}</span>}
          </div>
          <div className="mt-2 flex gap-2">
            <Button size="sm" icon={<Send />} disabled={busy !== null} loading={busy === d.id} onClick={() => test(d)}>Send test</Button>
            <Button size="sm" icon={<Trash2 />} disabled={busy !== null} onClick={() => remove(d)}>Remove</Button>
          </div>
        </div>
      ))}
      {pending.map((p, i) => (
        <div key={i} className="mb-2 flex items-center gap-2 rounded-lg border border-dashed border-[var(--control-border)] p-3">
          <Link2 size={16} className="shrink-0 text-[var(--muted)]" />
          <span className="min-w-0 flex-1 truncate">{p.label || "Destination URL"} <span className="text-[var(--muted)]">(added when you save)</span></span>
          <Button size="sm" onClick={() => onPending(pending.filter((_, j) => j !== i))}>Remove</Button>
        </div>
      ))}
      {dests.length === 0 && pending.length === 0 && <p className="mb-2 text-[var(--muted)]">No destination URLs on this alert.</p>}
      <Field label="Destination URL" hint={`Any Apprise URL works, for example ${URL_EXAMPLES}. The URL is stored on the server and never shown again.`}>
        <Input type="password" autoComplete="off" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="slack://TokenA/TokenB/TokenC/#channel" wrapperClassName="w-full" />
      </Field>
      <Field label="Label (optional)" className="mt-3"><Input value={label} onChange={(e) => setLabel(e.target.value)} maxLength={100} wrapperClassName="w-full" /></Field>
      <Button className="mt-3" disabled={!url.trim() || busy !== null} loading={busy === "add"} onClick={add}>Add destination URL</Button>
    </div>
  );
}

/** Subject and body templates for notification messages. Empty fields use the defaults. */
export function MessageTemplate({ subject, body, onSubject, onBody }: { subject: string; body: string; onSubject: (v: string) => void; onBody: (v: string) => void }) {
  const [vars, setVars] = useState<Variables | null>(null);
  useEffect(() => { api<Variables>("/api/alerts/notifications/variables").then(setVars).catch(() => setVars(null)); }, []);
  return (
    <div className="flex flex-col gap-3">
      <Field label="Message subject"><Input value={subject} onChange={(e) => onSubject(e.target.value)} placeholder={vars?.default_subject ?? ""} wrapperClassName="w-full" className="mono" maxLength={300} /></Field>
      <Field label="Message body"><TextArea value={body} onChange={(e) => onBody(e.target.value)} rows={6} placeholder={vars?.default_body ?? ""} className="mono" maxLength={4000} /></Field>
      {vars && (
        <p className="text-[12px] text-[var(--muted)]">
          Variables: {Object.keys(vars.variables).map((v) => <code key={v} title={vars.variables[v]} className="mono mr-2 rounded bg-[var(--tag-bg)] px-1 text-[var(--text)]">{`{{${v}}}`}</code>)}
          Leave a field empty to use the default.
        </p>
      )}
    </div>
  );
}
