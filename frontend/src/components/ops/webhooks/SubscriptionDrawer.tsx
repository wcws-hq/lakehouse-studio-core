// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { KeyRound, Pencil, Send, Trash2 } from "lucide-react";
import { useState, type ReactNode } from "react";
import { api } from "@/app/lib";
import { ConfirmDialog, CopyBlock, ErrorBanner, fmtTime, useFetch } from "@/components/admin/ui";
import { Badge, Button, Dialog, SkeletonText, toast } from "@/components/shell";
import DeliveriesTab from "./DeliveriesTab";
import SecretDialog from "./SecretDialog";
import SubscriptionDialog from "./SubscriptionDialog";
import { WEBHOOKS_API, VERIFY_SAMPLE, type Subscription } from "./types";

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[150px_1fr] gap-3 border-b border-[var(--divider)] py-2.5">
      <div className="text-[var(--muted)]">{label}</div>
      <div className="min-w-0 break-words">{children}</div>
    </div>
  );
}

/** One webhook: settings, test send, secret rotation, the signature sample for receivers, and its recent deliveries. */
export default function SubscriptionDrawer({ id, onClose, onChanged }: { id: string; onClose: () => void; onChanged: () => void }) {
  const sub = useFetch<Subscription>(`${WEBHOOKS_API}/subscriptions/${id}`);
  const [editing, setEditing] = useState(false);
  const [rotating, setRotating] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [secret, setSecret] = useState<string | null>(null);
  const [testing, setTesting] = useState(false);
  const s = sub.data;
  const refresh = () => { sub.reload(); onChanged(); };

  async function test() {
    if (!s) return;
    setTesting(true);
    try {
      const r = await api<{ ok: boolean; status_code: number | null; error: string | null; duration_ms: number | null }>(`${WEBHOOKS_API}/subscriptions/${s.id}/test`, { method: "POST" });
      if (r.ok) toast.success(`Test delivered: HTTP ${r.status_code} in ${r.duration_ms} ms`);
      else toast.error(r.error ?? "The test delivery failed");
      refresh();
    } catch { /* the api helper already showed the failure */ }
    setTesting(false);
  }

  return (
    <>
      <Dialog title={s?.name ?? "Webhook"} width={860} onClose={onClose}
        footer={<>
          <Button variant="danger" className="mr-auto" icon={<Trash2 />} disabled={!s} onClick={() => setDeleting(true)}>Delete</Button>
          <Button icon={<KeyRound />} disabled={!s} onClick={() => setRotating(true)}>Rotate secret</Button>
          <Button icon={<Pencil />} disabled={!s} onClick={() => setEditing(true)}>Edit</Button>
          <Button variant="primary" icon={<Send />} loading={testing} disabled={!s} onClick={() => void test()}>{testing ? "Sending..." : "Send test"}</Button>
        </>}>
        <div className="grid gap-6">
          {sub.error && <ErrorBanner>{sub.error}</ErrorBanner>}
          {!s && !sub.error && <SkeletonText lines={6} className="py-2" />}
          {s && (
            <>
              <div>
                <Row label="Status">
                  <span className="flex flex-wrap items-center gap-2">
                    <Badge tone={s.enabled ? "ok" : "neutral"} dot>{s.enabled ? "Enabled" : "Disabled"}</Badge>
                    {s.last_status && <Badge tone={s.last_status === "succeeded" ? "ok" : "err"}>Last attempt {s.last_status === "succeeded" ? "delivered" : "failed"}</Badge>}
                    {s.queued > 0 && <Badge tone="info">{s.queued} queued</Badge>}
                    {s.dead > 0 && <Badge tone="err">{s.dead} dead</Badge>}
                  </span>
                </Row>
                <Row label="Endpoint"><span className="mono break-all">{s.url}</span></Row>
                {s.description && <Row label="Description">{s.description}</Row>}
                <Row label="Events"><span className="flex flex-wrap gap-1.5">{s.events.map((e) => <Badge key={e} tone="violet" className="mono">{e}</Badge>)}</span></Row>
                <Row label="Attempts">{s.max_attempts} before a delivery becomes a dead letter</Row>
                <Row label="Signing secret"><span className="mono">{s.secret_hint}</span></Row>
                <Row label="Last attempt">{s.last_attempt_at ? `${fmtTime(s.last_attempt_at)}${s.last_status_code ? `, HTTP ${s.last_status_code}` : ""}` : "Never"}{s.last_error && <span className="block text-[var(--err)]">{s.last_error}</span>}</Row>
                <Row label="Created">{fmtTime(s.created_at)} by {s.created_by}</Row>
              </div>
              <div>
                <h3 className="mb-1 font-semibold">Verify requests on your side</h3>
                <p className="mb-2 leading-5 text-[var(--muted)]">
                  Each request carries <span className="mono">X-Lakehouse-Timestamp</span> and <span className="mono">X-Lakehouse-Signature</span> (<span className="mono">v1=</span> plus the hex HMAC-SHA256 of
                  the timestamp, a dot and the raw body, keyed with the secret). Compute it over the bytes you received, before parsing the JSON. Retries reuse the delivery id in <span className="mono">X-Lakehouse-Delivery</span>, so you can drop duplicates.
                </p>
                <CopyBlock text={VERIFY_SAMPLE} label="Copy sample" />
              </div>
              <div>
                <h3 className="mb-2 font-semibold">Recent deliveries</h3>
                <DeliveriesTab subscriptions={[s]} fixedSubscription={s.id} pageSizeDefault={10} onChanged={refresh} />
              </div>
            </>
          )}
        </div>
      </Dialog>
      {editing && s && <SubscriptionDialog sub={s} onClose={() => setEditing(false)} onSaved={refresh} onCreated={() => undefined} />}
      {rotating && s && (
        <ConfirmDialog title="Rotate the signing secret?" confirmLabel="Rotate secret" onClose={() => setRotating(false)}
          body={<p>A new secret signs every request from now on, including retries of deliveries that are already queued. Update the receiver right after you copy it, or it will reject requests.</p>}
          onConfirm={async () => {
            const r = await api<Subscription & { secret: string }>(`${WEBHOOKS_API}/subscriptions/${s.id}/rotate-secret`, { method: "POST" });
            setSecret(r.secret);
            refresh();
          }} />
      )}
      {secret && s && <SecretDialog name={s.name} secret={secret} rotated onClose={() => setSecret(null)} />}
      {deleting && s && (
        <ConfirmDialog title={`Delete ${s.name}?`} confirmLabel="Delete webhook" danger onClose={() => setDeleting(false)}
          body={<p>The webhook, its delivery log and any queued or dead deliveries are deleted. Nothing more is sent to the endpoint.</p>}
          onConfirm={async () => { await api(`${WEBHOOKS_API}/subscriptions/${s.id}`, { method: "DELETE" }); toast.success(`Webhook ${s.name} deleted`); onChanged(); onClose(); }} />
      )}
    </>
  );
}
