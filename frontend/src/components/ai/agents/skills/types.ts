// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type SkillTool = { name: string; description: string; input_schema: Record<string, unknown> };

export type Skill = {
  name: string; description: string; instructions: string;
  version: number;
  allowed_tools: string[];
  python_code: string | null;
  code_hidden?: boolean;
  tools: SkillTool[];
  tools_error: string | null;
  created_at: string; updated_at: string; updated_by: string;
};

export type SkillVersion = { version: number; description: string; updated_at: string; updated_by: string; tool_count: number };

export type SkillCallResult = { ok: boolean; result: unknown; error: string | null; stdout: string; duration_ms: number };

export type SkillDocument = {
  format: "lakehouse-skill"; format_version: number;
  skill: { name: string; description: string; instructions: string; allowed_tools: string[]; python_code: string | null };
};

export type Catalog = {
  mcp: { server_id: string; server: string; enabled: boolean; tools: { name: string; description: string }[] }[];
  vyx: { id: string; name: string; description: string }[];
  vector: { name: string; description: string; status: string; row_count: number }[];
};

export const SKILL_NAME = /^[a-z0-9][a-z0-9_-]{1,62}$/;

export const skillHref = (name: string) => `/ai-gateway/skills/${encodeURIComponent(name)}`;
