// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { createLucideIcon } from "lucide-react";

/** Vyx mark: a V whose two arms meet at a point, with a single node held between them. Same props as any lucide icon. */
export const VyxIcon = createLucideIcon("Vyx", [
  ["path", { d: "M4.5 4.5 12 19.5l7.5-15", key: "arms" }],
  ["circle", { cx: "12", cy: "7.5", r: "1.4", key: "node" }],
]);
