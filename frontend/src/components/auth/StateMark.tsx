// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";
import { cx } from "@/components/shell/cx";

const TONE = {
  ok: "border-[var(--accent-4-line)] bg-[var(--ok-bg)] text-[var(--ok)]",
  info: "border-[var(--accent-line)] bg-[var(--accent-bg)] text-[var(--accent-text)]",
  warn: "border-[var(--accent-5-line)] bg-[var(--warn-bg)] text-[var(--warn)]",
  err: "border-[var(--accent-6-line)] bg-[var(--err-bg)] text-[var(--err)]",
} as const;

/** A round badge for a state screen (sent, expired, signed out). Without an icon it draws a success check. */
export function StateMark({ tone = "ok", icon, size = 56 }: { tone?: keyof typeof TONE; icon?: ReactNode; size?: number }) {
  return (
    <span aria-hidden style={{ width: size, height: size }} className={cx("ls-auth-check grid shrink-0 place-items-center rounded-full border", TONE[tone])}>
      {icon ?? (
        <svg className="ls-auth-tick" width={size * 0.46} height={size * 0.46} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>
      )}
    </span>
  );
}
