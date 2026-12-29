// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { RotateCcw } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { ConfirmDialog, ErrorBanner, fmtMs, Pager, Select, useFetch } from "@/components/admin/ui";
import { Toolbar } from "@/components/admin/SettingsShell";
import { Badge, Button, EmptyState, Input, Table, toast, type Column } from "@/components/shell";
import DeliveryDialog from "./DeliveryDialog";
import { fmtShort, WEBHOOKS_API, STATUS_LABEL, STATUS_TONE, type Delivery, type DeliveryStatus, type Subscription } from "./types";

const STATUS_OPTIONS = [{ value: "", label: "Any status" }, ...(["pending", "retrying", "succeeded", "dead", "failed"] as DeliveryStatus[]).map((s) => ({ value: s, label: STATUS_LABEL[s] }))];

function result(d: Delivery) {
  if (d.last_error) return <span className="text-[var(--err)]" title={d.last_error}>{d.last_error}</span>;
  if (d.last_status_code) return <span>HTTP {d.last_status_code} <span className="text-[var(--muted)]">in {fmtMs(d.last_duration_ms)}</span></span>;
  return <span className="text-[var(--muted)]">Not sent yet</span>;
}

/** The delivery log (`deadOnly` false) or the dead-letter view. `fixedSubscription` narrows both to one webhook. */
export default function DeliveriesTab({ subscriptions, deadOnly = false, fixedSubscription, pageSizeDefault = 20, onChanged }: {
  subscriptions: Subscription[]; deadOnly?: boolean; fixedSubscription?: string; pageSizeDefault?: number; onChanged?: () => void;
}) {
  const [subscription, setSubscription] = useState(fixedSubscription ?? "");
  const [status, setStatus] = useState("");
  const [event, setEvent] = useState("");
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(pageSizeDefault);
  const [open, setOpen] = useState<string | null>(null);
  const [bulk, setBulk] = useState(false);

  const params = new URLSearchParams({ limit: String(pageSize), offset: String(page * pageSize) });
  if (subscription) params.set("subscription_id", subscription);
  if (deadOnly) params.set("status", "dead");
  else if (status) params.set("status", status);
  if (event.trim()) params.set("event", event.trim());
  const list = useFetch<{ items: Delivery[]; total: number }>(`${WEBHOOKS_API}/deliveries?${params}`, 10000);
  const rows = list.data?.items ?? [];
  const total = list.data?.total ?? 0;
  const changed = () => { list.reload(); onChanged?.(); };

  async function redeliverOne(d: Delivery) {
    try {
      await api(`${WEBHOOKS_API}/deliveries/${d.id}/redeliver`, { method: "POST" });
      toast.success("Queued for another attempt");
      changed();
    } catch { /* the api helper already showed the failure */ }
  }

  const columns: Column<Delivery>[] = [
    { key: "status", header: "Status", width: "122px", cell: (d) => <Badge tone={STATUS_TONE[d.status]} dot>{STATUS_LABEL[d.status]}</Badge> },
    { key: "event", header: "Event", width: "20%", cell: (d) => <span className="mono block truncate text-[12px]" title={d.event}>{d.event}</span> },
    ...(fixedSubscription ? [] : [{ key: "webhook", header: "Webhook", width: "14%", cell: (d: Delivery) => <span className="block truncate" title={d.subscription_name}>{d.subscription_name}</span> }]),
    { key: "attempts", header: "Attempts", width: "84px", align: "right" as const, cell: (d) => <span className="tnum">{d.attempts}</span> },
    { key: "result", header: "Last result", cell: (d) => (
      <span className="block truncate">
        {result(d)}
        {d.next_attempt_at && <span className="ml-2 text-[12px] text-[var(--muted)]">next {fmtShort(d.next_attempt_at)}</span>}
      </span>
    ) },
    { key: "created", header: "Created", width: "130px", cell: (d) => <span className="text-[12px] text-[var(--muted)]">{fmtShort(d.created_at)}</span> },
    ...(deadOnly ? [{ key: "actions", className: "sticky right-0 bg-[var(--bg)] shadow-[-14px_0_12px_-8px_var(--bg)]", header: <span className="sr-only">Actions</span>, width: "116px", align: "right" as const, cell: (d: Delivery) => (
      <span onClick={(e) => e.stopPropagation()}>
        <Button size="sm" aria-label={`Redeliver ${d.event}`} icon={<RotateCcw />} onClick={() => void redeliverOne(d)}>Redeliver</Button>
      </span>
    ) }] : []),
  ];

  return (
    <div>
      <Toolbar right={deadOnly && total > 0 ? <Button icon={<RotateCcw />} onClick={() => setBulk(true)}>Redeliver all ({total})</Button> : undefined}>
        {!fixedSubscription && (
          <Select label="Webhook" className="w-[200px]" value={subscription} onChange={(v) => { setSubscription(v); setPage(0); }}
            options={[{ value: "", label: "All webhooks" }, ...subscriptions.map((s) => ({ value: s.id, label: s.name }))]} />
        )}
        {!deadOnly && <Select label="Status" className="w-[160px]" value={status} onChange={(v) => { setStatus(v); setPage(0); }} options={STATUS_OPTIONS} />}
        <Input wrapperClassName="w-[240px]" value={event} aria-label="Filter by event" placeholder="Event, for example job.failed" onChange={(e) => { setEvent(e.target.value); setPage(0); }} />
      </Toolbar>
      {list.error && <ErrorBanner>{list.error}</ErrorBanner>}
      <Table className={fixedSubscription ? undefined : "[&_table]:min-w-[820px]"} columns={columns} rows={rows} rowKey={(d) => d.id} loading={!list.data && !list.error} onRowClick={(d) => setOpen(d.id)}
        empty={<EmptyState compact art={deadOnly ? "folder" : "search"} title={deadOnly ? "No dead letters" : "No deliveries match"}
          description={deadOnly ? "Deliveries that fail every attempt are kept here until you redeliver or discard them." : "Events are logged here once a webhook is subscribed to them."} />} />
      {total > 0 && <Pager page={page} pages={Math.ceil(total / pageSize)} total={total} label="deliveries" pageSize={pageSize} onPage={setPage} onPageSize={(n) => { setPageSize(n); setPage(0); }} />}
      {open && <DeliveryDialog key={open} id={open} onClose={() => setOpen(null)} onChanged={changed} />}
      {bulk && (
        <ConfirmDialog title="Redeliver every dead letter?" confirmLabel="Redeliver all" onClose={() => setBulk(false)}
          body={<p>All {total} dead letters{subscription ? " of this webhook" : ""} go back on the queue with a fresh set of attempts. Dead letters of disabled webhooks stay where they are.</p>}
          onConfirm={async () => {
            const r = await api<{ requeued: number; skipped_disabled: number }>(`${WEBHOOKS_API}/deliveries/redeliver`, { method: "POST", body: JSON.stringify({ subscription_id: subscription || null }) });
            toast.success(`${r.requeued} queued for another attempt${r.skipped_disabled ? `, ${r.skipped_disabled} skipped because their webhook is disabled` : ""}`);
            changed();
          }} />
      )}
    </div>
  );
}
