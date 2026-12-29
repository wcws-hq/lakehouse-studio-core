// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { ShieldOff } from "lucide-react";
import { useIsAdmin } from "@/components/admin/ui";

/** Shown above the cells while this notebook's kernel runs without a sandbox. Administrators get the way to finish the setup. */
export function UnsandboxedNote() {
  const admin = useIsAdmin();
  return (
    <div role="status" className="mb-3 flex items-start gap-2 rounded-md border border-[var(--line)] bg-[var(--surface-2)] px-3 py-2 text-[13px] text-[var(--muted)]">
      <ShieldOff size={14} className="mt-[3px] shrink-0" aria-hidden />
      <span className="min-w-0">
        This notebook runs without a sandbox. Ask an administrator to finish the sandbox setup.
        {admin && <> <Link href="/settings/code-execution" className="text-[var(--accent-text)] underline underline-offset-2">Open code execution settings</Link></>}
      </span>
    </div>
  );
}
