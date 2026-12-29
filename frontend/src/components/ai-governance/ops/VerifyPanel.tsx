// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CheckCircle2, ScanSearch, XCircle } from "lucide-react";
import { useRef, useState } from "react";
import { api } from "@/app/lib";
import { Card } from "@/components/ops/dashboard/ui";
import { Badge, Button, Field, Input } from "@/components/shell";
import { MAX_MARKER_CHARS, MIN_MARKER_CHARS, type VerifyResult } from "./types";
import { Notice, fmtInt } from "./ui";

const MIB = 1024 * 1024;

/** Runs the verifier: no store holds plaintext rows and, with a marker, that text is found nowhere on disk. A failed run shows its reason in place. */
export default function VerifyPanel({ canManage }: { canManage: boolean }) {
  const [marker, setMarker] = useState("");
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<VerifyResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const inflight = useRef(false);
  const text = marker.trim();
  const markerOk = text === "" || (text.length >= MIN_MARKER_CHARS && text.length <= MAX_MARKER_CHARS);

  async function run() {
    if (inflight.current) return;
    inflight.current = true;
    setRunning(true);
    setError(null);
    try {
      setResult(await api<VerifyResult>("/api/ai-protection/verify", { method: "POST", quiet: true, body: JSON.stringify(text ? { marker: text } : {}) }));
    } catch (e) {
      setResult(null);
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      inflight.current = false;
      setRunning(false);
    }
  }

  const problems = result ? Object.entries(result.plaintext_rows_by_target).filter(([, n]) => n > 0) : [];
  return (
    <Card title="Verify" icon={<ScanSearch />} hue="cyan" note="Checks that nothing is stored in clear.">
      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Marker (optional)" hint={`A unique text you typed in a chat. The verifier looks for it in every store and in the raw database files. ${MIN_MARKER_CHARS} to ${MAX_MARKER_CHARS} characters.`}
            error={markerOk ? undefined : `Use ${MIN_MARKER_CHARS} to ${MAX_MARKER_CHARS} characters`} className="min-w-[280px] flex-1">
            <Input value={marker} onChange={(e) => setMarker(e.target.value)} maxLength={MAX_MARKER_CHARS} invalid={!markerOk} aria-label="Marker" placeholder="For example a made-up word" disabled={running} />
          </Field>
          <Button variant="primary" loading={running} disabled={!canManage || !markerOk || running} onClick={() => void run()}>Run verifier</Button>
        </div>
        {error && <Notice tone="warn" title="The verifier could not finish">{error}</Notice>}
        {result && (
          <div className="flex flex-col gap-2" aria-live="polite">
            <div className="flex items-center gap-2 font-medium">
              {result.ok ? <CheckCircle2 size={16} className="text-[var(--ok)]" aria-hidden /> : <XCircle size={16} className="text-[var(--err)]" aria-hidden />}
              {result.ok ? "Verified: no plaintext found" : "Not verified"}
            </div>
            {text && <p className="text-[13px] text-[var(--muted)]">Scanned {fmtInt(result.scanned_files)} files, {(result.scanned_bytes / MIB).toFixed(1)} MiB.{result.incomplete ? " The scan stopped at its time limit, so it is incomplete." : ""}</p>}
            {problems.length > 0 && (
              <div><div className="text-[13px] font-medium">Stores that still hold plaintext rows</div>
                <ul className="mt-1 flex flex-wrap gap-2">{problems.map(([n, c]) => <li key={n}><Badge tone="warn">{n}: {fmtInt(c)}</Badge></li>)}</ul>
                <p className="mt-1 text-[12px] text-[var(--muted)]">Run Migration above to seal them.</p></div>
            )}
            <div>
              <div className="text-[13px] font-medium">Marker hits ({result.marker_hits.length})</div>
              {result.marker_hits.length === 0 ? <p className="text-[13px] text-[var(--muted)]">{text ? "The marker was not found anywhere." : "No marker was checked."}</p>
                : <ul className="mono mt-1 list-disc pl-5 text-[12px]">{result.marker_hits.map((h) => <li key={h} className="break-all">{h}</li>)}</ul>}
            </div>
            {result.errors.length > 0 && (
              <div><div className="text-[13px] font-medium">Could not check</div>
                <ul className="mt-1 list-disc pl-5 text-[12px] text-[var(--err)]">{result.errors.map((e) => <li key={e} className="break-all">{e}</li>)}</ul></div>
            )}
          </div>
        )}
      </div>
    </Card>
  );
}
