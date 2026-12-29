// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { Badge, Tooltip } from "@/components/shell";
import { useFetch } from "../shared";
import { contractHref, type CheckStatus, type ContractStatus } from "./types";

type ContractSummary = {
  id: number; version: string; status: ContractStatus; owner: string; last_status: CheckStatus | null; last_checked_at: number | null; consumers: number; expectations: number;
};

/** The table's contract summary (null when it has none) from the light by-table endpoint; `engine` is the data source when it is not the default. */
export function useContractSummary(fqn: string, engine?: string) {
  const q = useFetch<{ contract: ContractSummary | null }>(`/api/contracts/by-table?table=${encodeURIComponent(fqn)}${engine ? `&engine=${encodeURIComponent(engine)}` : ""}`);
  return { summary: q.data ? q.data.contract : undefined, error: q.error, reload: q.reload };
}

const TONE = { compatible: "ok", drift: "warn", breaking: "err" } as const;

/** Small status badge for a table header: "Contract v1.2.0 compatible", drift, breaking, not checked or none. Links to the contracts page of the table. */
export default function ContractBadge({ fqn, engine }: { fqn: string; engine?: string }) {
  const { summary } = useContractSummary(fqn, engine);
  if (summary === undefined) return null;
  const tone = summary === null ? "neutral" : summary.status === "deprecated" ? "neutral" : summary.last_status ? TONE[summary.last_status] : "info";
  const label = summary === null ? "No contract"
    : `Contract v${summary.version} ${summary.status === "deprecated" ? "deprecated" : summary.last_status ?? "not checked"}`;
  return (
    <Tooltip label={summary === null ? "Create a data contract for this table" : `Data contract, owner ${summary.owner || "not set"}`}>
      <Link href={contractHref(fqn)} className="inline-flex" aria-label={label}><Badge tone={tone} dot>{label}</Badge></Link>
    </Tooltip>
  );
}
