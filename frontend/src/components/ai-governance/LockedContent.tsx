// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Lock } from "lucide-react";

const LOCKED_TEXT = "This content is encrypted. Only the person who created it can read it. An administrator can open it only through a documented legal access grant.";
const ERASED_TEXT = "This history was erased and cannot be read.";

/** HTTP status the API answers for content whose key was destroyed (crypto-erased). */
export const ERASED_STATUS = 410;

/** Inline stand-in for one sealed value in a table cell or list row (`label` names what is hidden). */
export function EncryptedLabel({ label = "Encrypted" }: { label?: string }) {
  return <span className="inline-flex min-w-0 items-center gap-1 text-[var(--muted)]"><Lock size={12} aria-hidden className="shrink-0" /><span className="truncate">{label}</span></span>;
}

/** Notice shown where another person's sealed AI content would be: `erased` switches to the wording for a crypto-erased item. */
export default function LockedContent({ erased = false, className = "" }: { erased?: boolean; className?: string }) {
  return (
    <div role="note" className={`flex items-start gap-2.5 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] px-3 py-2.5 text-[13px] text-[var(--muted)] ${className}`}>
      <Lock size={16} aria-hidden className="mt-0.5 shrink-0" />
      <div className="min-w-0 flex-1 break-words">{erased ? ERASED_TEXT : LOCKED_TEXT}</div>
    </div>
  );
}
