// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { RefreshCw, Users, Waypoints } from "lucide-react";
import { Badge, Button, EmptyState, Table, type Column } from "@/components/shell";
import { Card, send } from "../shared";
import type { Consumer, Contract, ManualConsumer } from "./types";

/** Who reads the table: assets found by walking the lineage graph downstream, plus the readers the owner listed by hand. */
export default function ConsumersPanel({ contract, onChanged }: { contract: Contract; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  async function refresh() {
    setBusy(true);
    try {
      await send<{ consumers: Consumer[] }>("POST", `/api/contracts/${contract.id}/consumers/refresh`);
      onChanged();
    } catch { /* api() has already shown the failure */
    } finally {
      setBusy(false);
    }
  }
  const auto: Column<Consumer>[] = [
    { key: "name", header: "Name", cell: (c) => <Link href={c.href} className="text-[var(--link)] hover:underline">{c.name}</Link> },
    { key: "kind", header: "Kind", width: "130px", cell: (c) => <Badge>{c.kind}</Badge> },
    { key: "owner", header: "Owner", width: "160px", cell: (c) => c.owner ?? <span className="text-[var(--muted)]">-</span> },
    { key: "distance", header: "Distance", width: "100px", cell: (c) => (c.distance === 1 ? "Direct" : `${c.distance} steps`) },
    { key: "via", header: "Through", width: "160px", cell: (c) => <span className="text-[var(--muted)]">{c.via.join(", ")}</span> },
  ];
  const manual: Column<ManualConsumer>[] = [
    { key: "name", header: "Name", cell: (c) => c.name },
    { key: "contact", header: "Contact", width: "240px", cell: (c) => c.contact || <span className="text-[var(--muted)]">-</span> },
    { key: "note", header: "Note", cell: (c) => c.note || <span className="text-[var(--muted)]">-</span> },
  ];
  return (
    <div className="flex flex-col gap-4">
      <Card title="Found in lineage" hint="Assets that read this table, found by walking the lineage graph downstream." icon={<Waypoints />} hue="cyan" flush
        actions={<>
          <Link href={`/lineage?node=${encodeURIComponent(contract.table)}`} className="text-[var(--link)] hover:underline">Open in lineage</Link>
          <Button size="sm" icon={<RefreshCw />} loading={busy} onClick={() => void refresh()}>Refresh from lineage</Button>
        </>}>
        <Table columns={auto} rows={contract.consumers} rowKey={(c) => c.id}
          empty={<EmptyState compact art="data" title="Nothing reads this table yet" description="Views, dbt models, queries, notebooks and dashboards that read it appear here." />} />
      </Card>
      <Card title="Added by the owner" hint="Readers that lineage cannot see." icon={<Users />} hue="violet" flush>
        <Table columns={manual} rows={contract.consumers_manual} rowKey={(c, i) => `${c.name}:${i}`}
          empty={<EmptyState compact art="folder" title="No other consumers listed" description="Edit the contract to add readers lineage cannot see." />} />
      </Card>
    </div>
  );
}
