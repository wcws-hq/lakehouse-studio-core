// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";
import { CircleAlert, CircleCheck, Info, TriangleAlert, X } from "lucide-react";
import { cx, IconButton, type BadgeTone } from "@/components/shell";

const TONE: Record<BadgeTone, string> = {
  neutral: "border-[var(--line)] bg-[var(--surface-1)] text-[var(--text)]",
  info: "border-[var(--accent-line)] bg-[var(--info-bg)]",
  ok: "border-[var(--accent-4-line)] bg-[var(--ok-bg)]",
  warn: "border-[var(--accent-5-line)] bg-[var(--warn-bg)]",
  err: "border-[var(--accent-6-line)] bg-[var(--err-bg)]",
};
const ICON: Record<BadgeTone, { icon: ReactNode; color: string }> = {
  neutral: { icon: <Info />, color: "text-[var(--muted)]" },
  info: { icon: <Info />, color: "text-[var(--accent-text)]" },
  ok: { icon: <CircleCheck />, color: "text-[var(--ok)]" },
  warn: { icon: <TriangleAlert />, color: "text-[var(--warn)]" },
  err: { icon: <CircleAlert />, color: "text-[var(--err)]" },
};

/** Inline message bar with a tone icon. Errors are announced to screen readers. */
export default function Notice({ tone = "err", children, className, onDismiss }: { tone?: BadgeTone; children: ReactNode; className?: string; onDismiss?: () => void }) {
  const i = ICON[tone];
  return (
    <div role={tone === "err" ? "alert" : "status"} className={cx("flex items-start gap-2.5 rounded-lg border px-3 py-2.5", TONE[tone], className)}>
      <span className={cx("mt-0.5 flex shrink-0 [&_svg]:size-4", i.color)} aria-hidden>{i.icon}</span>
      <div className="min-w-0 flex-1 break-words">{children}</div>
      {onDismiss && <IconButton label="Dismiss" icon={<X />} size="sm" tooltip={false} onClick={onDismiss} className="-my-0.5" />}
    </div>
  );
}
