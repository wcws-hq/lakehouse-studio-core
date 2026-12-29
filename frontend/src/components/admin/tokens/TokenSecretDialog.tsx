// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Copy } from "lucide-react";
import { copyText } from "@/components/shell";
import { Btn, fmtTime, Modal } from "../ui";
import type { NewToken } from "./scopes";

/** Shows a new secret once. It closes only on Done, Escape or the close button, never by a stray click outside. */
export function TokenSecretDialog({ token, rotated, onClose }: { token: NewToken; rotated: boolean; onClose: () => void }) {
  return (
    <Modal title={rotated ? "Token rotated" : "Token created"} width={560} dismissOnBackdrop={false} onClose={onClose}
      footer={<Btn variant="primary" onClick={onClose}>Done</Btn>}>
      <div role="alert" className="rounded-[4px] border border-[var(--warn)] px-3 py-2 text-[13px] text-[var(--warn)]">
        Copy it now, it will not be shown again. Only a hash is stored, so a lost token cannot be recovered. Create a new one instead.
      </div>
      {rotated && <div className="text-[13px]">The old secret of <span className="mono">{token.prefix}...</span> stopped working the moment this one was issued. Update every client that used it.</div>}
      <div className="flex items-center gap-2">
        <input readOnly aria-label="New token" value={token.token} className="mono h-8 min-w-0 flex-1 rounded-[4px] border border-[var(--border)] bg-[var(--panel)] px-3 text-[13px] outline-none focus:border-[var(--accent)]"
          onFocus={(e) => e.currentTarget.select()} />
        <Btn variant="primary" autoFocus aria-label="Copy token" onClick={() => void copyText(token.token, "Token")}><Copy size={14} />Copy</Btn>
      </div>
      <div className="text-[13px] text-[var(--muted)]">
        Send it as <span className="mono">Authorization: Bearer &lt;token&gt;</span>. Expires {token.expires_at ? fmtTime(token.expires_at) : "never"}.
      </div>
    </Modal>
  );
}
