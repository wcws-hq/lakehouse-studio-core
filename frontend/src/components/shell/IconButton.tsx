// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import { Tooltip } from "./Tooltip";
import { cx } from "./cx";

export type IconButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  /** Accessible name and tooltip text. */
  label: string;
  /** A lucide icon element. */
  icon: ReactNode;
  size?: "md" | "sm";
  /** Pressed/open state: shows the selected fill. */
  active?: boolean;
  tooltip?: boolean;
};

/** Square icon-only button (32px, or 24px when small) with the muted icon color and a hover fill. */
export const IconButton = forwardRef<HTMLButtonElement, IconButtonProps>(function IconButton({ label, icon, size = "md", active, tooltip = true, className, ...rest }, ref) {
  const btn = (
    <button ref={ref} type="button" aria-label={label} aria-pressed={active} {...rest}
      className={cx("inline-flex shrink-0 cursor-pointer items-center justify-center rounded text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)] active:bg-[var(--selected)] disabled:cursor-not-allowed disabled:opacity-45 [&_svg]:size-4",
        size === "md" ? "size-8" : "size-6", active && "bg-[var(--nav-active)] text-[var(--accent-text)]", className)}>
      {icon}
    </button>
  );
  return tooltip ? <Tooltip label={label}>{btn}</Tooltip> : btn;
});
