// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef } from "react";
import { KeyRound, ShieldCheck } from "lucide-react";
import { Button } from "@/components/shell/Button";
import { Input } from "@/components/shell/Input";
import { AUTH_BUTTON, AUTH_BUTTON_QUIET, AUTH_INPUT, AUTH_TEXT_BUTTON } from "../authStyles";
import { OrDivider } from "./parts";
import type { MfaChallenge } from "./types";

export type CodeMode = "totp" | "recovery";

/** The text under the card title for this challenge. */
export function mfaSubtitle(c: MfaChallenge): string {
  const code = c.methods.includes("totp") || c.methods.includes("recovery");
  if (!code) return "Use your passkey to finish signing in.";
  return c.methods.includes("totp") ? "Enter the 6 digit code from your authenticator app." : "Enter one of your recovery codes.";
}

function TrustDevice({ checked, onChange, disabled }: { checked: boolean; onChange: (v: boolean) => void; disabled: boolean }) {
  return (
    <label className="flex min-h-10 cursor-pointer items-start gap-3 py-1">
      <input type="checkbox" name="trust-device" checked={checked} onChange={(e) => onChange(e.target.checked)} disabled={disabled} className="mt-0.5 size-4 shrink-0 cursor-pointer" />
      <span className="flex flex-col">
        <span className="font-medium leading-5">Trust this device</span>
        <span className="text-[12px] leading-5 text-[var(--muted)]">You will not be asked for a code on this browser for a while.</span>
      </span>
    </label>
  );
}

/** Step 3: the second factor. Authenticator code (submits itself at 6 digits), recovery code, or a passkey. */
export function MfaStep({ challenge, mode, onMode, code, onCode, trust, onTrust, busy, disabled, onSubmit, onPasskey }: {
  challenge: MfaChallenge;
  mode: CodeMode;
  onMode: (m: CodeMode) => void;
  code: string;
  onCode: (v: string) => void;
  trust: boolean;
  onTrust: (v: boolean) => void;
  busy: boolean;
  disabled: boolean;
  onSubmit: (code: string) => void;
  onPasskey: () => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const hasTotp = challenge.methods.includes("totp");
  const hasRecovery = challenge.methods.includes("recovery");
  const hasPasskey = challenge.methods.includes("passkey");
  const hasCode = hasTotp || hasRecovery;
  const effective: CodeMode = mode === "totp" && !hasTotp ? "recovery" : mode;
  const totp = effective === "totp";
  const ready = totp ? code.length === 6 : code.trim().length > 0;

  function change(raw: string) {
    if (!totp) { onCode(raw); return; }
    const digits = raw.replace(/\D/g, "").slice(0, 6);
    onCode(digits);
    if (digits.length === 6 && !busy && !disabled) onSubmit(digits);
  }

  function switchTo(m: CodeMode) {
    onMode(m);
    onCode("");
    requestAnimationFrame(() => input.current?.focus());
  }

  return (
    <div className="flex flex-col gap-4">
      {hasCode && (
        <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (!busy && !disabled && ready) onSubmit(code.trim()); }}>
          <div className="flex flex-col gap-1.5">
            <label htmlFor="login-code" className="font-medium">{totp ? "Authentication code" : "Recovery code"}</label>
            {totp ? (
              <Input ref={input} id="login-code" name="otp" autoFocus inputMode="numeric" pattern="[0-9]*" autoComplete="one-time-code" placeholder="000000" disabled={disabled}
                value={code} onChange={(e) => change(e.target.value)} leading={<ShieldCheck />} className="font-mono text-[18px] tracking-[0.35em]" wrapperClassName="h-12! w-full rounded-lg!" />
            ) : (
              <Input ref={input} id="login-code" name="recovery-code" autoFocus autoComplete="off" autoCapitalize="none" spellCheck={false} placeholder="Recovery code" disabled={disabled}
                value={code} onChange={(e) => change(e.target.value)} leading={<ShieldCheck />} className="font-mono" wrapperClassName={AUTH_INPUT} />
            )}
          </div>
          {challenge.canTrustDevice && effective === "totp" && <TrustDevice checked={trust} onChange={onTrust} disabled={disabled} />}
          <Button type="submit" variant="primary" loading={busy} disabled={!ready || disabled} className={AUTH_BUTTON}>{busy ? "Verifying" : "Verify"}</Button>
          {((totp && hasRecovery) || (!totp && hasTotp)) && (
            <button type="button" onClick={() => switchTo(totp ? "recovery" : "totp")} className={`${AUTH_TEXT_BUTTON} -mb-1 -ml-2 self-start`}>
              {totp ? "Use a recovery code" : "Use your authenticator app"}
            </button>
          )}
        </form>
      )}
      {hasPasskey && (
        <>
          {hasCode ? <OrDivider /> : challenge.canTrustDevice && <TrustDevice checked={trust} onChange={onTrust} disabled={disabled} />}
          <Button variant={hasCode ? "default" : "primary"} disabled={busy || disabled} onClick={onPasskey} icon={<KeyRound className={hasCode ? "text-[var(--muted)]" : undefined} />}
            className={hasCode ? AUTH_BUTTON_QUIET : AUTH_BUTTON}>Use a passkey</Button>
        </>
      )}
    </div>
  );
}
