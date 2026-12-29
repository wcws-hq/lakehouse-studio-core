// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Button, Dialog } from "@/components/shell";
import { CodeBlock, KeyValues, fmtNum } from "@/components/ml/ui";
import type { Dataset } from "./types";

type Col = { name?: string; type?: string };

const TH = "sticky top-0 border-b border-[var(--line)] bg-[var(--raised)] px-3 py-2 text-left text-[12px] font-semibold tracking-wide text-[var(--muted)]";
const TD = "border-b border-[var(--divider)] px-3 py-2";

function columnsOf(schema: unknown): Col[] {
  if (!schema || typeof schema !== "object") return [];
  const spec = (schema as { mlflow_colspec?: Col[] }).mlflow_colspec;
  return Array.isArray(spec) ? spec : [];
}

const text = (v: unknown) => (typeof v === "string" ? v : JSON.stringify(v));

/** Everything MLflow recorded for one run input: source, profile and column schema. */
export function DatasetDialog({ dataset, onClose }: { dataset: Dataset; onClose: () => void }) {
  const cols = columnsOf(dataset.schema);
  const profile = dataset.profile && typeof dataset.profile === "object" ? (dataset.profile as Record<string, unknown>) : null;
  return (
    <Dialog title={dataset.name} onClose={onClose} width={640} footer={<Button onClick={onClose}>Close</Button>}>
      <div className="space-y-4">
        <KeyValues rows={[
          ["Digest", <span key="d" className="mono text-xs">{dataset.digest}</span>],
          ["Context", dataset.context ?? "-"],
          ["Source type", dataset.source_type],
          ["Source", dataset.source ? <span key="s" className="mono break-all text-xs">{text(dataset.source)}</span> : "-"],
          ...(profile ? Object.entries(profile).map(([k, v]): [string, string] => [k.replace(/_/g, " "), typeof v === "number" ? fmtNum(v) : text(v)]) : []),
        ]} />
        {cols.length > 0 ? (
          <div className="max-h-64 overflow-auto rounded-lg border border-[var(--line)]">
            <table className="w-full border-separate border-spacing-0 text-[13px]">
              <thead><tr><th className={TH}>Column</th><th className={TH}>Type</th></tr></thead>
              <tbody>{cols.map((c, i) => <tr key={`${c.name}-${i}`} className="hover:bg-[var(--hover)]"><td className={TD}>{c.name}</td><td className={TD}>{c.type}</td></tr>)}</tbody>
            </table>
          </div>
        ) : dataset.schema ? <CodeBlock maxHeight={200}>{text(dataset.schema)}</CodeBlock> : null}
      </div>
    </Dialog>
  );
}
