// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { Copy, Play } from "lucide-react";
import { API } from "@/app/lib";
import { READ_ONLY_REASON, useHasPermission } from "@/components/auth/session";
import { Badge, Button, Select, copyText } from "@/components/shell";
import { send } from "../shared";
import ComparePanel from "./ComparePanel";
import type { CiResponse } from "./types";

const FAIL_ON = [
  { value: "breaking", label: "Fail on breaking changes" },
  { value: "drift", label: "Fail on drift or breaking" },
  { value: "any", label: "Fail on any difference" },
];

/** Run the contract check from the browser and copy the command that does the same in a CI pipeline. `tables` limits it to those tables (all active contracts when empty). */
export default function CiPanel({ tables }: { tables?: string[] }) {
  const [failOn, setFailOn] = useState("breaking");
  const canWrite = useHasPermission("catalog.write"); // the check runs with the write gate of the contracts API; the server answers 403 otherwise
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<CiResponse | null>(null);
  const scope = tables && tables.length ? tables : undefined;
  const payload = JSON.stringify({ fail_on: failOn, ...(scope ? { tables: scope } : {}) });
  const snippet = [
    "# Exit code 1 when a contract is broken. Create the token in Settings > Developer > Access tokens (an Editor account).",
    "# Add -H 'X-Lakehouse-Env: <environment slug>' to check another environment.",
    `resp=$(curl -sS -X POST "${API}/api/contracts/check" \\`,
    '  -H "Authorization: Bearer $LAKEHOUSE_TOKEN" \\',
    '  -H "Content-Type: application/json" \\',
    `  -d '${payload}')`,
    'echo "$resp" | jq -r .text',
    'exit "$(echo "$resp" | jq -r .exit_code)"',
  ].join("\n");

  async function run() {
    setBusy(true);
    try {
      setResult(await send<CiResponse>("POST", "/api/contracts/check", { fail_on: failOn, ...(scope ? { tables: scope } : {}) }));
    } catch { /* api() has already shown the failure */
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-3">
      <p className="text-[var(--muted)]">
        Checks {scope ? "this contract" : "every active contract"} against its table and answers with an exit code, so a pipeline can stop before it ships a change that breaks readers.
        Token setup: <Link href="/settings/user/developer/access-tokens" className="text-[var(--link)] hover:underline">access tokens</Link>.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Select aria-label="Failure threshold" className="w-[260px]" value={failOn} options={FAIL_ON} onChange={setFailOn} />
        <Button variant="primary" icon={<Play />} loading={busy} disabled={!canWrite} title={canWrite ? undefined : READ_ONLY_REASON} onClick={() => void run()}>Run check now</Button>
        <Button icon={<Copy />} onClick={() => void copyText(snippet, "CI command")}>Copy command</Button>
      </div>
      <pre className="mono overflow-x-auto rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-3 text-[12px] leading-5">{snippet}</pre>
      {result && (
        <div className="flex flex-col gap-3" data-testid="ci-result">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone={result.ok ? "ok" : "err"}>{result.ok ? "ok: exit code 0" : "failed: exit code 1"}</Badge>
            <span className="text-[var(--muted)]">{result.summary.contracts} checked, {result.summary.compatible} compatible, {result.summary.drift} drift, {result.summary.breaking} breaking</span>
          </div>
          <pre className="mono overflow-x-auto rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-3 text-[12px] leading-5">{result.text}</pre>
          {result.results.length === 1 && <ComparePanel report={result.results[0]} />}
        </div>
      )}
    </div>
  );
}
