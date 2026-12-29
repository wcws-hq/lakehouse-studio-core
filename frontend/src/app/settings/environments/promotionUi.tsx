// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Badge, type BadgeTone } from "@/components/shell";
import type { PromotionItemStatus, PromotionStatus, ResultStatus } from "@/components/env/types";

const ITEM_TONE: Record<PromotionItemStatus, BadgeTone> = { new: "ok", changed: "warn", unchanged: "neutral" };
const RESULT_TONE: Record<ResultStatus, BadgeTone> = { created: "ok", updated: "warn", unchanged: "neutral", failed: "err" };
const RUN_TONE: Record<PromotionStatus, BadgeTone> = { applied: "ok", dry_run: "info", partial: "warn", failed: "err" };
const RUN_LABEL: Record<PromotionStatus, string> = { applied: "Applied", dry_run: "Dry run", partial: "Partially applied", failed: "Failed" };

export const ItemBadge = ({ status }: { status: PromotionItemStatus }) => <Badge tone={ITEM_TONE[status]}>{status}</Badge>;
export const ResultBadge = ({ status }: { status: ResultStatus }) => <Badge tone={RESULT_TONE[status]}>{status}</Badge>;
export const RunBadge = ({ status }: { status: PromotionStatus }) => <Badge tone={RUN_TONE[status]}>{RUN_LABEL[status]}</Badge>;

/** "3 new, 1 changed": counts with zero entries left out. */
export function countsText(counts: Record<string, number>): string {
  const parts = Object.entries(counts).filter(([, n]) => n > 0).map(([k, n]) => `${n} ${k.replace("_", " ")}`);
  return parts.length ? parts.join(", ") : "none";
}
