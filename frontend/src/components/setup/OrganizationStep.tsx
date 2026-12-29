// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { AuthAlert } from "@/components/auth/AuthAlert";
import { Field, Input, TextArea, toast } from "@/components/shell";
import AccentPicker from "./AccentPicker";
import BrandingPreview from "./BrandingPreview";
import LogoField from "./LogoField";
import type { LogoState, SettingsValues, SettingsView, StepCtx } from "./types";
import { CONTROL, HEX, StepFooter, splitFieldErrors } from "./ui";

const KEYS = ["account_name", "brand_product_name", "brand_accent", "brand_welcome", "brand_support_contact", "brand_terms_url", "brand_privacy_url"] as const;
type Key = (typeof KEYS)[number];
type Draft = Pick<SettingsValues, Key>;

function isHttps(v: string): boolean {
  try { return new URL(v).protocol === "https:"; } catch { return false; }
}

function validate(d: Draft): Partial<Record<Key, string>> {
  const e: Partial<Record<Key, string>> = {};
  if (d.brand_product_name.length > 40) e.brand_product_name = "Use 40 characters or fewer";
  if (d.brand_accent !== "" && !HEX.test(d.brand_accent)) e.brand_accent = "Use six hex digits, like #2563eb";
  if (d.brand_welcome.length > 240) e.brand_welcome = "Use 240 characters or fewer";
  if (d.brand_support_contact.length > 200) e.brand_support_contact = "Use 200 characters or fewer";
  if (d.brand_terms_url !== "" && !isHttps(d.brand_terms_url)) e.brand_terms_url = "Enter a full link that starts with https://";
  if (d.brand_privacy_url !== "" && !isHttps(d.brand_privacy_url)) e.brand_privacy_url = "Enter a full link that starts with https://";
  return e;
}

/** Step 2: organization name, product name, accent, welcome message, legal links and logo, with a live preview. */
export default function OrganizationStep({ view, ctx }: { view: SettingsView; ctx: StepCtx }) {
  const s = view.settings;
  const [draft, setDraft] = useState<Draft>(() => ({
    account_name: s.account_name ?? "", brand_product_name: s.brand_product_name ?? "", brand_accent: s.brand_accent ?? "", brand_welcome: s.brand_welcome ?? "",
    brand_support_contact: s.brand_support_contact ?? "", brand_terms_url: s.brand_terms_url ?? "", brand_privacy_url: s.brand_privacy_url ?? "",
  }));
  const [logo, setLogo] = useState<LogoState>(view.logo);
  const [shown, setShown] = useState(false);
  const [serverErrors, setServerErrors] = useState<Partial<Record<Key, string>>>({});
  const [general, setGeneral] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const local = validate(draft);
  const errors = { ...serverErrors, ...(shown ? local : {}) };
  const set = (k: Key) => (v: string) => { setDraft((d) => ({ ...d, [k]: v })); setServerErrors((e) => ({ ...e, [k]: undefined })); };

  async function save() {
    if (busy) return; // the hidden submit button stays enabled, so Enter pressed twice would save twice
    setShown(true);
    if (Object.keys(local).length > 0) return;
    const patch: Partial<SettingsValues> = {};
    for (const k of KEYS) {
      const next = k === "brand_accent" ? draft[k].toLowerCase() : draft[k].trim();
      if (next !== (s[k] ?? "")) patch[k] = next;
    }
    setBusy(true);
    setGeneral(null);
    try {
      if (Object.keys(patch).length > 0) {
        await ctx.saveSettings(patch);
        await ctx.refreshBranding();
        toast.success("Organization saved");
      }
      ctx.complete("done");
    } catch (e) {
      const { fields, general: rest } = splitFieldErrors((e as Error).message, KEYS);
      setServerErrors(fields);
      setGeneral(rest ?? (Object.keys(fields).length === 0 ? (e as Error).message : null));
      setBusy(false);
    }
  }

  async function logoChanged(next: LogoState) {
    setLogo(next);
    await ctx.reloadSettings();
    await ctx.refreshBranding();
  }

  return (
    <form className="flex flex-col gap-5" noValidate onSubmit={(e) => { e.preventDefault(); void save(); }}>
      <BrandingPreview brand={{
        orgName: draft.account_name, productName: draft.brand_product_name, accent: draft.brand_accent, welcome: draft.brand_welcome,
        support: draft.brand_support_contact.trim(), terms: draft.brand_terms_url.trim(), privacy: draft.brand_privacy_url.trim(), logoUrl: logo.set ? logo.url : null,
      }} />
      {general && <AuthAlert>{general}</AuthAlert>}
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Organization name" hint="Shown in invitations and the account console.">
          <Input autoFocus name="organization" autoComplete="organization" maxLength={120} placeholder="Acme Inc." value={draft.account_name}
            onChange={(e) => set("account_name")(e.target.value)} wrapperClassName={CONTROL} />
        </Field>
        <Field label="Product name" error={errors.brand_product_name} hint={errors.brand_product_name ? undefined : "Leave empty to keep Lakehouse Studio."}>
          <Input name="product-name" autoComplete="off" maxLength={40} placeholder="Lakehouse Studio" value={draft.brand_product_name}
            invalid={!!errors.brand_product_name} onChange={(e) => set("brand_product_name")(e.target.value)} wrapperClassName={CONTROL} />
        </Field>
      </div>
      <AccentPicker value={draft.brand_accent} onChange={set("brand_accent")} error={errors.brand_accent} />
      <LogoField logo={logo} onChange={(next) => { void logoChanged(next); }} />
      <Field label="Welcome message" error={errors.brand_welcome} hint={errors.brand_welcome ? undefined : `Shown under the product name on the sign-in page. ${draft.brand_welcome.length}/240`}>
        <TextArea name="welcome" rows={2} maxLength={240} placeholder="Sign in with your work account." value={draft.brand_welcome}
          invalid={!!errors.brand_welcome} onChange={(e) => set("brand_welcome")(e.target.value)} />
      </Field>
      <Field label="Support contact" error={errors.brand_support_contact} hint={errors.brand_support_contact ? undefined : "An email address or a short instruction. Shown to people who cannot sign in."}>
        <Input name="support-contact" autoComplete="off" maxLength={200} placeholder="it-help@example.com" value={draft.brand_support_contact}
          invalid={!!errors.brand_support_contact} onChange={(e) => set("brand_support_contact")(e.target.value)} wrapperClassName={CONTROL} />
      </Field>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Terms of service link" error={errors.brand_terms_url}>
          <Input type="url" name="terms-url" autoComplete="off" placeholder="https://example.com/terms" value={draft.brand_terms_url}
            invalid={!!errors.brand_terms_url} onChange={(e) => set("brand_terms_url")(e.target.value)} wrapperClassName={CONTROL} />
        </Field>
        <Field label="Privacy policy link" error={errors.brand_privacy_url}>
          <Input type="url" name="privacy-url" autoComplete="off" placeholder="https://example.com/privacy" value={draft.brand_privacy_url}
            invalid={!!errors.brand_privacy_url} onChange={(e) => set("brand_privacy_url")(e.target.value)} wrapperClassName={CONTROL} />
        </Field>
      </div>
      <button type="submit" hidden />
      <StepFooter onBack={ctx.back} onSkip={() => ctx.complete("skipped")} onNext={() => { void save(); }} nextLabel="Save and continue" busy={busy} />
    </form>
  );
}
