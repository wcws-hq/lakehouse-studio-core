// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Toggle } from "@/components/admin/ui";
import { Button, Dialog, Field, Input, toast } from "@/components/shell";
import type { Retention } from "./types";

const DAY_MS = 86_400_000;
const MIN_DAYS = 30; // the server never purges anything newer than this, whatever the setting says (stores/settings.py::MIN_AUDIT_RETENTION_DAYS)
const date = (d: Date) => d.toLocaleDateString(undefined, { dateStyle: "medium" });

/** How long audit entries are kept, whether old ones are removed automatically, and a manual purge behind a typed confirmation. */
export default function RetentionDialog({ retention, onSaved, onClose }: { retention: Retention; onSaved: () => void; onClose: () => void }) {
  const [days, setDays] = useState(String(retention.days));
  const [auto, setAuto] = useState(retention.auto_purge);
  const [typed, setTyped] = useState("");
  const [saving, setSaving] = useState(false);
  const [purging, setPurging] = useState(false);
  const [opened] = useState(() => Date.now());

  const n = Number(days);
  const valid = Number.isInteger(n) && n >= MIN_DAYS && n <= 3650;
  const dirty = n !== retention.days || auto !== retention.auto_purge;
  const kept = Math.max(retention.days, MIN_DAYS);
  const cutoff = new Date(opened - kept * DAY_MS);

  async function save() {
    setSaving(true);
    try {
      await api<Retention>("/api/ops/audit/retention", { method: "PUT", body: JSON.stringify({ days: n, auto_purge: auto }) });
      toast.success("Retention saved");
      onSaved();
      onClose();
    } catch {
      setSaving(false); // the api helper already toasted the reason
    }
  }

  async function purge() {
    setPurging(true);
    try {
      const r = await api<{ deleted: number; before: string }>("/api/settings/audit/purge", { method: "POST", body: JSON.stringify({}) }); // the server uses the saved period
      toast.success(r.deleted === 0 ? "No entries were old enough to remove" : `Removed ${r.deleted.toLocaleString()} ${r.deleted === 1 ? "entry" : "entries"} from before ${date(new Date(r.before))}`);
      onSaved();
      setTyped("");
    } catch {
      // the api helper already toasted the reason
    } finally {
      setPurging(false);
    }
  }

  return (
    <Dialog title="Audit retention" onClose={onClose} width={520}
      description="How long entries stay in the audit log. Purging removes the oldest entries for good, and the purge itself is recorded."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={saving} disabled={!valid || !dirty} onClick={save}>Save</Button></>}>
      <div className="flex flex-col gap-5">
        <Field label="Keep entries for (days)" hint={`Between ${MIN_DAYS} and 3650 days. Newer entries are never purged.`} error={valid ? undefined : `Enter a whole number from ${MIN_DAYS} to 3650`}>
          <Input type="number" min={MIN_DAYS} max={3650} value={days} onChange={(e) => setDays(e.target.value)} invalid={!valid} wrapperClassName="w-40" aria-label="Keep entries for days" />
        </Field>
        <div className="flex items-start gap-3">
          <Toggle checked={auto} onChange={setAuto} label="Purge old entries automatically" />
          <div>
            <div className="font-medium">Purge old entries automatically</div>
            <div className="text-[12px] text-[var(--muted)]">
              A daily job removes entries past the retention period.
              {retention.last_purge_at && ` Last run ${new Date(retention.last_purge_at).toLocaleString()}, removed ${(retention.last_deleted ?? 0).toLocaleString()}.`}
            </div>
          </div>
        </div>

        <div className="rounded-lg border border-[var(--line)] p-3">
          <div className="font-medium">Purge now</div>
          <p className="mt-1 text-[12px] text-[var(--muted)]">
            Removes every entry from before {date(cutoff)} ({kept} days ago). The purge is recorded in the chain, so verification still passes. This cannot be undone.
            {dirty && " Save your changes first: the purge uses the saved period."}
          </p>
          <div className="mt-3 flex items-end gap-2">
            <Field label="Type purge to confirm">
              <Input value={typed} onChange={(e) => setTyped(e.target.value)} placeholder="purge" autoComplete="off" wrapperClassName="w-40" aria-label="Type purge to confirm" />
            </Field>
            <Button variant="danger" loading={purging} disabled={typed !== "purge" || dirty} onClick={purge}>Purge now</Button>
          </div>
        </div>
      </div>
    </Dialog>
  );
}
