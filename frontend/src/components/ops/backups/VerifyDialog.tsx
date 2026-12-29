// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CircleAlert, CircleCheck } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, Input } from "@/components/shell";
import type { Backup, VerifyResult } from "./types";

function Line({ ok, children }: { ok: boolean; children: string }) {
  return (
    <div className="flex items-start gap-2">
      {ok ? <CircleCheck size={16} className="mt-0.5 shrink-0 text-[var(--ok)]" /> : <CircleAlert size={16} className="mt-0.5 shrink-0 text-[var(--err)]" />}
      <span>{children}</span>
    </div>
  );
}

export default function VerifyDialog({ backup, onClose, onDone }: { backup: Backup; onClose: () => void; onDone: () => void }) {
  const [passphrase, setPassphrase] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<VerifyResult | null>(null);

  async function run() {
    setBusy(true);
    try {
      setResult(await api<VerifyResult>(`/api/backups/${backup.id}/verify`, { method: "POST", body: JSON.stringify({ passphrase: passphrase || null }) }));
      onDone();
    } catch { /* the api helper already showed the failure */ }
    setBusy(false);
  }

  return (
    <Dialog title="Verify backup" width={480} onClose={onClose}
      description="Recomputes the checksum of the stored file and compares it with the manifest."
      footer={<><Button onClick={onClose}>Close</Button><Button variant="primary" loading={busy} onClick={run}>{result ? "Verify again" : "Verify"}</Button></>}>
      <div className="grid gap-3">
        {backup.encrypted && (
          <Field label="Passphrase (optional)" hint="Without it only the checksum is checked. With it the archive is also decrypted and read from end to end.">
            <Input type="password" autoComplete="off" value={passphrase} onChange={(e) => setPassphrase(e.target.value)} />
          </Field>
        )}
        {result && (
          <div className="grid gap-2 rounded border border-[var(--line)] p-3" role="status">
            <Line ok={result.checksum_ok}>{result.checksum_ok ? "The checksum matches the manifest." : "The checksum does not match the manifest."}</Line>
            {result.readable === true && <Line ok>{`The archive was read completely (${result.members} entries).`}</Line>}
            {result.readable === false && <Line ok={false}>{result.error ?? "The archive could not be read."}</Line>}
            {result.readable === null && result.checksum_ok && <Line ok>Contents not read: enter the passphrase to read inside the archive.</Line>}
            {result.readable === null && !result.checksum_ok && result.error && <p className="text-[var(--err)]">{result.error}</p>}
          </div>
        )}
      </div>
    </Dialog>
  );
}
