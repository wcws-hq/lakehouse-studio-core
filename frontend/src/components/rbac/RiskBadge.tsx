// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Badge, type BadgeTone } from "@/components/shell";
import type { Risk } from "./types";

export const RISK_TONE: Record<Risk, BadgeTone> = { low: "ok", medium: "info", high: "warn", critical: "err" };
export const RISK_LABEL: Record<Risk, string> = { low: "Low risk", medium: "Medium risk", high: "High risk", critical: "Critical risk" };
export const RISK_ORDER: Risk[] = ["low", "medium", "high", "critical"];
export const RISK_INFO: Record<Risk, string> = {
  low: "Read-only access to metadata or data the person may already see.",
  medium: "Changes things inside the workspace.",
  high: "Runs code on the server, manages compute, reads the audit log and secret metadata, or erases data.",
  critical: "Changes who can do what, or can do everything (administration).",
};

/** How much damage a permission or role can do, spelled out as well as tinted. A role's risk is the highest of its permissions. */
export function RiskBadge({ risk, short }: { risk: Risk; short?: boolean }) {
  return <span title={RISK_INFO[risk]}><Badge tone={RISK_TONE[risk]}>{short ? risk[0].toUpperCase() + risk.slice(1) : RISK_LABEL[risk]}</Badge></span>;
}
