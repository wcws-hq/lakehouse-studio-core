// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { UserX } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { PersonPick } from "@/components/directory/PersonSelect";
import type { DirectoryEntry } from "@/components/directory/directory";
import TypedConfirm from "@/components/lakebase/TypedConfirm";
import { Card } from "@/components/ops/dashboard/ui";
import { Button, Field, toast } from "@/components/shell";
import type { EraseResult } from "./types";
import { Notice } from "./ui";

/** Crypto-erase of one person's AI history: their key salt is destroyed, so everything sealed for them stays on disk but can never be read again. */
export default function ErasePanel({ canManage, onChanged }: { canManage: boolean; onChanged: () => void }) {
  const [person, setPerson] = useState<DirectoryEntry | null>(null);
  const [confirming, setConfirming] = useState(false);
  const username = person?.username ?? "";

  const erase = async () => {
    if (!person) return;
    const r = await api<EraseResult>("/api/ai-protection/erase-user", { method: "POST", body: JSON.stringify({ user_id: person.id, confirm: username }) });
    toast.success(r.already ? `${username} was already erased` : `Erased the AI history of ${username}`);
    setPerson(null);
    onChanged();
  };

  return (
    <Card title="Erase a person's AI history" icon={<UserX />} hue="rose" note="For deletion requests. Applies to Vyx chats, playground conversations, agent runs and traces sealed for that person.">
      <div className="flex flex-col gap-3">
        <Notice tone="warn" title="This cannot be undone">
          The person&apos;s key salt is destroyed. Their sealed content is no longer readable by anyone, including an administrator with a legal access grant. Backups taken earlier still hold the sealed bytes, and they can be read again only if you restore a recovery bundle or a database backup that contains that salt, so delete or age out old backups and bundles when a request requires it.
        </Notice>
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Person" className="min-w-[260px]">
            <PersonPick value={person} onChange={setPerson} label="Person to erase" disabled={!canManage} />
          </Field>
          <Button variant="danger" icon={<UserX />} disabled={!canManage || !person} onClick={() => setConfirming(true)}>Erase AI history</Button>
        </div>
      </div>
      {confirming && person && (
        <TypedConfirm title={`Erase the AI history of ${username}`} expected={username} confirmLabel="Erase for good" onClose={() => setConfirming(false)} onConfirm={erase}>
          Everything this person wrote to Vyx, the playground and agents becomes unreadable for good. Their account, their queries and their data are not touched.
        </TypedConfirm>
      )}
    </Card>
  );
}
