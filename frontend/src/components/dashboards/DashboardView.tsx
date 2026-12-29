// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import DashboardEditor from "./DashboardEditor";
import DashboardViewer from "./DashboardViewer";

export default function DashboardView({ id, mode }: { id: string; mode: "edit" | "view" | "embed" }) {
  return mode === "edit" ? <DashboardEditor id={id} /> : <DashboardViewer id={id} embedded={mode === "embed"} />;
}
