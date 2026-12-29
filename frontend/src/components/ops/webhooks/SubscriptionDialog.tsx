// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Check, ErrorBanner, useFetch } from "@/components/admin/ui";
import { Button, Dialog, Field, Input, SkeletonText, toast } from "@/components/shell";
import EventPicker from "./EventPicker";
import { WEBHOOKS_API, type EventInfo, type Subscription } from "./types";

/** Create (`sub` null) or edit a webhook. A created webhook hands back its secret through `onCreated`. */
export default function SubscriptionDialog({ sub, onClose, onSaved, onCreated }: {
  sub: Subscription | null; onClose: () => void; onSaved: () => void; onCreated: (sub: Subscription, secret: string) => void;
}) {
  const events = useFetch<{ events: EventInfo[] }>(`${WEBHOOKS_API}/events`);
  const [name, setName] = useState(sub?.name ?? "");
  const [url, setUrl] = useState(sub?.url ?? "");
  const [description, setDescription] = useState(sub?.description ?? "");
  const [patterns, setPatterns] = useState<string[]>(sub?.events ?? []);
  const [enabled, setEnabled] = useState(sub?.enabled ?? true);
  const [attempts, setAttempts] = useState(String(sub?.max_attempts ?? 6));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const attemptsOk = Number(attempts) >= 1 && Number(attempts) <= 10;
  const valid = name.trim() && url.trim() && patterns.length > 0 && attemptsOk;

  async function save() {
    setBusy(true);
    setError(null);
    const body = { name, url, events: patterns, enabled, description: description.trim() || null, max_attempts: Number(attempts) };
    try {
      if (sub) {
        await api(`${WEBHOOKS_API}/subscriptions/${sub.id}`, { method: "PATCH", body: JSON.stringify(body), quiet: true });
        toast.success(`Webhook ${name} saved`);
        onSaved();
        onClose();
      } else {
        const created = await api<Subscription & { secret: string }>(`${WEBHOOKS_API}/subscriptions`, { method: "POST", body: JSON.stringify(body), quiet: true });
        onSaved();
        onCreated(created, created.secret);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "The webhook could not be saved");
      setBusy(false);
    }
  }

  return (
    <Dialog title={sub ? "Edit webhook" : "Add a webhook"} width={680} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} disabled={!valid} onClick={() => void save()}>{sub ? "Save" : "Create webhook"}</Button></>}>
      <div className="grid gap-4">
        {error && <ErrorBanner>{error}</ErrorBanner>}
        <Field label="Name" required><Input value={name} maxLength={80} autoFocus wrapperClassName="w-full" onChange={(e) => setName(e.target.value)} /></Field>
        <Field label="Endpoint URL" required hint="Requests are POSTed here as JSON. http and https work; addresses on private networks are refused unless the server administrator allows the host.">
          <Input value={url} placeholder="https://hooks.example.com/lakehouse" autoComplete="off" wrapperClassName="w-full" onChange={(e) => setUrl(e.target.value)} />
        </Field>
        <Field label="Description (optional)"><Input value={description} maxLength={300} wrapperClassName="w-full" onChange={(e) => setDescription(e.target.value)} /></Field>
        <div>
          <span className="mb-1 block font-medium">Events<span className="ml-0.5 text-[var(--err)]">*</span></span>
          {events.error && <ErrorBanner>{events.error}</ErrorBanner>}
          {!events.data && !events.error && <SkeletonText lines={4} className="rounded-lg border border-[var(--line)] p-3" />}
          {events.data && <EventPicker catalogue={events.data.events} value={patterns} onChange={setPatterns} />}
          <span className="mt-1 block text-[12px] text-[var(--muted)]">Use audit.* for every audit row, or a prefix such as audit.token.* for one area.</span>
        </div>
        <div className="flex items-start gap-6">
          <Field label="Attempts before dead letter" error={attemptsOk ? undefined : "Enter a whole number from 1 to 10."} hint={attemptsOk ? "1 to 10, with growing waits between attempts." : undefined}>
            <Input type="number" min={1} max={10} value={attempts} invalid={!attemptsOk} wrapperClassName="w-[120px]" onChange={(e) => setAttempts(e.target.value)} />
          </Field>
          <div className="pt-7"><Check checked={enabled} onChange={setEnabled}>Enabled</Check></div>
        </div>
      </div>
    </Dialog>
  );
}
