// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { ReactNode } from "react";
import { brandStyle, useBranding } from "./useBranding";
import { StateMark } from "./StateMark";

/**
 * Minimal full-area screen for page level failures (error, not found): the sign-in look (aurora, glass card) without the brand panel,
 * so it also works where there is no session or no auth context.
 */
export function StatusPanel({ icon, tone = "info", code, title, children, actions }: { icon: ReactNode; tone?: "ok" | "info" | "warn" | "err"; code?: string; title: string; children?: ReactNode; actions?: ReactNode }) {
  const { accent } = useBranding();
  return (
    <div className="ls-auth-scope relative isolate flex h-full min-h-0 flex-1 items-center justify-center overflow-y-auto overflow-x-hidden bg-[var(--bg)] p-4 text-[13px] sm:p-8" style={brandStyle(accent)}>
      <div className="ls-auth-aurora" aria-hidden>
        <span className="ls-auth-blob ls-auth-blob-1" />
        <span className="ls-auth-blob ls-auth-blob-2" />
        <span className="ls-auth-blob ls-auth-blob-3" />
      </div>
      <div className="ls-auth-card flex w-full max-w-[460px] flex-col items-center p-8 text-center sm:p-10">
        <StateMark tone={tone} icon={icon} />
        {code && <p className="mt-5 text-[12px] font-medium uppercase tracking-[0.12em] text-[var(--faint)]">{code}</p>}
        <h1 className={`${code ? "mt-1" : "mt-5"} text-[22px] font-semibold leading-7 tracking-[-0.02em]`}>{title}</h1>
        {children && <div className="mt-2 max-w-[360px] break-words text-[14px] leading-6 text-[var(--muted)]">{children}</div>}
        {actions && <div className="mt-7 flex w-full flex-col gap-2.5 sm:w-auto sm:flex-row">{actions}</div>}
      </div>
    </div>
  );
}
