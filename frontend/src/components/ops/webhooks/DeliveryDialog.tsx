// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { RotateCcw, Trash2 } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { ConfirmDialog, CopyBlock, ErrorBanner, fmtMs, fmtTime, useFetch } from "@/components/admin/ui";
import { Badge, Button, Dialog, SkeletonText, toast } from "@/components/shell";
import { WEBHOOKS_API, STATUS_LABEL, STATUS_TONE, type DeliveryDetail } from "./types";

/** Request and response of every attempt of one delivery, with redeliver and discard for dead letters. */
export default function DeliveryDialog({ id, onClose, onChanged }: { id: string; onClose: () => void; onChanged: () => void }) {
  const d = useFetch<DeliveryDetail>(`${WEBHOOKS_API}/deliveries/${id}`);
  const [discarding, setDiscarding] = useState(false);
  const [busy, setBusy] = useState(false);
  const x = d.data;

  async function redeliver() {
    setBusy(true);
    try {
      await api(`${WEBHOOKS_API}/deliveries/${id}/redeliver`, { method: "POST" });
      toast.success("Queued for another attempt");
      onChanged();
      onClose();
    } catch {
      setBusy(false);
    }
  }

  return (
    <>
      <Dialog title="Delivery" width={820} onClose={onClose}
        footer={<>
          {x?.status === "dead" && <Button variant="danger" className="mr-auto" icon={<Trash2 />} onClick={() => setDiscarding(true)}>Discard</Button>}
          {x?.status === "dead" && <Button icon={<RotateCcw />} loading={busy} onClick={() => void redeliver()}>Redeliver</Button>}
          <Button variant="primary" onClick={onClose}>Close</Button>
        </>}>
        <div className="grid gap-5">
          {d.error && <ErrorBanner>{d.error}</ErrorBanner>}
          {!x && !d.error && <SkeletonText lines={5} className="py-2" />}
          {x && (
            <>
              <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
                <Badge tone={STATUS_TONE[x.status]} dot>{STATUS_LABEL[x.status]}</Badge>
                <Badge tone="violet" className="mono">{x.event}</Badge>
                <span className="text-[var(--muted)]">to {x.subscription_name}</span>
                <span className="text-[var(--muted)]">{x.attempts} {x.attempts === 1 ? "attempt" : "attempts"}</span>
                <span className="text-[var(--muted)]">{fmtTime(x.created_at)}</span>
                {x.next_attempt_at && <span className="text-[var(--muted)]">next attempt {fmtTime(x.next_attempt_at)}</span>}
              </div>
              <div>
                <h3 className="mb-1.5 font-semibold">Payload</h3>
                <CopyBlock text={JSON.stringify(x.payload ?? x.payload_raw, null, 2)} label="Copy payload" />
              </div>
              <div>
                <h3 className="mb-2 font-semibold">Attempts</h3>
                {x.attempt_log.length === 0 && <p className="text-[var(--muted)]">No attempt has been made yet.</p>}
                <div className="grid gap-3">
                  {x.attempt_log.map((a) => (
                    <div key={a.n} className="rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3">
                      <div className="flex flex-wrap items-center gap-3">
                        <span className="font-semibold">Attempt {a.n}</span>
                        <Badge tone={a.status_code && a.status_code < 300 ? "ok" : "err"} dot>{a.status_code ? `HTTP ${a.status_code}` : "No response"}</Badge>
                        <span className="text-[var(--muted)]">{fmtMs(a.duration_ms)}</span>
                        <span className="text-[var(--muted)]">{fmtTime(a.started_at)}</span>
                      </div>
                      {a.error && <p className="mt-2 break-words text-[var(--err)]">{a.error}</p>}
                      {Object.keys(a.request_headers).length > 0 && (
                        <>
                          <div className="mt-3 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Request headers (the signature is not stored)</div>
                          <pre className="mono mt-1 overflow-auto rounded-md border border-[var(--divider)] bg-[var(--bg)] p-2 text-[12px] leading-5">{Object.entries(a.request_headers).map(([k, v]) => `${k}: ${v}`).join("\n")}</pre>
                        </>
                      )}
                      {a.response && (
                        <>
                          <div className="mt-3 text-[12px] font-semibold uppercase tracking-wide text-[var(--muted)]">Response body (first 2 KB)</div>
                          <pre className="mono mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-all rounded-md border border-[var(--divider)] bg-[var(--bg)] p-2 text-[12px] leading-5">{a.response}</pre>
                        </>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            </>
          )}
        </div>
      </Dialog>
      {discarding && (
        <ConfirmDialog title="Discard this dead letter?" confirmLabel="Discard" danger onClose={() => setDiscarding(false)}
          body={<p>The delivery and its attempt log are deleted. The endpoint will not receive this event.</p>}
          onConfirm={async () => { await api(`${WEBHOOKS_API}/deliveries/${id}`, { method: "DELETE" }); toast.success("Dead letter discarded"); onChanged(); onClose(); }} />
      )}
    </>
  );
}
