// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { isValidElement, type ReactNode } from "react";

/** The text of rendered markdown children (headings contain code and emphasis elements). */
export function textOf(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  if (isValidElement<{ children?: ReactNode }>(node)) return textOf(node.props.children);
  return "";
}

/** The id of a heading. Must give the same result as `anchor()` in backend/app/helpdocs.py, which the outline and LearnMore links use. */
export function anchorOf(text: string): string {
  return text.replace(/[`*]/g, "").trim().toLowerCase().replace(/[^a-z0-9_ -]/g, "").replace(/ /g, "-");
}
