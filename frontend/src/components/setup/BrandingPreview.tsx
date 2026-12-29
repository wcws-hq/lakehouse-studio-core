// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { CSSProperties } from "react";
import { BrandMark } from "@/components/auth/BrandMark";
import { HEX, apiUrl, textOn } from "./ui";

export type PreviewBrand = { orgName: string; productName: string; accent: string; welcome: string; support: string; terms: string; privacy: string; logoUrl: string | null };

/** A small copy of the sign-in card header, drawn from the values being edited so changes show as you type. */
export default function BrandingPreview({ brand }: { brand: PreviewBrand }) {
  const accent = HEX.test(brand.accent) ? brand.accent : null;
  const style = (accent ? { "--brand-accent": accent } : {}) as CSSProperties; // a custom property is not part of CSSProperties
  const product = brand.productName.trim() || "Lakehouse Studio";
  return (
    <figure className="m-0" aria-label="Preview of the sign-in page">
      <figcaption className="mb-1.5 text-[12px] font-medium uppercase tracking-[0.08em] text-[var(--faint)]">Preview</figcaption>
      <div style={style} aria-hidden
        className="ls-aurora relative isolate overflow-hidden rounded-xl border border-[var(--line-strong)] bg-[var(--bg)] px-4 py-5 text-[13px]">
        <div className="ls-glass relative mx-auto w-full max-w-[300px] rounded-xl border border-[var(--line-strong)] p-4 before:pointer-events-none before:absolute before:inset-x-6 before:-top-px before:h-px before:bg-[var(--brand-accent,var(--accent))]">
          <div className="flex flex-col items-center gap-2 text-center">
            {brand.logoUrl
              /* eslint-disable-next-line @next/next/no-img-element -- a small user-supplied logo from the API origin, nothing for next/image to optimize */
              ? <img src={apiUrl(brand.logoUrl)} alt="" className="size-9 object-contain" />
              : <BrandMark size={36} glow />}
            <div className="min-w-0 max-w-full">
              <div className="truncate text-[15px] font-semibold tracking-[-0.01em]">{product}</div>
              {brand.orgName.trim() && <div className="truncate text-[12px] text-[var(--muted)]">{brand.orgName.trim()}</div>}
            </div>
            <p className="line-clamp-2 min-h-8 text-[12px] leading-4 text-[var(--muted)]">{brand.welcome.trim() || "Log in to continue."}</p>
          </div>
          <div className="mt-3 h-8 rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-2.5 text-[12px] leading-8 text-[var(--faint)]">Email</div>
          <div className="mt-2 flex h-8 items-center justify-center rounded text-[12px] font-semibold"
            style={accent ? { background: accent, color: textOn(accent) } : undefined}>
            <span className={accent ? "" : "ls-primary flex size-full items-center justify-center rounded"}>Continue with email</span>
          </div>
          {(brand.terms || brand.privacy || brand.support) && (
            <p className="mt-3 truncate text-center text-[11px] text-[var(--faint)]">
              {[brand.terms && "Terms", brand.privacy && "Privacy", brand.support && `Help: ${brand.support}`].filter(Boolean).join("  |  ")}
            </p>
          )}
        </div>
      </div>
    </figure>
  );
}
