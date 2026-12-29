// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { UserRound } from "lucide-react";
import { Button } from "@/components/shell/Button";
import { Input } from "@/components/shell/Input";
import { AUTH_BUTTON, AUTH_INPUT, AUTH_LINK } from "../authStyles";
import { PasswordField } from "../PasswordField";

/** Step 2: the password. The email stays visible (and readable by password managers) with a way to change it. */
export function PasswordStep({ email, password, onPassword, busy, disabled, resetByEmail, onChangeEmail, onSubmit }: {
  email: string;
  password: string;
  onPassword: (v: string) => void;
  busy: boolean;
  disabled: boolean;
  resetByEmail: boolean;
  onChangeEmail: () => void;
  onSubmit: () => void;
}) {
  return (
    <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (!busy && !disabled && password) onSubmit(); }}>
      <Input readOnly tabIndex={-1} aria-label="Email" name="username" autoComplete="username" value={email} leading={<UserRound />} className="cursor-default text-[var(--muted)]" wrapperClassName={AUTH_INPUT}
        trailing={<button type="button" onClick={onChangeEmail} className="-mr-1.5 h-8 cursor-pointer rounded-md px-2 text-[13px] text-[color:var(--link)] hover:underline">Change</button>} />
      <PasswordField label="Password" name="password" autoComplete="current-password" autoFocus value={password} onChange={onPassword} disabled={disabled} />
      <div className="-mt-1.5 text-[12px] leading-5 text-[var(--muted)]">
        {resetByEmail ? <Link href="/forgot-password" className={AUTH_LINK}>Forgot password?</Link> : "Forgot your password? Ask your administrator to reset it."}
      </div>
      <Button type="submit" variant="primary" loading={busy} disabled={!password || disabled} className={AUTH_BUTTON}>{busy ? "Signing in" : "Sign in"}</Button>
    </form>
  );
}
