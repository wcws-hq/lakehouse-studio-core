// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useFetch } from "@/components/admin/ui";
import type { AgentRow, GatewayOverview, SpaceRow, ToolCatalog } from "./types";

/** The real connections, models and routing purposes of the AI Gateway, for pickers. */
export function useGateway() {
  return useFetch<GatewayOverview>("/api/gateway/overview");
}

/** Tools and MCP servers an agent may be given, with the exact names a policy allow-list compares. */
export function useToolCatalog() {
  return useFetch<ToolCatalog>("/api/ai-governance/tool-catalog");
}

export function useSpaces() {
  return useFetch<{ items: SpaceRow[] }>("/api/vyx/spaces");
}

export function useAgents() {
  return useFetch<{ items: AgentRow[] }>("/api/agents");
}
