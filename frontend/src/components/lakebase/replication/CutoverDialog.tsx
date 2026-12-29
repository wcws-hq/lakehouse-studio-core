// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CircleCheck, CircleX, RefreshCw } from "lucide-react";
import { fmtBytes, useFetch } from "@/components/admin/ui";
import { Badge, Button, Dialog, SkeletonText } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { CopyField } from "@/components/compute/ui";
import { useInstance } from "../context";
import FetchNotice from "../FetchNotice";
import type { Cutover } from "./types";

const LABELS: Record<Cutover["checks"][number]["id"], string> = {
  enabled: "The subscription is enabled",
  worker: "The apply worker is running",
  tables: "Every table is ready",
  lag: "The source is not ahead",
};

/** The cutover helper. It only reads: it never stops the source and never drops the subscription, the person does that when every check passes. */
export default function CutoverDialog({ database, name, onClose }: { database: string; name: string; onClose: () => void }) {
  const lb = useInstance();
  const out = useFetch<Cutover>(`/api/lakebase/${lb.ref}/replication/subscriptions/${encodeURIComponent(name)}/cutover?database=${encodeURIComponent(database)}`);
  const c = out.data;
  return (
    <Dialog title={`Cutover check for ${name}`} description="Run it before you stop the source. Nothing changes here." onClose={onClose} width={640}
      footer={<><Button icon={<RefreshCw />} onClick={out.reload}>Check again</Button><Button variant="primary" onClick={onClose}>Close</Button></>}>
      <FetchNotice error={out.error} stale={c != null} what="the cutover check" onRetry={out.reload} />
      {!c && !out.error && <SkeletonText lines={5} />}
      {c && (
        <div className="flex flex-col gap-4">
          <Notice tone={c.ready ? "ok" : "warn"}>{c.ready ? "Every check passes. Follow the steps below to switch over." : "Not ready yet. Fix what is marked below, then check again."}</Notice>
          <ul className="flex flex-col gap-1.5">
            {c.checks.map((k) => (
              <li key={k.id} className="flex items-start gap-2.5 rounded border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2">
                <span className={k.ok ? "mt-0.5 text-[var(--ok)]" : "mt-0.5 text-[var(--err)]"} aria-hidden>{k.ok ? <CircleCheck size={16} /> : <CircleX size={16} />}</span>
                <span className="min-w-0 flex-1"><span className="font-medium">{LABELS[k.id]}</span>{k.detail && <span className="block text-[12px] text-[var(--muted)]">{k.detail}</span>}</span>
                {k.id === "tables" && <Badge tone={k.ok ? "ok" : "warn"}>{c.tables.ready} of {c.tables.total}</Badge>}
                {k.id === "lag" && c.lag.known && <Badge tone={k.ok ? "ok" : "warn"}>{fmtBytes(c.lag.bytes)} behind</Badge>}
              </li>
            ))}
          </ul>
          <div>
            <div className="mb-1.5 font-medium">Steps</div>
            <ol className="flex list-decimal flex-col gap-1 pl-5">{c.steps.map((s) => <li key={s}>{s}</li>)}</ol>
          </div>
          {c.sequences.length > 0 && <CopyField label="Move the sequences (run in the SQL editor after the source stopped writing)" noun="statements" value={c.sequences.join("\n")} multiline />}
          {c.sequences_truncated && <Notice tone="info">Only the first sequences are listed.</Notice>}
        </div>
      )}
    </Dialog>
  );
}
