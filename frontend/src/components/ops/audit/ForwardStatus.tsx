// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Badge } from "@/components/shell";
import type { Forward } from "./types";

const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : "never");

/** Read-only state of the forwarder: what was sent, when it last worked, and what to look at when it did not. */
export default function ForwardStatus({ forward }: { forward: Forward }) {
  const waiting = forward.enabled ? Math.max(0, forward.head_id - forward.cursor) : 0;
  return (
    <section aria-label="Forwarding status" className="rounded-lg border border-[var(--line)] p-3">
      <div className="mb-2 flex items-center gap-2">
        <span className="font-medium">Status</span>
        <Badge tone={forward.last_error ? "err" : forward.enabled ? "ok" : "neutral"} dot>
          {forward.last_error ? "Last send failed" : forward.enabled ? "Forwarding" : "Off"}
        </Badge>
      </div>
      <dl className="grid grid-cols-2 gap-x-6 gap-y-2">
        <div><dt className="text-[12px] text-[var(--muted)]">Entries sent</dt><dd>{forward.sent.toLocaleString()}</dd></div>
        <div><dt className="text-[12px] text-[var(--muted)]">Waiting to send</dt><dd>{waiting.toLocaleString()}</dd></div>
        <div className="col-span-2"><dt className="text-[12px] text-[var(--muted)]">Last successful send</dt><dd>{when(forward.last_ok_at)}</dd></div>
        {forward.kind === "file" && (
          <div className="col-span-2"><dt className="text-[12px] text-[var(--muted)]">Files are written to</dt><dd className="mono break-all text-[12px]">{forward.directory}</dd></div>
        )}
      </dl>
      {forward.last_error && <p role="alert" className="mt-2 break-words text-[var(--err)]">{forward.last_error}</p>}
    </section>
  );
}
