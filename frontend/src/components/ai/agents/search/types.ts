// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

type EmbeddingOption = { id: string; label: string; source: "gateway" | "ollama"; model: string };
export type EmbeddingModels = { ready: boolean; default: string | null; options: EmbeddingOption[] };

export type IndexSource = {
  kind: "table" | "documents";
  engine: string | null;
  schema: string | null;
  table: string | null;
  text_column: string | null;
  id_column: string | null;
  metadata_columns: string[];
};

export type VectorIndex = {
  name: string;
  description: string;
  source: IndexSource;
  embedding: { source: "gateway" | "ollama"; model: string };
  dimension: number;
  hybrid: boolean;
  chunk_size: number;
  chunk_overlap: number;
  status: "building" | "ready" | "error";
  error: string | null;
  progress: { done: number; total: number } | null;
  row_count: number;
  doc_count: number;
  created_at: string;
  updated_at: string;
  last_synced_at: string | null;
  created_by: string;
};

export type IndexDocument = {
  id: string;
  filename: string;
  size: number;
  chunks: number;
  status: "building" | "ready" | "error";
  error: string | null;
  added_at: string;
};

export type QueryMode = "hybrid" | "vector" | "fulltext";
type Hit = { id: string; text: string; score: number; metadata: Record<string, unknown>; source: string };
export type QueryResult = { hits: Hit[]; mode: string; elapsed_ms: number };

export type Preview = { columns: string[]; rows: unknown[][] };

export const sourceLabel = (s: IndexSource) =>
  s.kind === "table" ? [s.engine, s.schema, s.table].filter(Boolean).join(".") : "Documents";

export const INDEX_NAME = /^[a-z0-9][a-z0-9_]{1,62}$/;
