// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";

/**
 * Next keeps the page you navigate away from mounted but hidden (React Activity): its effects are cleaned up, then run again when you
 * come back. @monaco-editor/react disposes its editor and model in that cleanup and never creates another, so on Back its effects would
 * drive a disposed editor and the page crashes ("InstantiationService has been disposed"). Use the returned number as the `key` of the
 * component that renders the Monaco editor: the cleanup bumps it, so the editor is remounted fresh (not re-run) when the page is shown again.
 */
export function useRevealKey(): number {
  const [key, setKey] = useState(0);
  useEffect(() => () => setKey((k) => k + 1), []);
  return key;
}
