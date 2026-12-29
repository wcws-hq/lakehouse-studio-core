// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ImageUp, Trash2 } from "lucide-react";
import { useRef, useState } from "react";
import { API, api } from "@/app/lib";
import { BrandMark } from "@/components/auth/BrandMark";
import { Button, Input, TextArea, cx, toast } from "@/components/shell";
import { FormRow, SaveBar, useCardDraft, type SavePatch } from "./SettingsCardForm";
import type { AccountLogo, AccountSettings } from "./SettingsTypes";

const KEYS = ["account_name", "brand_product_name", "brand_accent", "brand_welcome", "brand_support_contact", "brand_terms_url", "brand_privacy_url"] as const;
const DEFAULT_PRODUCT = "Lakehouse Studio";
const HEX = /^#[0-9a-f]{6}$/i;
const LOGO_TYPES = ["image/png", "image/jpeg", "image/webp"];
const LOGO_MAX = 1024 * 1024;

/** Preset accents offered as swatches; any "#rrggbb" can be typed instead. */
const SWATCHES = ["#2563eb", "#7c3aed", "#0891b2", "#059669", "#d97706", "#e11d48", "#475569"];

function Swatch({ color, active, onPick }: { color: string; active: boolean; onPick: () => void }) {
  return (
    <button type="button" aria-label={`Use ${color}`} aria-pressed={active} onClick={onPick}
      className={cx("size-6 cursor-pointer rounded-full outline-none focus-visible:shadow-[0_0_0_3px_var(--ring)]", active && "ring-2 ring-[var(--text)] ring-offset-2 ring-offset-[var(--panel)]")}
      style={{ background: color }} />
  );
}

function Preview({ logoSrc, product, accent, welcome }: { logoSrc: string | null; product: string; accent: string; welcome: string }) {
  const valid = HEX.test(accent);
  return (
    <div aria-label="Sign-in preview" role="img" className="overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)]">
      <div className="h-1" style={{ background: valid ? accent : "var(--accent)" }} />
      <div className="flex flex-col items-center gap-3 px-6 py-6 text-center">
        <span className="flex h-10 items-center">
          {/* eslint-disable-next-line @next/next/no-img-element -- the logo is a user upload served by the API, so next/image cannot optimise it */}
          {logoSrc ? <img src={logoSrc} alt="" className="max-h-10 max-w-[160px] object-contain" /> : <BrandMark size={36} />}
        </span>
        <div className="text-[16px] font-semibold tracking-tight">Sign in to {product || DEFAULT_PRODUCT}</div>
        {welcome && <div className="max-w-[320px] text-[13px] text-[var(--muted)]">{welcome}</div>}
        <span className="mt-1 inline-flex h-8 w-full max-w-[240px] items-center justify-center rounded text-[13px] font-medium text-white" style={{ background: valid ? accent : "var(--accent)" }}>Continue</span>
      </div>
    </div>
  );
}

function LogoControl({ logo, onChanged }: { logo: AccountLogo; onChanged: () => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function upload(file: File | undefined) {
    if (!file) return;
    if (!LOGO_TYPES.includes(file.type)) { setError("Use a PNG, JPEG or WebP image."); return; }
    if (file.size > LOGO_MAX) { setError("The image is larger than 1 MiB. Use a smaller file."); return; }
    setBusy(true);
    setError(null);
    try {
      const body = new FormData();
      body.append("file", file);
      const res = await fetch(`${API}/api/account/branding/logo`, { method: "PUT", body, credentials: "include" });
      if (!res.ok) {
        const j = (await res.json().catch(() => null)) as { detail?: unknown } | null;
        throw new Error(typeof j?.detail === "string" ? j.detail : "The logo could not be uploaded.");
      }
      toast.success("Logo saved");
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    setBusy(true);
    setError(null);
    try { await api("/api/account/branding/logo", { method: "DELETE", quiet: true }); toast.success("Logo removed"); onChanged(); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }

  return (
    <div className="flex flex-wrap items-center gap-3">
      <span className="flex size-16 items-center justify-center overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-2)]">
        {/* eslint-disable-next-line @next/next/no-img-element -- user upload served by the API */}
        {logo.set && logo.url ? <img src={`${API}${logo.url}`} alt="Current logo" className="max-h-full max-w-full object-contain" /> : <BrandMark size={32} />}
      </span>
      <input ref={input} type="file" accept={LOGO_TYPES.join(",")} className="sr-only" tabIndex={-1} aria-label="Upload a logo" onChange={(e) => { void upload(e.target.files?.[0]); e.target.value = ""; }} />
      <Button icon={<ImageUp />} loading={busy} onClick={() => input.current?.click()}>{logo.set ? "Replace logo" : "Upload logo"}</Button>
      {logo.set && <Button variant="danger" icon={<Trash2 />} disabled={busy} onClick={() => void remove()}>Remove</Button>}
      {error && <div role="alert" className="basis-full text-[13px] text-[var(--err)]">{error}</div>}
    </div>
  );
}

/** Name, accent, welcome text, links and logo shown on the sign-in pages, with a live preview. */
export function BrandingCard({ settings, logo, save, onLogoChanged }: { settings: AccountSettings; logo: AccountLogo; save: SavePatch; onLogoChanged: () => void }) {
  const f = useCardDraft<(typeof KEYS)[number]>(settings, [...KEYS], save, "Branding saved");
  const d = f.draft;
  const accentBad = d.brand_accent !== "" && !HEX.test(d.brand_accent);
  return (
    <div className="grid gap-x-8 lg:grid-cols-[minmax(0,1fr)_300px]">
      <div className="min-w-0">
        <FormRow label="Organization name" htmlFor="br-org" hint="Shown at the top of the account console and in emails.">
          <Input id="br-org" name="organization" autoComplete="organization" value={d.account_name} onChange={(e) => f.set("account_name", e.target.value)} wrapperClassName="w-full max-w-[360px]" />
        </FormRow>
        <FormRow label="Product name" htmlFor="br-product" hint={`Up to 40 characters. Leave empty for ${DEFAULT_PRODUCT}.`}>
          <Input id="br-product" maxLength={40} placeholder={DEFAULT_PRODUCT} value={d.brand_product_name} onChange={(e) => f.set("brand_product_name", e.target.value)} wrapperClassName="w-full max-w-[360px]" />
        </FormRow>
        <FormRow label="Accent color" htmlFor="br-accent" hint={accentBad ? <span className="text-[var(--err)]">Use six hex digits, for example #2563eb.</span> : "Colors the sign-in pages. Leave empty for the built-in gradient."}>
          <div className="flex flex-wrap items-center gap-2">
            {SWATCHES.map((c) => <Swatch key={c} color={c} active={d.brand_accent.toLowerCase() === c} onPick={() => f.set("brand_accent", c)} />)}
            <Input id="br-accent" aria-label="Accent color hex" maxLength={7} placeholder="#2563eb" value={d.brand_accent} invalid={accentBad} onChange={(e) => f.set("brand_accent", e.target.value.trim())} wrapperClassName="w-28" className="mono" />
            {d.brand_accent && <Button size="sm" variant="ghost" onClick={() => f.set("brand_accent", "")}>Clear</Button>}
          </div>
        </FormRow>
        <FormRow label="Welcome message" htmlFor="br-welcome" hint={`${d.brand_welcome.length} of 240 characters. Shown under the sign-in title.`}>
          <TextArea id="br-welcome" maxLength={240} rows={2} value={d.brand_welcome} onChange={(e) => f.set("brand_welcome", e.target.value)} />
        </FormRow>
        <FormRow label="Support contact" htmlFor="br-support" hint="An email address or a short instruction. Shown on the sign-in help links and the no-access page.">
          <Input id="br-support" maxLength={200} value={d.brand_support_contact} onChange={(e) => f.set("brand_support_contact", e.target.value)} wrapperClassName="w-full max-w-[420px]" />
        </FormRow>
        <FormRow label="Terms of use URL" htmlFor="br-terms" hint="An https address, or empty.">
          <Input id="br-terms" type="url" inputMode="url" placeholder="https://example.com/terms" value={d.brand_terms_url} onChange={(e) => f.set("brand_terms_url", e.target.value.trim())} wrapperClassName="w-full max-w-[420px]" />
        </FormRow>
        <FormRow label="Privacy policy URL" htmlFor="br-privacy" hint="An https address, or empty.">
          <Input id="br-privacy" type="url" inputMode="url" placeholder="https://example.com/privacy" value={d.brand_privacy_url} onChange={(e) => f.set("brand_privacy_url", e.target.value.trim())} wrapperClassName="w-full max-w-[420px]" />
        </FormRow>
        <FormRow label="Logo" hint="PNG, JPEG or WebP up to 1 MiB. It is resized to 512 pixels at most. A change applies at once and does not need Save.">
          <LogoControl logo={logo} onChanged={onLogoChanged} />
        </FormRow>
        <SaveBar dirty={f.dirty} busy={f.busy} error={f.error} onSave={() => void f.submit()} onReset={f.reset} />
      </div>
      <div className="py-4 lg:sticky lg:top-4 lg:self-start">
        <div className="mb-2 text-[12px] font-semibold uppercase tracking-[0.08em] text-[var(--faint)]">Preview</div>
        <Preview logoSrc={logo.set && logo.url ? `${API}${logo.url}` : null} product={d.brand_product_name} accent={d.brand_accent} welcome={d.brand_welcome} />
      </div>
    </div>
  );
}
