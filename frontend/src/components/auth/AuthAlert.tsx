// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";
import { CircleAlert, CircleCheck, Info } from "lucide-react";
import { cx } from "@/components/shell/cx";

const TONE = {
  error: { box: "border-[var(--accent-6-line)] bg-[var(--err-bg)]", icon: "text-[var(--err)]", Icon: CircleAlert },
  info: { box: "border-[var(--accent-line)] bg-[var(--accent-bg)]", icon: "text-[var(--accent-text)]", Icon: Info },
  success: { box: "border-[var(--accent-4-line)] bg-[var(--ok-bg)]", icon: "text-[var(--ok)]", Icon: CircleCheck },
} as const;

/** A message above a form. Errors are announced at once (role alert); info and success politely. */
export function AuthAlert({ children, tone = "error", className }: { children: ReactNode; tone?: "error" | "info" | "success"; className?: string }) {
  const { box, icon, Icon } = TONE[tone];
  return (
    <div role={tone === "error" ? "alert" : "status"} aria-live={tone === "error" ? "assertive" : "polite"}
      className={cx("ls-auth-step flex items-start gap-2.5 rounded-lg border px-3 py-2.5 text-[13px] leading-5 text-[var(--text)]", box, className)}>
      <Icon size={16} className={cx("mt-0.5 shrink-0", icon)} aria-hidden />
      <div className="min-w-0 break-words">{children}</div>
    </div>
  );
}
