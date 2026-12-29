// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { RotateCw } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Check } from "@/components/admin/ui";
import TypedConfirm from "@/components/lakebase/TypedConfirm";
import { Card } from "@/components/ops/dashboard/ui";
import { Button, toast } from "@/components/shell";
import { JobProgress, isActive } from "./MigrationPanel";
import { CONFIRM_ROTATE_DATA, CONFIRM_ROTATE_MASTER, type Job, type ProtectionStatus, type RotateDataResult, type RotateMasterResult } from "./types";
import { Notice } from "./ui";

type Rotating = "data" | "master";

/** Rotate the data key (new content uses the new version at once, older content is re-sealed in the background) or the master key (only wrapped keys change). */
export default function KeyRotationPanel({ status, job, adopt, canManage, onChanged }:
  { status: ProtectionStatus; job: Job | null; adopt: (j: Job) => void; canManage: boolean; onChanged: () => void }) {
  const [rotating, setRotating] = useState<Rotating | null>(null);
  const [retire, setRetire] = useState(false);
  // One id per opened dialog: a retried or double-submitted request returns the same rotation instead of making another.
  const [callId, setCallId] = useState("");
  const open = (what: Rotating) => { setCallId(crypto.randomUUID()); setRetire(false); setRotating(what); };
  const headers = { "idempotency-key": callId };
  const rotation = status.rotation;
  const resealing = isActive(job) && job?.kind === "reseal";

  const rotateData = async () => {
    const r = await api<RotateDataResult>("/api/ai-protection/rotate/data-key", { method: "POST", headers, body: JSON.stringify({ confirm: CONFIRM_ROTATE_DATA }) });
    adopt(r.job);
    toast.success(r.created ? `Data key v${r.version} is active. Older content is being re-sealed` : `A rotation to v${r.version} is already under way`);
    onChanged();
  };
  const rotateMaster = async () => {
    const r = await api<RotateMasterResult>("/api/ai-protection/rotate/master-key", { method: "POST", headers, body: JSON.stringify({ confirm: CONFIRM_ROTATE_MASTER, retire_old: retire }) });
    toast.success(r.already ? "The master key was just rotated, nothing changed" : `Master key rotated. ${r.rewrapped} keys re-wrapped`);
    onChanged();
  };

  return (
    <Card title="Key rotation" icon={<RotateCw />} hue="violet" note="Rotate regularly, and after anyone who could read the keys leaves.">
      <div className="flex flex-col gap-4">
        <div className="grid gap-4 md:grid-cols-2">
          <div className="flex flex-col gap-2">
            <h4 className="font-semibold">Data key</h4>
            <p className="text-[13px] text-[var(--muted)]">Creates the next version (now v{(rotation.data_key.current ?? 0) + 1}). New content uses it immediately. A background job re-seals older content, so reading and chatting keep working while it runs.</p>
            <div><Button variant="primary" icon={<RotateCw />} disabled={!canManage || resealing || rotation.data_key.in_flight} onClick={() => open("data")}>Rotate data key</Button></div>
            {rotation.data_key.in_flight && !resealing && <p className="text-[12px] text-[var(--warn)]">An earlier rotation has not finished re-sealing. Start the re-seal from Migration above.</p>}
          </div>
          <div className="flex flex-col gap-2">
            <h4 className="font-semibold">Master key</h4>
            <p className="text-[13px] text-[var(--muted)]">Rotates the key at the provider and re-wraps every data key under it. Content is not rewritten. {rotation.master.unwrapped_keys_on_older_master > 0 ? `${rotation.master.unwrapped_keys_on_older_master} keys are still wrapped under an older master key.` : "Every key is wrapped under the current master key."}</p>
            <div><Button icon={<RotateCw />} disabled={!canManage} onClick={() => open("master")}>Rotate master key</Button></div>
          </div>
        </div>
        {resealing && job && (
          <div className="flex flex-col gap-2" aria-live="polite"><h4 className="font-semibold">Re-seal progress</h4><JobProgress job={job} /></div>
        )}
      </div>
      {rotating === "data" && (
        <TypedConfirm title="Rotate data key" expected={CONFIRM_ROTATE_DATA} confirmLabel="Rotate" onClose={() => setRotating(null)} onConfirm={rotateData}>
          A new data key version is created and used for all new content. Older content is re-sealed in the background. If you have exported a recovery bundle, export a new one afterwards, because the old one lacks the new key.
        </TypedConfirm>
      )}
      {rotating === "master" && (
        <TypedConfirm title="Rotate master key" expected={CONFIRM_ROTATE_MASTER} confirmLabel="Rotate" onClose={() => setRotating(null)} onConfirm={rotateMaster}>
          <div className="flex flex-col gap-3">
            <p>The master key is rotated at the provider and every data key and the search key are re-wrapped under it in one step. Content is not rewritten.</p>
            <Check checked={retire} onChange={setRetire}>Also delete master key versions nothing uses any more (local provider only). Backups that need an old master key can then no longer be unlocked.</Check>
            {retire && <Notice tone="warn">Deleted master key versions cannot be brought back.</Notice>}
          </div>
        </TypedConfirm>
      )}
    </Card>
  );
}
