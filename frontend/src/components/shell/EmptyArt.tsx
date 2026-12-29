// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useId } from "react";

export type EmptyArtKind = "list" | "data" | "search" | "chart" | "folder";

const stop = (name: string) => ({ stopColor: `var(--${name})` });

/** Four-point sparkle centered on 0,0. */
const SPARK = "M0 -5C0.6 -1.6 1.6 -0.6 5 0C1.6 0.6 0.6 1.6 0 5C-0.6 1.6 -1.6 0.6 -5 0C-1.6 -0.6 -0.6 -1.6 0 -5Z";

/**
 * Inline illustrations for empty states. Drawn with the design tokens only, so they follow the active theme.
 * 96x96 viewBox; `kind` picks the subject (list rows, database, magnifier, bar chart, folder).
 */
export function EmptyArt({ kind = "list", size = 64, className }: { kind?: EmptyArtKind; size?: number; className?: string }) {
  const id = useId().replace(/[^a-zA-Z0-9]/g, "");
  const brand = `${id}b`;
  const warm = `${id}w`;
  const aura = `${id}a`;
  return (
    <svg width={size} height={size} viewBox="0 0 96 96" fill="none" aria-hidden className={className}>
      <defs>
        <radialGradient id={aura} cx="50%" cy="52%" r="50%">
          <stop offset="0" style={stop("accent")} stopOpacity="0.26" />
          <stop offset="1" style={stop("accent")} stopOpacity="0" />
        </radialGradient>
        <linearGradient id={brand} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" style={stop("accent-3")} />
          <stop offset="0.5" style={stop("accent")} />
          <stop offset="1" style={stop("accent-2")} />
        </linearGradient>
        <linearGradient id={warm} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" style={stop("accent-5")} />
          <stop offset="1" style={stop("accent-6")} />
        </linearGradient>
      </defs>
      <circle cx="48" cy="50" r="46" fill={`url(#${aura})`} />
      <ellipse cx="48" cy="86" rx="26" ry="3.5" fill="var(--line)" />
      {kind === "list" && (
        <>
          <rect x="13.5" y="17.5" width="69" height="57" rx="10.5" fill="var(--surface-3)" stroke="var(--line-strong)" />
          {["accent", "accent-2", "accent-3"].map((c, i) => (
            <g key={c}>
              <circle cx="28" cy={34 + i * 15} r="5" fill={`var(--${c})`} />
              <rect x="38" y={30 + i * 15} width={34 - i * 6} height="3.5" rx="1.75" fill="var(--faint)" opacity="0.6" />
              <rect x="38" y={36 + i * 15} width="22" height="3" rx="1.5" fill="var(--line-strong)" />
            </g>
          ))}
          <circle cx="80" cy="22" r="10" fill={`url(#${brand})`} />
          <path d="M80 17.5v9M75.5 22h9" stroke="#fff" strokeWidth="2.2" strokeLinecap="round" />
        </>
      )}
      {kind === "data" && (
        <>
          {[2, 1, 0].map((i) => {
            const y = 26 + i * 14;
            return (
              <g key={i}>
                <path d={`M26 ${y}v12a22 8 0 0 0 44 0V${y}`} fill="var(--surface-3)" stroke="var(--line-strong)" />
                <ellipse cx="48" cy={y} rx="22" ry="8" fill={i === 0 ? `url(#${brand})` : "var(--surface-4)"} stroke="var(--line-strong)" />
              </g>
            );
          })}
          <path d={SPARK} transform="translate(77 22)" fill="var(--accent-5)" />
          <path d={SPARK} transform="translate(19 64) scale(0.8)" fill="var(--accent-3)" />
        </>
      )}
      {kind === "search" && (
        <>
          <circle cx="42" cy="42" r="22" fill="var(--surface-3)" stroke={`url(#${brand})`} strokeWidth="5" />
          <path d="M29.5 36a14 14 0 0 1 9.5-8" stroke="#fff" strokeOpacity="0.35" strokeWidth="2.5" strokeLinecap="round" />
          <rect x="30" y="39" width="24" height="3.5" rx="1.75" fill="var(--faint)" opacity="0.6" />
          <rect x="30" y="47" width="15" height="3" rx="1.5" fill="var(--line-strong)" />
          <path d="M59 59 76 76" stroke={`url(#${warm})`} strokeWidth="7" strokeLinecap="round" />
          <path d={SPARK} transform="translate(76 24)" fill="var(--accent-5)" />
          <circle cx="18" cy="70" r="2.5" fill="var(--accent-2)" />
        </>
      )}
      {kind === "chart" && (
        <>
          <rect x="11.5" y="15.5" width="73" height="60" rx="10.5" fill="var(--surface-3)" stroke="var(--line-strong)" />
          <path d="M21 33h54M21 47h54" stroke="var(--line)" strokeDasharray="2 3" />
          {[["accent", 14], ["accent-2", 26], ["accent-3", 20], ["accent-4", 34], ["accent-5", 27]].map(([c, h], i) => (
            <rect key={c as string} x={22 + i * 11} y={64 - (h as number)} width="7" height={h as number} rx="2" fill={`var(--${c as string})`} />
          ))}
          <path d={SPARK} transform="translate(80 18) scale(0.9)" fill="var(--accent-3)" />
        </>
      )}
      {kind === "folder" && (
        <>
          <rect x="26" y="20" width="46" height="40" rx="5" fill="var(--surface-4)" stroke="var(--line-strong)" transform="rotate(-6 49 40)" />
          <rect x="30" y="22" width="40" height="40" rx="5" fill="var(--surface-3)" stroke="var(--line-strong)" transform="rotate(5 50 42)" />
          <path d="M12 34a6 6 0 0 1 6-6h17l7 8h32a6 6 0 0 1 6 6v26a6 6 0 0 1-6 6H18a6 6 0 0 1-6-6z" fill={`url(#${brand})`} />
          <path d="M12 42h66" stroke="#fff" strokeOpacity="0.28" />
          <path d={SPARK} transform="translate(80 22)" fill="var(--accent-5)" />
        </>
      )}
    </svg>
  );
}
