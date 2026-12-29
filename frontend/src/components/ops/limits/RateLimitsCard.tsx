// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import type { Principal } from "@/components/admin/types";
import { Toggle, useFetch } from "@/components/admin/ui";
import { api } from "@/app/lib";
import { Gauge } from "lucide-react";
import { Button, Field, IconTile, Input, Skeleton, toast } from "@/components/shell";
import RecentRefusals from "./RecentRefusals";
import { CLASSES, MAX_PER_MINUTE, type LimitClass, type LimitsResponse } from "./types";

type Draft = { enabled: boolean } & Record<LimitClass, string>;

const toDraft = (c: LimitsResponse["config"]): Draft => ({ enabled: c.enabled, auth: String(c.auth), write: String(c.write), read: String(c.read), heavy: String(c.heavy) });
const validCount = (text: string) => /^\d+$/.test(text) && Number(text) >= 1 && Number(text) <= MAX_PER_MINUTE;

/** Per-person request limits for this environment: shown to anyone who may read operations data, editable by administrators. */
export default function RateLimitsCard() {
  const me = useFetch<Principal>("/api/settings/whoami");
  const isAdmin = me.data?.permissions?.includes("admin.manage") ?? false;
  const limits = useFetch<LimitsResponse>("/api/ops/limits");
  const data = limits.data;
  const [edits, setDraft] = useState<Draft | null>(null); // null until the person changes something; the form then shows the saved values
  const [saving, setSaving] = useState(false);
  const inFlight = useRef(false); // a second click lands before the button re-renders as disabled
  const draft = edits ?? (data ? toDraft(data.config) : null);
  const dirty = !!data && !!edits && JSON.stringify(edits) !== JSON.stringify(toDraft(data.config));
  const valid = !!draft && CLASSES.every((c) => validCount(draft[c]));

  async function save() {
    if (!draft || inFlight.current) return;
    inFlight.current = true;
    setSaving(true);
    try {
      await api<LimitsResponse>("/api/ops/limits", {
        method: "PUT",
        body: JSON.stringify({ enabled: draft.enabled, auth: Number(draft.auth), write: Number(draft.write), read: Number(draft.read), heavy: Number(draft.heavy) }),
      });
      setDraft(null);
      limits.reload();
      toast.success("Rate limits saved");
    } catch {
      // the api helper already toasted the reason
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  }

  return (
    <section aria-label="Rate limits" className="mb-6 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-5 shadow-[var(--shadow-card)]">
      <div className="flex items-center gap-3">
        <IconTile icon={<Gauge />} hue="amber" size="md" />
        <h2 className="text-[16px] font-semibold tracking-[-0.01em]">Rate limits</h2>
        {draft && <Toggle checked={draft.enabled} onChange={(v) => setDraft({ ...draft, enabled: v })} label="Rate limits on" disabled={!isAdmin} />}
      </div>
      <p className="mt-2 max-w-3xl text-[var(--muted)]">
        Each person can make a set number of requests per minute, counted separately for four kinds of request and separately in each environment. Beyond the limit the server answers 429 with a Retry-After header that says when to try again. Health checks, live streams and incoming webhooks are never counted.
      </p>

      {limits.error && <p role="alert" className="mt-3 rounded-md border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)]">{/403|permission/i.test(limits.error) ? "Rate limits are visible to people who can read operations data. Ask an administrator for access." : limits.error}</p>}
      {!limits.error && (!data || !draft) && <Skeleton className="mt-4 h-24 w-full" />}

      {data && draft && (
        <>
          <div className="mt-4 grid max-w-3xl gap-x-6 gap-y-4 sm:grid-cols-2">
            {CLASSES.map((c) => (
              <Field key={c} label={data.labels[c]}>
                <Input type="number" min={1} max={MAX_PER_MINUTE} value={draft[c]} disabled={!isAdmin || !draft.enabled} invalid={!validCount(draft[c])}
                  onChange={(e) => setDraft({ ...draft, [c]: e.target.value })} trailing={<span className="text-[12px]">per min</span>} aria-label={`${data.labels[c]} per minute`} />
                <span className="flex items-center gap-2 text-[12px] text-[var(--muted)]">
                  Default {data.defaults[c].toLocaleString()}
                  {isAdmin && draft[c] !== String(data.defaults[c]) && (
                    <Button variant="link" size="sm" className="text-[12px]" onClick={() => setDraft({ ...draft, [c]: String(data.defaults[c]) })}>Reset to default</Button>
                  )}
                </span>
              </Field>
            ))}
          </div>
          {isAdmin ? (
            <div className="mt-4 flex items-center gap-2">
              <Button variant="primary" loading={saving} disabled={!dirty || !valid} onClick={save}>Save</Button>
              <Button disabled={!dirty || saving} onClick={() => setDraft(toDraft(data.config))}>Discard</Button>
              {!valid && <span className="text-[12px] text-[var(--err)]">Each limit is a whole number from 1 to {MAX_PER_MINUTE.toLocaleString()}.</span>}
            </div>
          ) : (
            <p className="mt-4 text-[12px] text-[var(--muted)]">Only administrators can change rate limits.</p>
          )}
          <RecentRefusals recent={data.recent} labels={data.labels} onRefresh={limits.reload} />
        </>
      )}
    </section>
  );
}
