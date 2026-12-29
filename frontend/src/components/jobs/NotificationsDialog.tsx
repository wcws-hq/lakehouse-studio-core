// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { Plus, Send, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Dialog, IconButton, Select, toast } from "@/components/shell";
import { ErrorBox } from "./extra";
import { useFetch } from "./ui";
import type { Draft } from "./draft";
import type { Job, NotificationEvent, Notifications } from "./types";

export type Destination = { id: string; name: string; service: string; masked: string; last_status: string | null };

const DESTINATIONS_PAGE = "/settings/workspace/notifications/notification-destinations";
const EVENTS: { id: NotificationEvent; label: string }[] = [{ id: "start", label: "Start" }, { id: "success", label: "Success" }, { id: "failure", label: "Failure" }];

/** Which workspace destinations receive messages when a run of this job starts, succeeds or fails. */
export function NotificationsDialog({ job, onSave, onClose }: { job: Job; onSave: (patch: Partial<Draft>) => Promise<void>; onClose: () => void }) {
  const destinations = useFetch<Destination[]>("/api/settings/notification-destinations");
  const [value, setValue] = useState<Notifications>(job.notifications);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const list = destinations.data ?? [];
  const row = (i: number, patch: Partial<Notifications["destinations"][number]>) =>
    setValue({ ...value, destinations: value.destinations.map((d, j) => (j === i ? { ...d, ...patch } : d)) });
  const toggle = (i: number, ev: NotificationEvent) => {
    const events = value.destinations[i].events;
    row(i, { events: events.includes(ev) ? events.filter((e) => e !== ev) : [...events, ev] });
  };
  const free = list.filter((d) => !value.destinations.some((v) => v.destination_id === d.id));

  async function test(id: string) {
    const sent = api<{ ok: boolean; error: string | null }>(`/api/jobs/${job.id}/notifications/test`, { method: "POST", body: JSON.stringify({ destination_id: id }) })
      .then((r) => { if (!r.ok) throw new Error(`Delivery failed: ${r.error ?? "unknown error"}`); });
    await toast.promise(sent, { loading: "Sending test message...", success: "Test message delivered" }).catch(() => undefined);
  }

  async function save() {
    if (value.destinations.some((d) => !d.destination_id || d.events.length === 0)) { setError("Choose a destination and at least one event for every notification."); return; }
    setBusy(true); setError(null);
    try { await onSave({ notifications: value }); toast.success("Notifications saved"); onClose(); } catch (e) { toast.error(e); setBusy(false); }
  }

  const noDestinations = destinations.data && list.length === 0;
  const th = "px-2 pb-2 text-left font-semibold";

  return (
    <Dialog title="Job notifications" width={880} onClose={onClose}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" onClick={save} loading={busy}>Save</Button></>}>
      <div className="space-y-4">
        <p className="text-[var(--muted)]">Messages go to the notification destinations of this workspace (email, Slack, Microsoft Teams, webhooks and any other Apprise service).</p>
        {destinations.error && <ErrorBox>{destinations.error}</ErrorBox>}
        {noDestinations && (
          <div className="rounded-lg border border-[var(--accent-line)] bg-[var(--accent-bg)] px-4 py-3">
            No notification destinations are set up yet, so there is nowhere to send messages.{" "}
            <Link href={DESTINATIONS_PAGE} className="text-[var(--link)] hover:underline">Add a destination in workspace settings</Link>.
          </div>
        )}

        {value.destinations.length === 0 ? (
          <div className="py-2 text-[var(--muted)]">No notifications set for this job.</div>
        ) : (
          <table className="w-full border-collapse">
            <thead><tr><th className={th}>Destination</th>{EVENTS.map((e) => <th key={e.id} className={`${th} w-24 text-center`}>{e.label}</th>)}<th className="w-20" /></tr></thead>
            <tbody>
              {value.destinations.map((d, i) => (
                <tr key={i} className="border-t border-[var(--divider)]">
                  <td className="px-2 py-2">
                    <Select<string> className="w-[300px]" value={d.destination_id || null} placeholder="Select a destination" onChange={(id) => row(i, { destination_id: id })}
                      options={list.filter((o) => o.id === d.destination_id || free.includes(o)).map((o) => ({ value: o.id, label: o.name, description: `${o.service} ${o.masked}` }))} />
                  </td>
                  {EVENTS.map((e) => (
                    <td key={e.id} className="px-2 py-2 text-center">
                      <input type="checkbox" aria-label={`${e.label} notification`} checked={d.events.includes(e.id)} onChange={() => toggle(i, e.id)} className="size-4 accent-[var(--accent)]" />
                    </td>
                  ))}
                  <td className="px-2 py-2">
                    <span className="flex justify-end">
                      <IconButton label="Send test message" icon={<Send />} disabled={!d.destination_id} onClick={() => test(d.destination_id)} />
                      <IconButton label="Remove notification" icon={<Trash2 />} onClick={() => setValue({ ...value, destinations: value.destinations.filter((_, j) => j !== i) })} />
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        <div className="space-y-1">
          <label className="flex h-7 cursor-pointer items-center gap-2"><input type="checkbox" className="size-4 accent-[var(--accent)]" checked={value.mute_skipped} onChange={(e) => setValue({ ...value, mute_skipped: e.target.checked })} />Mute notifications for skipped runs</label>
          <label className="flex h-7 cursor-pointer items-center gap-2"><input type="checkbox" className="size-4 accent-[var(--accent)]" checked={value.mute_canceled} onChange={(e) => setValue({ ...value, mute_canceled: e.target.checked })} />Mute notifications for canceled runs</label>
        </div>

        <Button icon={<Plus />} disabled={free.length === 0}
          onClick={() => setValue({ ...value, destinations: [...value.destinations, { destination_id: free[0]?.id ?? "", events: ["failure"] }] })}>Add notification</Button>
        {error && <ErrorBox>{error}</ErrorBox>}
      </div>
    </Dialog>
  );
}
