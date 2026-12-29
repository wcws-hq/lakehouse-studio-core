// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useId } from "react";

/** The Forewarden mark: a shield with a beam of light standing in it, on a tile in the theme's own accent hues. Decorative: the wordmark carries the name. */
function ForewardenMark({ size }: { size: number }) {
  const id = useId().replace(/[^a-zA-Z0-9]/g, "");
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden>
      <defs>
        <linearGradient id={`${id}g`} x1="2" y1="2" x2="22" y2="22" gradientUnits="userSpaceOnUse">
          <stop offset="0" style={{ stopColor: "var(--accent-3)" }} />
          <stop offset="0.55" style={{ stopColor: "var(--accent)" }} />
          <stop offset="1" style={{ stopColor: "var(--accent-2)" }} />
        </linearGradient>
        <linearGradient id={`${id}s`} x1="12" y1="0" x2="12" y2="14" gradientUnits="userSpaceOnUse">
          <stop stopColor="#fff" stopOpacity="0.3" />
          <stop offset="1" stopColor="#fff" stopOpacity="0" />
        </linearGradient>
      </defs>
      <rect x="0.5" y="0.5" width="23" height="23" rx="6.5" fill={`url(#${id}g)`} />
      <rect x="0.5" y="0.5" width="23" height="23" rx="6.5" fill={`url(#${id}s)`} />
      <rect x="0.75" y="0.75" width="22.5" height="22.5" rx="6.25" stroke="#fff" strokeOpacity="0.22" strokeWidth="0.5" />
      <g stroke="var(--accent-fg)" strokeLinecap="round" strokeLinejoin="round">
        <path d="M12 4.6 18.2 7v4.9c0 3.6-2.5 6.1-6.2 7.5-3.7-1.4-6.2-3.9-6.2-7.5V7z" strokeWidth="1.7" />
        <path d="M12 8.4v5.6" strokeWidth="1.7" />
      </g>
      <circle cx="12" cy="16.1" r="1" fill="var(--accent-fg)" />
    </svg>
  );
}

/** Mark and the name "Forewarden", the product name small beside it when `product` is set. */
export function ForewardenWordmark({ size = 28, product = false }: { size?: number; product?: boolean }) {
  return (
    <span className="inline-flex items-center gap-2.5">
      <ForewardenMark size={size} />
      <span className="text-[17px] font-semibold leading-none tracking-[-0.03em] text-[var(--text)]">Forewarden</span>
      {product && <span className="hidden text-[13px] leading-none text-[var(--muted)] lg:inline">Lakehouse Studio</span>}
    </span>
  );
}
