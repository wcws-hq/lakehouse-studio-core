// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { BellRing, Smartphone } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Section, SettingRow } from "@/components/admin/SettingsShell";
import { ErrorBanner } from "@/components/admin/ui";
import { Badge, Button, EmptyState, Table, toast, type Column } from "@/components/shell";
import { fullTime } from "./format";
import { currentSubscription, enablePush, pushState, removePush, type PushState } from "./pushClient";
import type { PushSubscriptionRow } from "./types";

export default function PushSection({ items, error, reload, onChanged }: { items: PushSubscriptionRow[] | null; error: string | null; reload: () => void; onChanged: () => void }) {
  const [state, setState] = useState<PushState | null>(null);
  const [mine, setMine] = useState<string | null>(null);
  const [busy, setBusy] = useState<number | string | "enable" | null>(null);

  const inspect = useCallback(() => currentSubscription()
    .catch(() => null)
    .then((s) => { setMine(s?.endpoint ?? null); setState(pushState()); }), []);
  useEffect(() => { inspect(); }, [inspect]);

  async function enable() {
    setBusy("enable");
    try {
      await enablePush();
      toast.success("Background push is on for this browser");
    } catch (e) {
      toast.error(e);
    }
    await inspect();
    reload();
    onChanged();
    setBusy(null);
  }

  async function remove(s: PushSubscriptionRow) {
    setBusy(s.id);
    try {
      await removePush(s.id, s.endpoint);
      toast.success(`Unsubscribed ${s.host}`);
    } catch (e) {
      toast.error(e);
    }
    await inspect();
    reload();
    onChanged();
    setBusy(null);
  }

  const thisBrowserOn = mine !== null && (items ?? []).some((s) => s.endpoint === mine);
  const ready = state?.kind === "ready";
  let status: string;
  if (!state) status = "Checking this browser...";
  else if (state.kind !== "ready") status = state.message;
  else if (thisBrowserOn) status = "This browser will show a system notification when an event you turned on for browser push happens.";
  else if (state.permission === "granted") status = "Permission is granted, but this browser is not subscribed yet.";
  else status = "Get a system notification even when the app is closed. Needs the Web Push service of your browser.";

  const columns: Column<PushSubscriptionRow>[] = [
    { key: "browser", header: "Browser", width: "34%", cell: (s) => (
      <div className="flex items-center gap-2">
        {mine === s.endpoint && <Badge tone="info">This browser</Badge>}
        <span className="truncate" title={s.user_agent ?? undefined}>{s.user_agent || "Unknown browser"}</span>
      </div>
    ) },
    { key: "host", header: "Service", width: "16%", cell: (s) => s.host },
    { key: "added", header: "Added", width: "130px", cell: (s) => fullTime(s.created_at) },
    { key: "last", header: "Last delivery", className: "whitespace-normal!", cell: (s) => (s.last_status === null ? <span className="text-[var(--muted)]">Never used</span> : (
      <div>
        <Badge tone={s.last_status === "ok" ? "ok" : "err"} dot>{s.last_status === "ok" ? "Delivered" : "Failed"}</Badge>
        {s.last_error && <div className="mt-0.5 break-words text-[12px] text-[var(--err)]">{s.last_error}</div>}
      </div>
    )) },
    { key: "act", header: <span className="sr-only">Actions</span>, width: "130px", align: "right", cell: (s) => (
      <Button size="sm" variant="danger" loading={busy === s.id} onClick={() => remove(s)} aria-label={`Unsubscribe ${s.host}`}>Unsubscribe</Button>
    ) },
  ];
  return (
    <Section title="Background push" icon={<Smartphone />} hue="emerald">
      <SettingRow title="Push when the browser is closed" description={status}>
        <Button variant="primary" icon={<BellRing />} loading={busy === "enable"} disabled={!ready || thisBrowserOn} onClick={enable}>
          {thisBrowserOn ? "Enabled in this browser" : "Enable background push"}
        </Button>
      </SettingRow>
      {error && <div className="py-3"><ErrorBanner>{error}</ErrorBanner></div>}
      {items !== null && items.length === 0 && <EmptyState compact art="list" title="No browsers are subscribed" description="Enable background push above to subscribe this browser." />}
      {items !== null && items.length > 0 && <div className="-mx-4 border-t border-[var(--divider)]"><Table columns={columns} rows={items} rowKey={(s) => String(s.id)} /></div>}
    </Section>
  );
}
