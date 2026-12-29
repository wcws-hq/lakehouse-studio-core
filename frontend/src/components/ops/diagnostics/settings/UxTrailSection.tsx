// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Footprints, Trash2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Button, IconButton, Input, Table, toast, type Column } from "@/components/shell";
import { MANAGE_HINT, dx, userHref, useBusy } from "../api";
import type { UxTrailUser } from "../types";
import { GatedButton, Section } from "../ui";
import { UserPicker, type PickedUser } from "../UserPicker";

/** People whose clicks and actions are recorded too. These changes apply at once; they are not part of the Save button. */
export function UxTrailSection({ users, ro, canOpen, onChanged }: { users: UxTrailUser[]; ro: boolean; canOpen: boolean; onChanged: () => void }) {
  const [who, setWho] = useState<PickedUser | null>(null);
  const [days, setDays] = useState("7");
  const { busy, run } = useBusy();
  const n = Number(days);
  const valid = Number.isInteger(n) && n >= 1 && n <= 30;

  const add = () => run(async () => {
    if (!who) return;
    await dx.putUxTrail(who.id, n);
    toast.success(`Full UX trail on for ${who.username} for ${n} ${n === 1 ? "day" : "days"}`);
    setWho(null);
    onChanged();
  });
  const remove = (u: UxTrailUser) => run(async () => {
    await dx.deleteUxTrail(u.user_id);
    toast.success(`Full UX trail off for ${u.username}`);
    onChanged();
  });

  const columns: Column<UxTrailUser>[] = [
    { key: "user", header: "Person", cell: (u) => (canOpen ? <Link href={userHref(u.user_id)} className="text-[var(--link)] hover:underline">{u.username}</Link> : u.username) },
    { key: "until", header: "Until", width: "200px", cell: (u) => <time dateTime={u.until}>{new Date(u.until).toLocaleString()}</time> },
    { key: "remove", header: "", width: "48px", align: "right", cell: (u) => <IconButton size="sm" label={`Turn off the UX trail for ${u.username}`} icon={<Trash2 />} disabled={ro || busy} onClick={() => void remove(u)} /> },
  ];
  return (
    <Section title="Per-user UX trail" note="For one person who reports a problem you cannot reproduce: also record their clicks and field-level actions (names and roles only, never typed values) for a few days. It turns itself off.">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        {who
          ? <span className="inline-flex h-8 items-center gap-2 rounded border border-[var(--accent-line)] bg-[var(--accent-bg)] px-3 text-[13px]">{who.name || who.username}<button type="button" aria-label="Choose someone else" className="text-[var(--muted)] hover:text-[var(--text)]" onClick={() => setWho(null)}>x</button></span>
          : <UserPicker label="Person for the UX trail" disabled={ro || busy} className="w-full sm:w-[280px]" onPick={setWho} />}
        <Input type="number" min={1} max={30} step={1} value={days} onChange={(e) => setDays(e.target.value)} invalid={!valid} aria-label="Days, 1 to 30" disabled={ro || busy} wrapperClassName="w-20" />
        <span className="text-[12px] text-[var(--muted)]">days</span>
        <GatedButton allowed={!ro} hint={MANAGE_HINT}>
          <Button icon={<Footprints />} loading={busy} disabled={ro || !who || !valid} onClick={() => void add()}>Turn on</Button>
        </GatedButton>
      </div>
      {!valid && <p role="alert" className="mb-2 text-[12px] text-[var(--err)]">Choose 1 to 30 days.</p>}
      <Table columns={columns} rows={users} rowKey={(u) => u.user_id} minWidth={420} empty={<p className="px-3 py-4 text-[var(--muted)]">Nobody has the full UX trail on.</p>} />
    </Section>
  );
}
