// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { KeyRound, TriangleAlert } from "lucide-react";
import { CopyBlock } from "@/components/admin/ui";
import { Button, Dialog, IconTile } from "@/components/shell";

/** Shown once after a webhook is created or its secret is rotated: the server keeps the secret sealed and never returns it again. */
export default function SecretDialog({ name, secret, rotated, onClose }: { name: string; secret: string; rotated: boolean; onClose: () => void }) {
  return (
    <Dialog title={rotated ? "New signing secret" : "Webhook created"} width={560} onClose={onClose} dismissOnBackdrop={false}
      footer={<Button variant="primary" onClick={onClose}>I have saved it</Button>}>
      <div className="grid gap-4">
        <div className="flex items-start gap-3">
          <IconTile icon={<KeyRound />} hue="violet" size="lg" glow />
          <p className="leading-5">
            Use this secret to verify the <span className="mono">X-Lakehouse-Signature</span> header of every request sent to <b>{name}</b>.
            {rotated && " The previous secret no longer signs new requests."}
          </p>
        </div>
        <CopyBlock text={secret} label="Copy secret" />
        <div className="flex items-start gap-2 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2.5 text-[var(--warn)]">
          <TriangleAlert size={16} className="mt-0.5 shrink-0" aria-hidden />
          <span>This is the only time the secret is shown. If you lose it, rotate the secret from the webhook&apos;s detail view.</span>
        </div>
      </div>
    </Dialog>
  );
}
