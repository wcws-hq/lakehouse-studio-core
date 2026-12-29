// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Copy, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, IconButton, copyText, toast } from "@/components/shell";
import type { Chain } from "./types";

/** Tamper evidence: whether the hash chain over the audit rows still checks out, with a button to check it again. */
export default function IntegrityPanel({ chain, onVerified }: { chain: Chain; onVerified: () => void }) {
  const [busy, setBusy] = useState(false);

  async function verify() {
    setBusy(true);
    try {
      const result = await api<Chain>("/api/ops/audit/verify", { method: "POST" });
      onVerified(); // the server keeps the result, so the page reads it back
      const bad = result.bad_count ?? 0;
      if (result.ok) toast.success(`Audit log verified: ${(result.chained ?? 0).toLocaleString()} chained entries are intact`);
      else toast.error(`${bad.toLocaleString()} audit ${bad === 1 ? "entry does" : "entries do"} not match the chain`);
    } catch {
      // the api helper already toasted the reason
    } finally {
      setBusy(false);
    }
  }

  const checked = chain.checked_at ? new Date(chain.checked_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "medium" }) : null;
  const head = chain.head_hash;
  const bad = chain.bad ?? [];
  return (
    <section aria-label="Audit log integrity" className="mb-4 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
      <div className="flex flex-wrap items-center gap-3">
        <ShieldCheck size={18} className="shrink-0 text-[var(--muted)]" aria-hidden />
        <h2 className="text-[14px] font-semibold">Integrity</h2>
        {chain.ok === true && <Badge tone="ok" dot>Chain intact</Badge>}
        {chain.ok === false && <Badge tone="err" dot>Chain broken</Badge>}
        {chain.ok === null && <Badge tone="neutral" dot>Never verified</Badge>}
        <span className="text-[var(--muted)]">{checked ? `Checked ${checked}${chain.duration_ms != null ? ` in ${chain.duration_ms} ms` : ""}` : "Run a check to confirm nothing was changed."}</span>
        <Button className="ml-auto" loading={busy} onClick={verify}>Verify now</Button>
      </div>

      {chain.chained !== undefined && (
        <dl className="mt-3 flex flex-wrap gap-x-8 gap-y-2">
          <div><dt className="text-[12px] text-[var(--muted)]">Chained entries</dt><dd className="font-medium">{chain.chained.toLocaleString()}</dd></div>
          <div><dt className="text-[12px] text-[var(--muted)]">Older entries, not covered</dt><dd className="font-medium">{(chain.legacy ?? 0).toLocaleString()}</dd></div>
          {head && (
            <div>
              <dt className="text-[12px] text-[var(--muted)]">Chain head</dt>
              <dd className="flex items-center gap-1">
                <code className="mono" title={head}>{head.slice(0, 12)}</code>
                <IconButton label="Copy chain head" size="sm" icon={<Copy />} onClick={() => void copyText(head, "Chain head")} />
              </dd>
            </div>
          )}
        </dl>
      )}

      {chain.ok === false && bad.length > 0 && (
        <div role="alert" className="mt-3 rounded border border-[var(--err)] px-3 py-2">
          <div className="mb-1 font-medium text-[var(--err)]">
            {(chain.bad_count ?? 0) > bad.length ? `First ${bad.length} of ${(chain.bad_count ?? 0).toLocaleString()} entries that do not match` : "Entries that do not match"}
          </div>
          <ul className="space-y-0.5">
            {bad.slice(0, 10).map((b) => <li key={b.id}><span className="mono">#{b.id}</span> <span className="text-[var(--muted)]">{b.reason}</span></li>)}
          </ul>
        </div>
      )}

      <p className="mt-3 max-w-3xl text-[12px] leading-5 text-[var(--muted)]">
        Every new entry carries a hash of the entry before it, so changing or removing a row later breaks the chain and Verify now points at the first row that no longer fits. Entries written before the chain existed are not covered, and someone with access to the server could rewrite the whole chain, so forwarding entries off this server is the strong protection.
      </p>
    </section>
  );
}
