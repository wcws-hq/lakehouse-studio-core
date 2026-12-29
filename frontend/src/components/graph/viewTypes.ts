// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { GraphEdge, GraphNode, Impact, PathResult, Severity } from "./types";

export type Mode = "explore" | "path" | "impact";

/** A node on the canvas: `distance` and `more` (relations not shown yet) come from a neighborhood, `community` from the landscape. */
export type ExNode = GraphNode & { distance?: number; more?: number; community?: number | null };

/** What the canvas emphasizes: a chosen path, the blast radius of a change, or the neighbors of the selected node. Everything else is dimmed. */
export type Overlay = {
  nodes: Set<string> | null;
  edges: Set<string> | null;
  severity: Map<string, Severity> | null;
  target: string | null;
};

export type ViewData = {
  nodes: ExNode[];
  edges: GraphEdge[];
  paths: PathResult | null;
  impact: Impact | null;
  truncated: boolean;
  total: number | null;
};
