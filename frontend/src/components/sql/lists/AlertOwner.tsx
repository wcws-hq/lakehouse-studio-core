// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { UserCog } from "lucide-react";
import { api } from "@/app/lib";
import { useIsAdmin } from "@/components/admin/ui";
import { DirectoryName, DirectoryPicker } from "@/components/directory/DirectoryPicker";
import type { DirectoryEntry } from "@/components/directory/directory";
import { Button, toast } from "@/components/shell";
import { ownerLabel } from "@/components/workspace/privacy";

/** "Assign new owner" for workspace administrators, shown in the alert's Share dialog (Databricks: Share, gear, Assign new owner). Nothing for anyone else. */
export function AssignOwner({ alertId, owner, onAssigned }: { alertId: string; owner: string; onAssigned: () => void }) {
  const isAdmin = useIsAdmin();
  const [picked, setPicked] = useState<DirectoryEntry | null>(null);
  const [saving, setSaving] = useState(false);
  const inflight = useRef(false); // a fast double click must not send twice
  if (isAdmin !== true) return null;

  async function confirm() {
    if (inflight.current || !picked?.username) return;
    inflight.current = true;
    setSaving(true);
    try {
      await api(`/api/alerts/${alertId}/owner`, { method: "PUT", body: JSON.stringify({ username: picked.username }) });
      toast.success(`${picked.name} is now the owner`);
      onAssigned();
    } catch (e) {
      toast.error(e);
    } finally {
      inflight.current = false;
      setSaving(false);
    }
  }

  return (
    <div className="mt-1 flex flex-col gap-2 rounded-lg border border-[var(--line)] px-3 py-2.5">
      <div className="flex items-center gap-1.5 font-medium"><UserCog size={14} aria-hidden />Assign new owner</div>
      <p className="text-[var(--muted)]">Only administrators can do this, for example when the owner has left. {ownerLabel(owner)} keeps no access unless you add them above.</p>
      {picked ? (
        <div className="flex flex-wrap items-center gap-2">
          <span className="min-w-0 flex-1">Make <DirectoryName entry={picked} className="inline-flex align-middle font-medium" /> the owner?</span>
          <Button onClick={() => setPicked(null)} disabled={saving}>Cancel</Button>
          <Button variant="primary" loading={saving} onClick={() => void confirm()}>Confirm</Button>
        </div>
      ) : (
        <DirectoryPicker kinds={["user"]} label="Find the new owner" placeholder="Type a name or email" onPick={setPicked} />
      )}
    </div>
  );
}
