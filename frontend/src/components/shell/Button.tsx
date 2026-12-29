// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { forwardRef, type AnchorHTMLAttributes, type ButtonHTMLAttributes, type ReactNode } from "react";
import { Spinner } from "./Spinner";
import { cx } from "./cx";

export type ButtonVariant = "primary" | "default" | "ghost" | "danger" | "link";
export type ButtonSize = "md" | "sm";

const VARIANT: Record<ButtonVariant, string> = {
  primary: "ls-primary border-transparent",
  default: "border-[var(--control-border)] bg-[var(--surface-2)] text-[var(--text)] shadow-[inset_0_1px_0_rgba(255,255,255,0.04)] hover:border-[var(--muted)] hover:bg-[var(--surface-3)] active:bg-[var(--surface-4)] disabled:opacity-50 disabled:hover:border-[var(--control-border)] disabled:hover:bg-[var(--surface-2)]",
  ghost: "border-transparent bg-transparent text-[var(--text)] hover:bg-[var(--hover)] active:bg-[var(--selected)] disabled:opacity-50 disabled:hover:bg-transparent",
  danger: "border-[var(--err)] bg-transparent text-[var(--err)] hover:bg-[var(--err-bg)] hover:shadow-[0_0_20px_-8px_var(--err)] active:bg-[var(--err-bg)] disabled:opacity-50 disabled:hover:bg-transparent disabled:hover:shadow-none",
  link: "h-auto border-transparent bg-transparent px-0 text-[var(--link)] hover:underline disabled:opacity-50",
};
const SIZE: Record<ButtonSize, string> = { md: "h-8 px-3.5", sm: "h-6 px-2.5" };

type Common = {
  variant?: ButtonVariant;
  size?: ButtonSize;
  /** Leading icon (a lucide icon element, 16px). */
  icon?: ReactNode;
  /** Trailing icon, for example a chevron when the button opens a menu. */
  iconRight?: ReactNode;
  loading?: boolean;
};
export type ButtonProps = Common & ButtonHTMLAttributes<HTMLButtonElement> & { href?: undefined };
/** `disabled` turns the link into a disabled button, so an action the person may not take reads as unavailable (give it a `title` that says why). */
export type LinkButtonProps = Common & AnchorHTMLAttributes<HTMLAnchorElement> & { href: string; disabled?: boolean };

export function buttonClass(variant: ButtonVariant = "default", size: ButtonSize = "md", extra?: string) {
  return cx("inline-flex shrink-0 cursor-pointer items-center justify-center gap-2 whitespace-nowrap rounded border text-[13px] font-medium leading-5 disabled:cursor-not-allowed",
    SIZE[size], VARIANT[variant], extra);
}

/** Text button. Pass `href` to render a link that looks like a button. */
export const Button = forwardRef<HTMLButtonElement, ButtonProps | LinkButtonProps>(function Button(props, ref) {
  const { variant = "default", size = "md", icon, iconRight, loading, className, children, ...rest } = props;
  const content = (
    <>
      {loading ? <Spinner size={14} className="text-current" /> : icon}
      {children}
      {iconRight}
    </>
  );
  const cls = cx(buttonClass(variant, size), "[&_svg]:size-4", className);
  if ("href" in rest && rest.href !== undefined) {
    const { href, disabled, ...a } = rest as AnchorHTMLAttributes<HTMLAnchorElement> & { href: string; disabled?: boolean };
    if (disabled) return <button type="button" disabled title={a.title} aria-label={a["aria-label"]} className={cls}>{content}</button>;
    return <Link href={href} className={cls} {...a}>{content}</Link>;
  }
  const b = rest as ButtonHTMLAttributes<HTMLButtonElement>;
  return (
    <button ref={ref} type={b.type ?? "button"} {...b} disabled={b.disabled || loading} className={cls}>{content}</button>
  );
});
