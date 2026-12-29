// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Badge } from "@/components/shell";
import { LEVEL_LABEL, LEVEL_TONE, type Level } from "./scopes";

/** Access level of a scope or token: spelled out as well as tinted, so colour is never the only signal. */
export function RiskBadge({ level }: { level: Level }) {
  return <Badge tone={LEVEL_TONE[level]}>{LEVEL_LABEL[level]}</Badge>;
}
