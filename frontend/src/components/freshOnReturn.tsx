// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Fragment, useLayoutEffect, useState, type ReactNode } from "react";

/**
 * Starts its children from scratch every time the person comes back to the page. Next keeps a page the person left alive in a hidden state (Cache Components), so
 * a create or edit form that was submitted would come back filled in and still busy. Hiding runs this layout effect's cleanup, which replaces the children while
 * nobody is looking; a page that is really unmounted ignores the update.
 */
export function FreshOnReturn({ children }: { children: ReactNode }) {
  const [visit, setVisit] = useState(0);
  useLayoutEffect(() => () => setVisit((v) => v + 1), []);
  return <Fragment key={visit}>{children}</Fragment>;
}
