// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { Play, ScanSearch } from "lucide-react";
import { READ_ONLY_REASON, useHasPermission } from "@/components/auth/session";
import { Badge, Button, Skeleton } from "@/components/shell";
import { Card, Notice, send, useFetch, when } from "../shared";
import { qualityLink, type TableState } from "./types";

/** Compact personal data summary of one table for the catalog Quality tab: classified columns, tag state, a scan button and the page link. */
export default function TablePiiCard({ fqn }: { fqn: string }) {
  const [starting, setStarting] = useState(false);
  const canWrite = useHasPermission("catalog.write"); // a scan needs it; the server answers 403 otherwise
  const q = useFetch<TableState>(`/api/pii/table?table=${encodeURIComponent(fqn)}`);
  const running = starting || q.data?.running != null;
  const { reload } = q;
  useEffect(() => {
    if (!running) return;
    const id = setInterval(reload, 2000);
    return () => clearInterval(id);
  }, [running, reload]);

  async function scan() {
    setStarting(true);
    try { await send("POST", "/api/pii/scan", { table: fqn }); reload(); } catch { /* api() already showed the error */ } finally { setStarting(false); }
  }

  const latest = q.data?.latest ?? null;
  const classified = latest ? [...new Set(latest.suggestions.tags.map((t) => t.column))] : [];
  const tagged = latest ? latest.suggestions.tags.filter((t) => t.applied).map((t) => t.column) : [];
  const untagged = classified.filter((c) => !tagged.includes(c));

  return (
    <Card title="Sensitive data" icon={<ScanSearch />} hue="amber"
      actions={<>
        {latest && (classified.length === 0 ? <Badge tone="ok" dot>None found</Badge> : <Badge tone="warn" dot>{classified.length} column{classified.length === 1 ? "" : "s"} classified</Badge>)}
        {running && <Badge tone="info" dot>Scanning</Badge>}
        <Button size="sm" icon={<Play />} disabled={running || !canWrite} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => void scan()}>{latest ? "Rescan" : "Scan"}</Button>
        <Button size="sm" variant="link" href={qualityLink("/quality/pii", fqn)}>Open</Button>
      </>}>
      {q.error ? <Notice tone="err">{q.error}</Notice>
        : !q.data ? <Skeleton className="h-8 w-full" />
        : !latest ? <div className="text-[var(--muted)]">{q.data.last_error ? `The last scan failed: ${q.data.last_error}` : "This table was not scanned yet. A scan samples its text columns and looks for emails, phone numbers, ID numbers and names."}</div>
        : (
          <div className="flex flex-col gap-1.5">
            <div className="text-[var(--muted)]">Scan #{latest.id}, {when(latest.finished_at)}. {latest.stats_hidden ? "" : `${latest.rows_sampled ?? 0} ${latest.rows_sampled === 1 ? "row" : "rows"} sampled.`}</div>
            {classified.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                {classified.map((c) => <Badge key={c} tone={tagged.includes(c) ? "ok" : "warn"}>{c}{tagged.includes(c) ? " (tagged)" : ""}</Badge>)}
              </div>
            )}
            {classified.length > 0 && (
              <div className="text-[12px] text-[var(--muted)]">
                {untagged.length === 0 ? "All classified columns carry their suggested tags." : <>{untagged.length} column{untagged.length === 1 ? " has" : "s have"} no suggested tag yet. <Link className="text-[var(--link)] hover:underline" href={qualityLink("/quality/pii", fqn)}>Review and apply</Link>.</>}
              </div>
            )}
          </div>
        )}
    </Card>
  );
}
