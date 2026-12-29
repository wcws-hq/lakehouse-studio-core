// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { VizSpec } from "@/components/charts";

/**
 * A drawable spec (with a `notice` when the chart shows only the largest part of a big result), or the message
 * (with a headline when it is more than "nothing yet") that explains what is missing.
 */
export type Built = { spec: VizSpec; notice?: string; note?: undefined; title?: undefined } | { spec: null; note: string; title?: string; notice?: undefined };

export const note = (message: string, title?: string): Built => ({ spec: null, note: message, title });

/** A drawable result, with the sentence that says what was left out of it, if anything was. */
export const drawn = (spec: VizSpec, notice?: string): Built => ({ spec, notice });

/** What the chart says when the result no longer has the columns a saved visualization uses. */
export const missingColumnsNote = (columns: string[]): string => `This visualization uses ${columns.map((m) => `"${m}"`).join(", ")}, which the current result does not have. Edit the visualization or change the query.`;

/** "Showing the 40 largest groups of 1,203." for the charts that cap what they draw. */
export const cappedNotice = (shown: number, total: number, noun: string, how = "largest"): string => `Showing the ${shown.toLocaleString()} ${how} ${noun} of ${total.toLocaleString()}.`;
