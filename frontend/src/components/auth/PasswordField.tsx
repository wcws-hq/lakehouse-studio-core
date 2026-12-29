// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { ArrowBigUp, Eye, EyeOff } from "lucide-react";
import { api } from "@/app/lib";
import { Input } from "@/components/shell/Input";
import { cx } from "@/components/shell/cx";
import { AUTH_INPUT } from "./authStyles";

/** Answer of POST /api/auth/password/check. `ok` false means the server would refuse the password. */
export type PasswordCheck = {
  score: 0 | 1 | 2 | 3 | 4;
  label: "Very weak" | "Weak" | "Fair" | "Good" | "Strong";
  ok: boolean;
  problems: string[];
  suggestions: string[];
  min_length: number;
  breached: boolean | null;
};

const DEBOUNCE_MS = 400;

type Settled = { key: string; check: PasswordCheck | null };

/**
 * Asks the server how strong a password is, 400 ms after the last keystroke. `check` belongs to the current text (null while the answer is
 * on its way, when the field is empty, or when the call failed); `last` is the previous answer, which the meter keeps showing dimmed so it does not flicker.
 */
function usePasswordCheckState(password: string, email?: string): { check: PasswordCheck | null; last: PasswordCheck | null; pending: boolean } {
  const [settled, setSettled] = useState<Settled>({ key: "", check: null });
  const key = `${email ?? ""}\u0000${password}`;

  useEffect(() => {
    if (!password) return;
    let alive = true;
    const timer = window.setTimeout(() => {
      api<PasswordCheck>("/api/auth/password/check", { method: "POST", quiet: true, body: JSON.stringify({ password, email: email || undefined }) })
        .then((check) => { if (alive) setSettled({ key, check }); })
        .catch(() => { if (alive) setSettled({ key, check: null }); });
    }, DEBOUNCE_MS);
    return () => { alive = false; window.clearTimeout(timer); };
  }, [password, email, key]);

  if (!password) return { check: null, last: null, pending: false };
  const fresh = settled.key === key;
  return { check: fresh ? settled.check : null, last: settled.check, pending: !fresh };
}

/** Debounced server strength check for `password` (see PasswordCheck); null until the answer for the current text has arrived. */
export function usePasswordCheck(password: string, email?: string): PasswordCheck | null {
  return usePasswordCheckState(password, email).check;
}

const SEGMENTS = 5;
const SCORE_COLOR = ["var(--err)", "var(--err)", "var(--warn)", "var(--accent)", "var(--ok)"] as const;

function Meter({ password, email, onCheck }: { password: string; email?: string; onCheck?: (r: PasswordCheck | null) => void }) {
  const { check, last, pending } = usePasswordCheckState(password, email);
  const onCheckRef = useRef(onCheck);
  useEffect(() => { onCheckRef.current = onCheck; });
  useEffect(() => { onCheckRef.current?.(check); }, [check]);

  const shown = last;
  const filled = password && shown ? shown.score + 1 : 0;
  const color = shown && !shown.ok ? "var(--err)" : SCORE_COLOR[shown?.score ?? 0];
  const dim = pending && shown ? "opacity-60" : "";
  return (
    <div className="flex flex-col gap-1.5" aria-live="polite">
      <div className={cx("flex gap-1 transition-opacity", dim)} aria-hidden>
        {Array.from({ length: SEGMENTS }, (_, i) => (
          <span key={i} className="ls-auth-seg flex-1" data-on={i < filled}>
            <span className="ls-auth-seg-fill" style={{ backgroundColor: color }} />
          </span>
        ))}
      </div>
      <div className="flex min-h-4 items-center justify-between gap-3 text-[12px] leading-4">
        <span className={cx("font-medium", dim, !password && "font-normal text-[var(--muted)]")} style={password && shown ? { color } : undefined}>
          {!password ? "Password strength" : shown ? shown.label : "Checking"}
        </span>
        {check?.breached === true && <span className="text-[var(--err)]">Found in a known data breach</span>}
      </div>
      {check && (check.problems.length > 0 || check.suggestions.length > 0) && (
        <ul className="flex flex-col gap-0.5 text-[12px] leading-4">
          {check.problems.map((p) => <li key={p} className="text-[var(--err)]">{p}</li>)}
          {check.suggestions.map((s) => <li key={s} className="text-[var(--muted)]">{s}</li>)}
        </ul>
      )}
    </div>
  );
}

export type PasswordFieldProps = {
  name?: string;
  label: string;
  value: string;
  onChange(v: string): void;
  autoComplete: "new-password" | "current-password";
  autoFocus?: boolean;
  disabled?: boolean;
  /** The account's email, sent with the strength check so the server can reject a password built from it. */
  email?: string;
  /** Shows the strength meter with the server's problems and suggestions (use it where the user is choosing a password). */
  meter?: boolean;
  /** Called with the check of the current text, and with null while it is pending. */
  onCheck?(r: PasswordCheck | null): void;
  error?: string;
  hint?: ReactNode;
};

/** Password input with a show/hide toggle, a Caps Lock hint and, when `meter` is set, a 5 segment strength meter fed by the server. */
export function PasswordField({ name, label, value, onChange, autoComplete, autoFocus, disabled, email, meter, onCheck, error, hint }: PasswordFieldProps) {
  const id = useId();
  const [shown, setShown] = useState(false);
  const [caps, setCaps] = useState(false);
  const noteId = `${id}-note`;

  function watchCaps(e: KeyboardEvent<HTMLInputElement>) {
    setCaps(e.getModifierState("CapsLock"));
  }

  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={id} className="font-medium">{label}</label>
      <Input id={id} name={name ?? (autoComplete === "new-password" ? "new-password" : "password")} type={shown ? "text" : "password"} value={value} disabled={disabled}
        autoFocus={autoFocus} autoComplete={autoComplete} onChange={(e) => onChange(e.target.value)} onKeyDown={watchCaps} onKeyUp={watchCaps} onBlur={() => setCaps(false)}
        invalid={!!error} aria-invalid={!!error} aria-describedby={error || hint ? noteId : undefined} wrapperClassName={AUTH_INPUT}
        trailing={
          <span className="-mr-2 flex items-center gap-1">
            {caps && (
              <span className="flex h-6 items-center gap-1 rounded-md bg-[var(--warn-bg)] px-1.5 text-[12px] font-medium text-[var(--warn)]">
                <ArrowBigUp size={12} aria-hidden />Caps Lock
              </span>
            )}
            <button type="button" aria-label="Show password" aria-pressed={shown} onClick={() => setShown(!shown)} disabled={disabled}
              className="flex size-9 cursor-pointer items-center justify-center rounded-md text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]">
              {shown ? <EyeOff size={16} aria-hidden /> : <Eye size={16} aria-hidden />}
            </button>
          </span>
        } />
      <span className="sr-only" role="status">{caps ? "Caps Lock is on" : ""}</span>
      {error ? <p id={noteId} role="alert" className="text-[12px] text-[var(--err)]">{error}</p> : hint ? <p id={noteId} className="text-[12px] text-[var(--muted)]">{hint}</p> : null}
      {meter && <Meter password={value} email={email} onCheck={onCheck} />}
    </div>
  );
}
