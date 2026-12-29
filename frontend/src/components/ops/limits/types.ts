// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Shape of `GET /api/ops/limits`: limits are requests per minute for one person, per kind of request. */

export const CLASSES = ["auth", "write", "read", "heavy"] as const;
export type LimitClass = (typeof CLASSES)[number];

/** The server refuses anything above this. */
export const MAX_PER_MINUTE = 1_000_000;

export type LimitsConfig = { enabled: boolean } & Record<LimitClass, number>;

export type Refusal = { ts: string; who: string; class: LimitClass; path: string; limit: number };

export type LimitsResponse = {
  config: LimitsConfig;
  defaults: LimitsConfig;
  labels: Record<LimitClass, string>;
  recent: Refusal[];
};
