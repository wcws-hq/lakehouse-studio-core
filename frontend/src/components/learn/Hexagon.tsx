// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useId } from "react";
import { hueBg, hueColor, hueLine, type Hue } from "@/components/shell";
import { AchievementIcon } from "./icons";

/** Each badge fades from one hue to a neighbour. */
const PAIRS: [Hue, Hue][] = [
  ["blue", "violet"],
  ["emerald", "cyan"],
  ["amber", "rose"],
  ["violet", "rose"],
  ["rose", "amber"],
  ["cyan", "blue"],
];

const POINTS = "28,4 52.5,18 52.5,46 28,60 3.5,46 3.5,18";

/** Badge of one achievement: a glowing hue-gradient outline and its icon when unlocked, a quiet outline while locked. The hue follows the id, so a badge looks the same everywhere. */
export default function Hexagon({ id, unlocked, size = 48 }: { id: string; unlocked: boolean; size?: number }) {
  const [from, to] = PAIRS[[...id].reduce((sum, ch) => sum + ch.charCodeAt(0), 0) % PAIRS.length];
  const gradient = useId();
  return (
    <svg width={size} height={(size * 64) / 56} viewBox="0 0 56 64" aria-hidden className="shrink-0"
      style={unlocked ? { filter: `drop-shadow(0 0 7px ${hueLine(from)})` } : undefined}>
      {unlocked && (
        <defs>
          <linearGradient id={gradient} x1="0" y1="0" x2="1" y2="1">
            <stop offset="0" style={{ stopColor: hueColor(from) }} />
            <stop offset="1" style={{ stopColor: hueColor(to) }} />
          </linearGradient>
        </defs>
      )}
      <polygon points={POINTS} fill="var(--surface-2)" stroke="none" />
      {unlocked
        ? <polygon points={POINTS} fill={hueBg(from)} stroke={`url(#${gradient})`} strokeWidth={3} strokeLinejoin="round" />
        : <polygon points={POINTS} fill="none" stroke="var(--line-strong)" strokeWidth={3} strokeLinejoin="round" />}
      <AchievementIcon id={id} x={16} y={20} width={24} height={24} strokeWidth={1.8} color={unlocked ? hueColor(from) : "var(--faint)"} opacity={unlocked ? 1 : 0.7} />
    </svg>
  );
}
