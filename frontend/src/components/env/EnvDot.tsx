// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { EnvColor } from "./types";
import { envColorVar } from "./envColor";

/** Round swatch in the environment's color tag, with a faint halo so it reads on OLED black. */
export function EnvDot({ color, size = 10 }: { color: EnvColor; size?: number }) {
  const c = envColorVar(color);
  return <span aria-hidden className="inline-block shrink-0 rounded-full" style={{ width: size, height: size, background: c, boxShadow: `0 0 0 2px color-mix(in srgb, ${c} 22%, transparent), 0 0 10px -1px ${c}` }} />;
}
