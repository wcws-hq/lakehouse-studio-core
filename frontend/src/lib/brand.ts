// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** The name of the built-in data assistant. User-facing strings that are composed from it use these constants. */
export const AI_NAME = "Vyx";
export const AI_SLUG = "vyx";

/**
 * Logo gradients. Marks keep their own colors on every theme (a logo must not change with the theme), so these are the only
 * literal colors outside the token files. Each list is the stops of a 135deg gradient; white artwork stays above 3:1 on all of them.
 */
export const BRAND_STOPS = ["#0891b2", "#3b6cf5", "#7c3aed"] as const;
export const VYX_STOPS = ["#7c3aed", "#c026d3", "#e11d74"] as const;

/** Keep the public and sign-in pages in sync with the root `.copyright` file. */
export const COPYRIGHT_OWNER = "Sohaib Khan";
export const COPYRIGHT_YEAR = "2026";
