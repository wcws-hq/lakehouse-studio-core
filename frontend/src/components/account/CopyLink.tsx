// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Copy } from "lucide-react";
import { Button, copyText } from "@/components/shell";

/** A one-time link in a read-only box with a Copy button. */
export default function CopyLink({ link, label = "Link", name }: { link: string; label?: string; name?: string }) {
  return (
    <div className="flex items-center gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-1.5 pl-3">
      <input readOnly value={link} aria-label={name ? `${label} for ${name}` : label} onFocus={(e) => e.currentTarget.select()}
        className="mono min-w-0 flex-1 bg-transparent text-[12px] outline-none" />
      <Button size="sm" icon={<Copy />} onClick={() => void copyText(link, label)} aria-label={name ? `Copy ${label.toLowerCase()} for ${name}` : `Copy ${label.toLowerCase()}`}>Copy</Button>
    </div>
  );
}
