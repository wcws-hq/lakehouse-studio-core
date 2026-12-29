// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { RouteError } from "@/components/diagnostics/RouteError";

/** A page failed while rendering and no nearer `error.tsx` caught it. The app around it (top bar, sidebar) is still there. */
export default function ErrorPage({ error, retry }: { error: Error & { digest?: string }; retry: () => void }) {
  return <RouteError error={error} retry={retry} area="app" />;
}
