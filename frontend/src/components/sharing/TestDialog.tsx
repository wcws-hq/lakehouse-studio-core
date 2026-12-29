// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { Badge, Button, Dialog, Select, Spinner } from "@/components/shell";
import { ErrorBox } from "@/components/catalog/ui";
import { Mono } from "./parts";
import { send, type Recipient, type TestResult } from "./api";

type Target = { share: string; schema: string; name: string };
const keyOf = (t: Target) => `${t.share}.${t.schema}.${t.name}`;

/** Reads a table the way an outside client does (the delta-sharing Python client against this workspace's own endpoint) and reports what happened. */
export default function TestDialog({ recipient, onClose }: { recipient: Recipient; onClose: () => void }) {
  const [result, setResult] = useState<TestResult | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [target, setTarget] = useState<Target | null>(null);

  const run = useCallback(async (t: Target | null) => {
    setResult(null);
    setFailure(null);
    try {
      const body = t ? { share: t.share, schema_name: t.schema, table: t.name } : {};
      setResult(await send<TestResult>("POST", `/recipients/${recipient.id}/test`, body));
    } catch (e) {
      setFailure(e instanceof Error ? e.message : String(e));
    }
  }, [recipient.id]);

  useEffect(() => {
    const start = window.setTimeout(() => void run(null), 0);
    return () => window.clearTimeout(start);
  }, [run]);

  const busy = result === null && failure === null;
  return (
    <Dialog title={`Test ${recipient.name}`} width={640} onClose={onClose}
      description="Lists the tables this recipient can read and loads up to 100 rows of one, over HTTP, with the open-source delta-sharing client."
      footer={<>
        <Button icon={<RefreshCw />} disabled={busy} onClick={() => void run(target)}>Run again</Button>
        <Button variant="primary" onClick={onClose}>Close</Button>
      </>}>
      <div className="flex flex-col gap-3" aria-live="polite">
        {busy && <div className="flex items-center gap-2 py-6 text-[var(--muted)]"><Spinner size={16} />Reading through the endpoint</div>}
        {failure && <ErrorBox message={failure} />}
        {result && (
          <>
            <div className="flex items-center gap-2">
              <Badge tone={result.ok ? "ok" : "err"} dot>{result.ok ? "Passed" : "Failed"}</Badge>
              {result.ok && result.table && <span>Read <b>{result.rows}</b> row{result.rows === 1 ? "" : "s"} from <Mono>{keyOf(result.table)}</Mono> in {result.read_ms} ms</span>}
            </div>
            {!result.ok && <ErrorBox message={`${result.stage === "list" ? "Listing tables" : "Reading the table"} failed. ${result.error ?? ""}`} />}
            <div className="text-[12px] text-[var(--muted)]">Endpoint <Mono>{result.endpoint}</Mono>{result.list_ms !== undefined && <> · listing took {result.list_ms} ms</>}</div>
            {result.tables.length > 1 && (
              <div className="flex items-center gap-2">
                <span>Table</span>
                <Select aria-label="Table to read" value={keyOf(target ?? result.table ?? result.tables[0])} className="w-[320px]"
                  options={result.tables.map((t) => ({ value: keyOf(t), label: keyOf(t) }))}
                  onChange={(v) => { const t = result.tables.find((x) => keyOf(x) === v) ?? null; setTarget(t); void run(t); }} />
              </div>
            )}
            {result.tables.length > 0 && <div><div className="mb-1 font-medium">Tables this recipient can read ({result.tables.length})</div><ul className="list-disc pl-5">{result.tables.map((t) => <li key={keyOf(t)}>{keyOf(t)}</li>)}</ul></div>}
            {result.ok && result.columns.length > 0 && <div><div className="mb-1 font-medium">Columns ({result.columns.length})</div><div className="flex flex-wrap gap-1.5">{result.columns.map((c) => <Badge key={c.name}>{c.name}: {c.type}</Badge>)}</div></div>}
          </>
        )}
      </div>
    </Dialog>
  );
}
