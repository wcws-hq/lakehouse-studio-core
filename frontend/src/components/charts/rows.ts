// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ParallelRow, ParallelSpec } from "./spec";

/** Rows a parallel chart draws: only runs with a value on every axis. Event handlers use it to map indexes back to ids. */
export function parallelRows(spec: ParallelSpec): ParallelRow[] {
  return spec.rows.filter((r) => r.values.length === spec.axes.length && r.values.every((v) => v !== null));
}
