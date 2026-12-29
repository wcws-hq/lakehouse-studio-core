// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Copy, Download } from "lucide-react";
import { Button } from "@/components/shell/Button";
import { Dialog } from "@/components/shell/Dialog";
import { copyText, toast } from "@/components/shell/toast";
import { Check } from "./ui";

/** Shows recovery codes once. It cannot be closed until the user confirms they stored them. */
export function RecoveryCodesDialog({ codes, onClose }: { codes: string[]; onClose: () => void }) {
  const [saved, setSaved] = useState(false);
  const text = codes.join("\n");

  async function copy() {
    if (!(await copyText(text, "Recovery codes"))) toast.info("Download the codes instead.", { key: "recovery-download" });
  }

  function download() {
    const header = `Lakehouse Studio recovery codes\nSaved ${new Date().toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" })}\nEach code works once. Keep this file somewhere safe and private.`;
    const url = URL.createObjectURL(new Blob([`${header}\n\n${text}\n`], { type: "text/plain" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = "lakehouse-studio-recovery-codes.txt";
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast.success("Recovery codes downloaded");
  }

  return (
    <Dialog title="Save your recovery codes" dismissOnBackdrop={false} onClose={() => { if (saved) onClose(); }}
      description="Store these now, they are shown once. Each code signs you in one time if you lose your authenticator or passkey."
      footer={<Button variant="primary" disabled={!saved} onClick={onClose}>Done</Button>}>
      <div className="flex flex-col gap-3">
        <ul className="mono grid grid-cols-2 gap-x-6 gap-y-1 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 text-[13px]">
          {codes.map((c) => <li key={c}>{c}</li>)}
        </ul>
        <div className="flex gap-2">
          <Button icon={<Copy />} onClick={copy}>Copy</Button>
          <Button icon={<Download />} onClick={download}>Download recovery codes</Button>
        </div>
        <Check checked={saved} onChange={setSaved}>I saved these recovery codes</Check>
      </div>
    </Dialog>
  );
}
