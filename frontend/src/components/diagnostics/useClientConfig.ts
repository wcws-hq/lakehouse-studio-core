// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useSyncExternalStore } from "react";
import { getConfigState, subscribeConfig, type ConfigState } from "@/lib/diagnostics";

/** The diagnostics configuration for this person (GET /api/diagnostics/client-config), kept fresh by the capture provider. */
export function useClientConfig(): ConfigState {
  return useSyncExternalStore(subscribeConfig, getConfigState, getConfigState);
}
