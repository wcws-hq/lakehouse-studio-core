// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { api } from "@/app/lib";

/** The engine SQL cells run on: the SQL API's default engine, which is also what the kernel's SQL requests use when they name none. */
export function useNotebookEngine(): string {
  const [engine, setEngine] = useState("duckdb");
  useEffect(() => {
    let alive = true;
    api<{ default: string }>("/api/catalog/engines").then((r) => { if (alive && r.default) setEngine(r.default); }).catch(() => undefined);
    return () => { alive = false; };
  }, []);
  return engine;
}
