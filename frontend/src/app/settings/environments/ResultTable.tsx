// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { ClipboardCheck, History } from "lucide-react";
import { Button, Table, type Column } from "@/components/shell";
import type { ApplyResponse, KindInfo } from "@/components/env/types";
import { Panel } from "./Panel";
import { countsText, ResultBadge, RunBadge } from "./promotionUi";

type Row = ApplyResponse["results"][number];

/** Outcome of an apply or dry run, item by item. */
export function ResultTable({ result, kinds, onHistory }: { result: ApplyResponse; kinds: KindInfo[]; onHistory: () => void }) {
  const kindLabel = (id: string) => kinds.find((k) => k.id === id)?.label ?? id;
  const columns: Column<Row>[] = [
    { key: "kind", header: "Kind", width: "20%", cell: (r) => kindLabel(r.kind) },
    { key: "name", header: "Name", width: "30%", cell: (r) => <span title={r.name}>{r.name}</span> },
    { key: "result", header: "Result", width: "110px", cell: (r) => <ResultBadge status={r.status} /> },
    { key: "error", header: "Error", cell: (r) => <span className="text-[var(--err)]" title={r.error ?? undefined}>{r.error}</span> },
  ];
  return (
    <Panel title="Result" icon={<ClipboardCheck />} hue="emerald" bodyClassName="px-0! pb-0!"
      action={<span className="flex items-center gap-3"><RunBadge status={result.status} />{result.rollback_available && <Button size="sm" variant="ghost" icon={<History />} onClick={onHistory}>Can be rolled back from History</Button>}</span>}
      description={countsText(result.counts)}>
      <Table columns={columns} rows={result.results} rowKey={(r) => `${r.kind}\u0000${r.name}`} />
    </Panel>
  );
}
