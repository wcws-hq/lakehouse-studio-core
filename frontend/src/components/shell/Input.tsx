// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { forwardRef, type InputHTMLAttributes, type ReactNode, type TextareaHTMLAttributes } from "react";
import { Search, X } from "lucide-react";
import { cx } from "./cx";

const FIELD = "rounded border bg-[var(--surface-2)] text-[13px] text-[var(--text)] transition-[border-color,box-shadow]";
const BORDER = (invalid?: boolean) => (invalid
  ? "border-[var(--err)] focus-within:shadow-[0_0_0_3px_var(--ring-err)]"
  : "border-[var(--control-border)] hover:border-[var(--muted)] focus-within:border-[var(--accent)] focus-within:shadow-[0_0_0_3px_var(--ring)] focus-within:hover:border-[var(--accent)]");

export type InputProps = Omit<InputHTMLAttributes<HTMLInputElement>, "size" | "prefix"> & {
  leading?: ReactNode;
  trailing?: ReactNode;
  invalid?: boolean;
  /** Class for the outer box (width and spacing). */
  wrapperClassName?: string;
};

/** Single-line text input, 32px high, with optional leading and trailing adornments. */
export const Input = forwardRef<HTMLInputElement, InputProps>(function Input({ leading, trailing, invalid, wrapperClassName, className, disabled, ...rest }, ref) {
  return (
    <span className={cx("inline-flex h-8 max-w-full items-center gap-2 px-3", FIELD, BORDER(invalid), disabled && "opacity-50", wrapperClassName)}>
      {leading && <span className="flex shrink-0 text-[var(--muted)] [&_svg]:size-4">{leading}</span>}
      <input ref={ref} disabled={disabled} {...rest} className={cx("h-full min-w-0 flex-1 bg-transparent outline-none placeholder:text-[var(--faint)]", className)} />
      {trailing && <span className="flex shrink-0 items-center text-[var(--muted)]">{trailing}</span>}
    </span>
  );
});

/** Search box: magnifier, clear button while it has text. Controlled through value/onChange. */
export function SearchInput({ value, onValueChange, placeholder = "Search", className, wrapperClassName, ...rest }:
  Omit<InputProps, "value" | "onChange" | "leading" | "trailing"> & { value: string; onValueChange: (v: string) => void }) {
  return (
    <Input {...rest} value={value} placeholder={placeholder} onChange={(e) => onValueChange(e.target.value)} className={className}
      wrapperClassName={cx("w-[260px]", wrapperClassName)} leading={<Search />}
      trailing={value ? <button type="button" aria-label="Clear search" onClick={() => onValueChange("")} className="flex rounded text-[var(--muted)] hover:text-[var(--text)]"><X size={14} /></button> : null} />
  );
}

export type TextAreaProps = TextareaHTMLAttributes<HTMLTextAreaElement> & { invalid?: boolean };

/** Multi-line input with the same border behavior as Input. */
export const TextArea = forwardRef<HTMLTextAreaElement, TextAreaProps>(function TextArea({ invalid, className, disabled, ...rest }, ref) {
  return (
    <textarea ref={ref} disabled={disabled} {...rest}
      className={cx("min-h-[64px] w-full resize-y px-3 py-[6px] outline-none placeholder:text-[var(--faint)]", FIELD,
        invalid ? "border-[var(--err)] focus:shadow-[0_0_0_3px_var(--ring-err)]" : "border-[var(--control-border)] hover:border-[var(--muted)] focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--ring)]", disabled && "opacity-50", className)} />
  );
});

/** Label, control, hint and error message stacked with the standard 4px rhythm. */
export function Field({ label, hint, error, required, children, className }: { label?: ReactNode; hint?: ReactNode; error?: ReactNode; required?: boolean; children: ReactNode; className?: string }) {
  return (
    <label className={cx("flex flex-col gap-1", className)}>
      {label && <span className="font-medium">{label}{required && <span className="ml-0.5 text-[var(--err)]">*</span>}</span>}
      {children}
      {error ? <span className="text-[12px] text-[var(--err)]">{error}</span> : hint ? <span className="text-[12px] text-[var(--muted)]">{hint}</span> : null}
    </label>
  );
}
