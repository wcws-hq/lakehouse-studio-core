// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Same rule as the server (stores/cloud.py NAME_RE), so a bad name is flagged before anything is sent. */
const NAME = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$/;

export const NAME_HINT = "Letters, digits, dots, underscores and hyphens. Starts with a letter or digit, up to 63 characters.";

/** The problem with `name`, or undefined when it is acceptable. An empty field is not reported: the Save button stays off until it is filled. */
export function nameProblem(name: string): string | undefined {
  const n = name.trim();
  return n === "" || NAME.test(n) ? undefined : "Use letters, digits, dots, underscores or hyphens, starting with a letter or digit.";
}
