// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useFetch } from "@/components/admin/ui";
import type { AiStatus } from "./types";

/** Which models the gateway serves and what setup is missing. Shared by Playground, Vyx and the SQL assistant. */
export function useAiStatus() {
  return useFetch<AiStatus>("/api/ai/status");
}
