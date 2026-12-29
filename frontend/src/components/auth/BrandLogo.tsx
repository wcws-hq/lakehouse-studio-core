// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { BrandMark } from "./BrandMark";
import { useBranding } from "./useBranding";

/** The account's uploaded logo, or the built-in Lakehouse Studio mark. The name next to it (BrandWordmark) carries the text, so the image itself is decorative. */
export function BrandLogo({ size = 32 }: { size?: number }) {
  const { logoSrc } = useBranding();
  if (!logoSrc) return <BrandMark size={size} glow />;
  return (
    // eslint-disable-next-line @next/next/no-img-element -- the logo is served by the API; next/image cannot proxy it
    <img src={logoSrc} alt="" width={size} height={size} style={{ height: size, width: "auto", maxWidth: size * 3 }} className="shrink-0 rounded-md object-contain" />
  );
}

/** The product name: the first word strong, the rest muted ("Lakehouse Studio"); a single word is shown strong. */
export function BrandWordmark({ className }: { className?: string }) {
  const { product_name } = useBranding();
  const [first, ...rest] = product_name.split(" ");
  return (
    <span className={className}>
      {first}
      {rest.length > 0 && <span className="font-normal text-[var(--muted)]"> {rest.join(" ")}</span>}
    </span>
  );
}
