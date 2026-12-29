// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { AuthAlert } from "@/components/auth/AuthAlert";
import { Field, Input, toast } from "@/components/shell";
import type { SettingsValues, SettingsView, StepCtx } from "./types";
import { CONTROL, Panel, SettingToggle, StepFooter, splitFieldErrors } from "./ui";

const KEYS = [
  "password_login", "passkey_login", "mfa_required", "password_min_length", "password_require_complexity", "password_history",
  "password_breach_check", "trusted_device_days",
] as const;
type Key = (typeof KEYS)[number];

/** Whole number inside an inclusive range, or null. */
function whole(text: string, min: number, max: number): number | null {
  if (!/^\d+$/.test(text.trim())) return null;
  const n = Number(text);
  return n >= min && n <= max ? n : null;
}

/** Step 3: which sign-in methods are allowed and how strict passwords and second factors are. */
export default function SignInStep({ view, ctx }: { view: SettingsView; ctx: StepCtx }) {
  const s = view.settings;
  const sso = view.sso.oidc.enabled || view.sso.saml.some((c) => c.enabled);
  const [passwordLogin, setPasswordLogin] = useState(s.password_login ?? true);
  const [passkeyLogin, setPasskeyLogin] = useState(s.passkey_login ?? true);
  const [mfaRequired, setMfaRequired] = useState(s.mfa_required ?? false);
  const [minLength, setMinLength] = useState(String(s.password_min_length ?? 12));
  const [complexity, setComplexity] = useState(s.password_require_complexity ?? false);
  const [history, setHistory] = useState(String(s.password_history ?? 3));
  const [breach, setBreach] = useState(s.password_breach_check ?? false);
  const [trusted, setTrusted] = useState(String(s.trusted_device_days ?? 30));
  const [shown, setShown] = useState(false);
  const [serverErrors, setServerErrors] = useState<Partial<Record<Key, string>>>({});
  const [general, setGeneral] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const minOk = whole(minLength, 8, 64);
  const historyOk = whole(history, 0, 24);
  const trustedOk = whole(trusted, 0, 90);
  const local: Partial<Record<Key, string>> = {};
  if (minOk === null) local.password_min_length = "Enter a whole number from 8 to 64";
  if (historyOk === null) local.password_history = "Enter a whole number from 0 to 24";
  if (trustedOk === null) local.trusted_device_days = "Enter a whole number from 0 to 90";
  const errors = { ...serverErrors, ...(shown ? local : {}) };
  const clear = (k: Key) => setServerErrors((e) => ({ ...e, [k]: undefined }));

  async function save() {
    if (busy) return; // the hidden submit button stays enabled, so Enter pressed twice would save twice
    setShown(true);
    if (Object.keys(local).length > 0 || minOk === null || historyOk === null || trustedOk === null) return;
    const next: SettingsValues = {
      ...s, password_login: sso ? passwordLogin : true, passkey_login: passkeyLogin, mfa_required: mfaRequired, password_min_length: minOk,
      password_require_complexity: complexity, password_history: historyOk, password_breach_check: breach, trusted_device_days: trustedOk,
    };
    const patch: Partial<SettingsValues> = {};
    for (const k of KEYS) if (next[k] !== s[k]) Object.assign(patch, { [k]: next[k] });
    setBusy(true);
    setGeneral(null);
    try {
      if (Object.keys(patch).length > 0) {
        await ctx.saveSettings(patch);
        toast.success("Sign-in methods saved");
      }
      ctx.complete("done");
    } catch (e) {
      const { fields, general: rest } = splitFieldErrors((e as Error).message, KEYS);
      setServerErrors(fields);
      setGeneral(rest ?? (Object.keys(fields).length === 0 ? (e as Error).message : null));
      setBusy(false);
    }
  }

  return (
    <form className="flex flex-col gap-6" noValidate onSubmit={(e) => { e.preventDefault(); void save(); }}>
      {general && <AuthAlert>{general}</AuthAlert>}

      <section aria-labelledby="methods-title">
        <h3 id="methods-title" className="mb-2 text-[14px] font-semibold">Methods</h3>
        <Panel>
          <SettingToggle title="Password sign-in" checked={sso ? passwordLogin : true} onChange={setPasswordLogin} disabled={!sso}
            description={sso ? "Turn this off to make everyone use single sign-on. The owner can always sign in with a password as a safety net."
              : "Always on until a single sign-on provider is enabled. Turning it off now would lock everyone out."}>
            {errors.password_login && <p role="alert" className="mt-1 text-[12px] text-[var(--err)]">{errors.password_login}</p>}
          </SettingToggle>
          <SettingToggle title="Passkey sign-in" checked={passkeyLogin} onChange={(v) => { setPasskeyLogin(v); clear("passkey_login"); }}
            description="People can sign in with a fingerprint, face or security key instead of a password, once they have added a passkey.">
            {errors.passkey_login && <p role="alert" className="mt-1 text-[12px] text-[var(--err)]">{errors.passkey_login}</p>}
          </SettingToggle>
          <SettingToggle title="Require two-step verification for everyone" checked={mfaRequired} onChange={(v) => { setMfaRequired(v); clear("mfa_required"); }}
            description="People who sign in with a password must set up an authenticator app or a passkey before they can use a workspace. You are asked to do the same in the next step.">
            {errors.mfa_required && <p role="alert" className="mt-1 text-[12px] text-[var(--err)]">{errors.mfa_required}</p>}
          </SettingToggle>
        </Panel>
      </section>

      <section aria-labelledby="policy-title">
        <h3 id="policy-title" className="mb-2 text-[14px] font-semibold">Password policy</h3>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Minimum length" error={errors.password_min_length} hint={errors.password_min_length ? undefined : "8 to 64 characters. Longer is safer."}>
            <Input type="number" inputMode="numeric" min={8} max={64} name="password-min-length" autoComplete="off" value={minLength}
              invalid={!!errors.password_min_length} onChange={(e) => { setMinLength(e.target.value); clear("password_min_length"); }} wrapperClassName={CONTROL} />
          </Field>
          <Field label="Remember previous passwords" error={errors.password_history} hint={errors.password_history ? undefined : "People cannot reuse their last N passwords. 0 turns it off."}>
            <Input type="number" inputMode="numeric" min={0} max={24} name="password-history" autoComplete="off" value={history}
              invalid={!!errors.password_history} onChange={(e) => { setHistory(e.target.value); clear("password_history"); }} wrapperClassName={CONTROL} />
          </Field>
        </div>
        <Panel className="mt-3">
          <SettingToggle title="Require a mix of characters" checked={complexity} onChange={(v) => { setComplexity(v); clear("password_require_complexity"); }}
            description="Passwords must mix character types, such as letters, numbers and symbols. Length is usually a better protection than rules." />
          <SettingToggle title="Check passwords against known breaches" checked={breach} onChange={(v) => { setBreach(v); clear("password_breach_check"); }}
            description="Refuses passwords that appear in public breach lists.">
            <p className="mt-1 text-[12px] text-[var(--muted)]">Off by default. When on, the first 5 characters of the SHA-1 hash of a new password are sent to an external breach-check service, which is how it can check without seeing the password. The server needs internet access for this.</p>
            {errors.password_breach_check && <p role="alert" className="mt-1 text-[12px] text-[var(--err)]">{errors.password_breach_check}</p>}
          </SettingToggle>
        </Panel>
      </section>

      <section aria-labelledby="trust-title">
        <h3 id="trust-title" className="mb-2 text-[14px] font-semibold">Trusted devices</h3>
        <Field label="Days to trust a device" error={errors.trusted_device_days}
          hint={errors.trusted_device_days ? undefined : "After a successful second step, people can tick Trust this device to skip it on that browser for this many days. 0 turns it off."}>
          <Input type="number" inputMode="numeric" min={0} max={90} name="trusted-device-days" autoComplete="off" value={trusted}
            invalid={!!errors.trusted_device_days} onChange={(e) => { setTrusted(e.target.value); clear("trusted_device_days"); }} wrapperClassName={`${CONTROL} sm:w-40!`} />
        </Field>
      </section>

      <button type="submit" hidden />
      <StepFooter onBack={ctx.back} onSkip={() => ctx.complete("skipped")} onNext={() => { void save(); }} nextLabel="Save and continue" busy={busy} />
    </form>
  );
}
