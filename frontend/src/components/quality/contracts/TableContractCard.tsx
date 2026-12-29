// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { CheckCheck, FileCheck2 } from "lucide-react";
import { READ_ONLY_REASON, useHasPermission } from "@/components/auth/session";
import { Badge, Button, Skeleton } from "@/components/shell";
import { Card, Notice, StatusBadge, send, when } from "../shared";
import { useContractSummary } from "./ContractBadge";
import { STATUS_TONE, contractHref } from "./types";

/** Compact data contract card for a table's Quality tab: status, version, owner, last check, consumers, a link to the contract and a "Check now" button. */
export default function TableContractCard({ fqn }: { fqn: string }) {
  const { summary, error, reload } = useContractSummary(fqn);
  const [busy, setBusy] = useState(false);
  const canWrite = useHasPermission("catalog.write"); // creating a contract and checking one need it; the server answers 403 otherwise
  async function checkNow(id: number) {
    setBusy(true);
    try {
      await send("POST", `/api/contracts/${id}/check`);
      reload();
    } catch { /* api() has already shown the failure */
    } finally {
      setBusy(false);
    }
  }
  return (
    <Card title="Data contract" icon={<FileCheck2 />} hue="blue"
      actions={summary ? <>
        <Badge tone="violet">v{summary.version}</Badge>
        <Badge tone={STATUS_TONE[summary.status]} dot>{summary.status}</Badge>
        {summary.last_status && <StatusBadge status={summary.last_status} />}
      </> : undefined}>
      {error ? <Notice tone="err">{error}</Notice>
        : summary === undefined ? <Skeleton className="h-4 w-48" />
        : summary === null ? (
          <div>
            <p className="text-[var(--muted)]">No contract yet. A contract records the schema, expectations and freshness this table promises, and flags changes that break its readers.</p>
            <Button className="mt-3" href={contractHref(fqn)} disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON}>Create contract</Button>
          </div>
        ) : (
          <div className="flex flex-col gap-3">
            <div className="grid grid-cols-2 gap-x-6 gap-y-1 text-[13px]">
              <span className="text-[var(--muted)]">Owner</span><span>{summary.owner || "Not set"}</span>
              <span className="text-[var(--muted)]">Last check</span><span>{when(summary.last_checked_at)}</span>
              <span className="text-[var(--muted)]">Consumers</span><span>{summary.consumers}</span>
              <span className="text-[var(--muted)]">Expectations</span><span>{summary.expectations}</span>
            </div>
            <div className="flex gap-2">
              <Button icon={<CheckCheck />} loading={busy} disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => void checkNow(summary.id)}>Check now</Button>
              <Link href={contractHref(fqn)} className="inline-flex h-8 items-center text-[var(--link)] hover:underline">Open contract</Link>
            </div>
          </div>
        )}
    </Card>
  );
}
