// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { Check, Copy } from "lucide-react";

function CopyId({ label, shown, full }: { label: string; shown: string; full: string }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const t = setTimeout(() => setCopied(false), 2000);
    return () => clearTimeout(t);
  }, [copied]);
  return (
    <span className="inline-flex items-center gap-1.5">
      <span>{label}: <span className="mono select-all">{shown}</span></span>
      <button type="button" aria-label={`Copy ${label.toLowerCase()}`} title={`Copy ${label.toLowerCase()}`}
        onClick={() => { void navigator.clipboard?.writeText(full).then(() => setCopied(true), () => {}); }}
        className="flex size-6 cursor-pointer items-center justify-center rounded text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)] focus-visible:outline-2 focus-visible:outline-[var(--focus)]">
        {copied ? <Check size={13} aria-hidden /> : <Copy size={13} aria-hidden />}
      </button>
      <span className="sr-only" role="status">{copied ? `${label} copied` : ""}</span>
    </span>
  );
}

/**
 * The ids a person can quote to support on an error page: Next's digest (matches the server log) and the trace id of the last API call that failed (first 8 characters
 * shown, the whole id copied). Plain controls only, so it also works on the crash page that has no providers. Renders nothing when there is no id.
 */
export function ErrorReference({ digest, traceId }: { digest?: string; traceId?: string | null }) {
  if (!digest && !traceId) return null;
  return (
    <span className="mt-3 flex flex-col items-center gap-0.5 text-[12px] text-[var(--faint)]">
      {digest && <CopyId label="Reference" shown={digest} full={digest} />}
      {traceId && <CopyId label="Last request" shown={traceId.slice(0, 8)} full={traceId} />}
    </span>
  );
}
