// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Button, toast } from "@/components/shell";
import { RolePicker } from "@/components/rbac/RolePicker";

/** The roles a person or group holds in every workspace, chosen with the role picker and saved with one button. */
export function DefaultRolesEditor({ selected, onSave }: { selected: string[]; onSave: (ids: string[]) => Promise<void> }) {
  const [draft, setDraft] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);
  const value = draft ?? selected;
  const dirty = draft !== null && (draft.length !== selected.length || draft.some((r) => !selected.includes(r)));

  async function save() {
    if (!draft) return;
    setBusy(true);
    try {
      await onSave(draft);
      setDraft(null);
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-3">
      <RolePicker multiple value={value} onChange={setDraft} />
      <div className="flex gap-2">
        <Button variant="primary" disabled={!dirty} loading={busy} onClick={() => void save()}>Save roles</Button>
        <Button disabled={!dirty || busy} onClick={() => setDraft(null)}>Discard changes</Button>
      </div>
    </div>
  );
}
