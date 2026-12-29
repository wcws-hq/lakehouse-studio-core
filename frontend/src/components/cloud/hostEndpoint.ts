// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Host } from "./types";

/** What the pages show where a host's address goes: `address:port`, or a neutral label for a person without engines.manage (the server does not send them the address). */
export const HIDDEN_ENDPOINT = "Hidden (needs engines.manage)";

export function hostEndpoint(h: Pick<Host, "address" | "port">): string {
  return h.address === undefined ? HIDDEN_ENDPOINT : `${h.address}:${h.port ?? 22}`;
}
