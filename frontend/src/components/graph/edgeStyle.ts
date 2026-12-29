// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Stroke color per relationship kind (design-system CSS variables). Relationships that carry dependence are solid, associations are dashed. */
const COLOR: Record<string, string> = {
  derives_from: "var(--accent)", reads: "var(--accent-2)", writes: "var(--accent-5)", uses: "var(--accent-6)", trained_on: "var(--accent-4)", served_by: "var(--accent-4)",
  scheduled_by: "var(--accent-5)", materializes: "var(--accent-3)", tests: "var(--accent-4)", indexes: "var(--accent-2)", joins_with: "var(--accent-3)", similar_to: "var(--accent-2)",
  documented_by: "var(--accent-6)",
};

export const edgeColor = (kind: string): string => COLOR[kind] ?? "var(--muted)";
