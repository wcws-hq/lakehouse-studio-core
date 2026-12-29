// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { createContext, useContext } from "react";
import type { Tree } from "./api";

export type CreateKind = "catalog" | "schema" | "table" | "delta" | "volume" | "upload";

export type CatalogCtx = {
  tree: Tree | undefined;
  loading: boolean;
  error: string | undefined;
  /** Reload the tree after something was created, renamed or dropped. */
  refresh: () => void;
  openCreate: (kind: CreateKind, catalog?: string, schema?: string) => void;
  showSystem: boolean;
};

export const CatalogContext = createContext<CatalogCtx | null>(null);

export function useCatalog(): CatalogCtx {
  const c = useContext(CatalogContext);
  if (!c) throw new Error("useCatalog must be used inside CatalogShell");
  return c;
}
