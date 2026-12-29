// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useId, type ReactNode } from "react";
import { BRAND_STOPS, VYX_STOPS } from "@/lib/brand";

function Tile({ size, stops, className, glow, children }: { size: number; stops: readonly string[]; className?: string; glow?: boolean; children: ReactNode }) {
  const id = useId().replace(/[^a-zA-Z0-9]/g, "");
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" aria-hidden className={className}
      style={glow ? { filter: `drop-shadow(0 0 ${Math.round(size / 3)}px ${stops[1]}99)` } : undefined}>
      <defs>
        <linearGradient id={`${id}g`} x1="2" y1="2" x2="22" y2="22" gradientUnits="userSpaceOnUse">
          {stops.map((c, i) => <stop key={c} offset={i / (stops.length - 1)} stopColor={c} />)}
        </linearGradient>
        <linearGradient id={`${id}s`} x1="12" y1="0" x2="12" y2="14" gradientUnits="userSpaceOnUse">
          <stop stopColor="#fff" stopOpacity="0.34" />
          <stop offset="1" stopColor="#fff" stopOpacity="0" />
        </linearGradient>
      </defs>
      <rect x="0.5" y="0.5" width="23" height="23" rx="6.5" fill={`url(#${id}g)`} />
      <rect x="0.5" y="0.5" width="23" height="23" rx="6.5" fill={`url(#${id}s)`} />
      <rect x="0.75" y="0.75" width="22.5" height="22.5" rx="6.25" stroke="#fff" strokeOpacity="0.22" strokeWidth="0.5" />
      {children}
    </svg>
  );
}

/** The Lakehouse Studio logo mark: a roofline over two lake waves on a cyan to violet gradient tile. */
export function BrandMark({ size = 24, className, glow }: { size?: number; className?: string; glow?: boolean }) {
  return (
    <Tile size={size} stops={BRAND_STOPS} className={className} glow={glow}>
      <g stroke="#fff" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
        <path d="M5.5 10.2 12 4.8l6.5 5.4" />
        <path d="M5 14.4q1.75-2 3.5 0t3.5 0t3.5 0t3.5 0" />
        <path d="M5 18.6q1.75-2 3.5 0t3.5 0t3.5 0t3.5 0" strokeOpacity="0.6" />
      </g>
    </Tile>
  );
}

/** The Vyx assistant mark: a V whose arms meet at a point, a node held between them, on a violet to rose tile. */
export function VyxMark({ size = 24, className, glow }: { size?: number; className?: string; glow?: boolean }) {
  return (
    <Tile size={size} stops={VYX_STOPS} className={className} glow={glow}>
      <path d="M6.5 6.5 12 18l5.5-11.5" stroke="#fff" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      <circle cx="12" cy="9.2" r="1.5" fill="#fff" />
    </Tile>
  );
}
