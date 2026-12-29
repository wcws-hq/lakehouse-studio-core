// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { Power, RotateCw } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, Skeleton, toast } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { Panel } from "@/components/compute/ui";
import { useInstance } from "../context";
import FetchNotice from "../FetchNotice";
import type { PreloadOption, PreloadStatus } from "./types";

const DATABASE_LIBRARY = "pg_cron"; // the one library that works in a single database, chosen when it is turned on

function RestartDialog({ label, onConfirm, onClose }: { label: string; onConfirm: () => Promise<void>; onClose: () => void }) {
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);
  const go = async () => {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(true);
    try {
      await onConfirm();
      onClose();
    } catch (e) {
      toast.error(e);
      inflight.current = false;
      setBusy(false);
    }
  };
  return (
    <Dialog title="Restart the server" onClose={busy ? () => undefined : onClose} dismissOnBackdrop={!busy}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="danger" icon={<RotateCw />} loading={busy} onClick={go}>Restart now</Button></>}>
      <div className="flex flex-col gap-3">
        <p>{label} restarts. Every open connection is dropped, and programs using the database reconnect on their own or need a retry. It takes a few seconds.</p>
        <Notice tone="warn">If the server cannot start with the new libraries, the previous settings are put back and it is started again.</Notice>
      </div>
    </Dialog>
  );
}

/** Libraries the server loads at start (pg_stat_statements, pg_cron). Changing them needs a restart, which is a separate, confirmed step. */
export default function PreloadPanel({ status, error, onRetry, database, onChanged }: { status: PreloadStatus | null; error: string | null; onRetry: () => void; database: string; onChanged: () => void }) {
  const lb = useInstance();
  const [busy, setBusy] = useState<string | null>(null);
  const inflight = useRef(false);
  const [confirm, setConfirm] = useState(false);

  const toggle = async (o: PreloadOption) => {
    if (inflight.current) return;
    inflight.current = true;
    setBusy(o.library);
    try {
      const enabled = !o.configured;
      await api<PreloadStatus>(`/api/lakebase/${lb.ref}/extensions/preload`, { method: "POST", body: JSON.stringify({ library: o.library, enabled, database }) });
      toast.success(`${o.label} ${enabled ? "will load" : "will stop loading"} at the next restart`);
      onChanged();
    } catch (e) {
      toast.error(e);
    } finally {
      inflight.current = false;
      setBusy(null);
    }
  };

  const restart = async () => {
    try {
      await api<PreloadStatus>(`/api/lakebase/${lb.ref}/extensions/restart`, { method: "POST", body: JSON.stringify({ confirm: true }) });
    } catch (e) {
      onChanged(); // a server that did not start has had the previous libraries put back: show them, and the restart that was asked for is moot
      setConfirm(false);
      throw e;
    }
    toast.success("The server restarted");
    onChanged();
  };

  return (
    <Panel title="Server libraries" description="Some extensions only work when PostgreSQL loads their library as it starts."
      actions={status?.editable && status.restart_required ? <Button variant="primary" icon={<RotateCw />} onClick={() => setConfirm(true)}>Restart server</Button> : undefined}>
      <FetchNotice error={error} stale={status != null} what="the server libraries" onRetry={onRetry} />
      {!status && !error && <div role="status" aria-label="Loading" className="flex flex-col gap-2"><Skeleton className="h-10 w-full" /><Skeleton className="h-10 w-full" /></div>}
      {status && (
        <div className="flex flex-col gap-3">
          {status.note && <Notice tone="info">{status.note}</Notice>}
          {status.restart_required && <Notice tone="warn">A change is waiting for a restart. Running now: {status.running.join(", ") || "nothing"}. After the restart: {status.pending.join(", ") || "nothing"}.</Notice>}
          <ul className="divide-y divide-[var(--divider)]">
            {status.options.map((o) => (
              <li key={o.library} className="flex flex-wrap items-center gap-3 py-2.5 first:pt-0 last:pb-0">
                <div className="min-w-0 flex-1 basis-[220px]">
                  <div className="flex flex-wrap items-center gap-x-2"><span className="font-medium">{o.label}</span><span className="mono text-[12px] text-[var(--muted)]">{o.library}</span></div>
                  <div className="text-[12px] text-[var(--muted)]">
                    {o.source === "postgresql.conf" ? "Set in postgresql.conf. Change it in that file."
                      : o.library === DATABASE_LIBRARY ? `Works in one database. Turning it on uses ${database}${status.cron_database ? ` (now ${status.cron_database})` : ""}.` : "Loaded when the server starts."}
                  </div>
                </div>
                {o.loaded ? <Badge tone="ok" dot>Loaded</Badge> : o.configured ? <Badge tone="warn" dot>Loads after restart</Badge> : <Badge tone="neutral">Off</Badge>}
                {status.editable && o.source !== "postgresql.conf" && (
                  <Button size="sm" icon={<Power />} loading={busy === o.library} disabled={busy !== null} onClick={() => toggle(o)}>{o.configured ? "Turn off" : "Turn on"}</Button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
      {confirm && <RestartDialog label={lb.instance?.label ?? "The server"} onConfirm={restart} onClose={() => setConfirm(false)} />}
    </Panel>
  );
}
