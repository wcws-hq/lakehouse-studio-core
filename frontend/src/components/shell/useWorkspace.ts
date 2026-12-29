// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { api } from "@/app/lib";

/** Display name of this workspace (Settings > Workspace > Workspace name). */
export function useWorkspaceName(): string {
  const [name, setName] = useState("Lakehouse Studio");
  useEffect(() => {
    let live = true;
    api<{ values: { workspace_name?: string } }>("/api/settings/workspace")
      .then((r) => { if (live && r.values.workspace_name) setName(r.values.workspace_name); })
      .catch(() => {});
    return () => { live = false; };
  }, []);
  return name;
}
