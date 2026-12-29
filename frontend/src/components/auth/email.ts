// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

const ADDRESS = /^[^@\s,;<>"']{1,64}@[a-z0-9.-]{1,190}\.[a-z]{2,24}$/;
const RESERVED = /(@localhost|\.localhost|\.local|\.invalid)$/;

/** What is wrong with a sign-in email address, or null. The server applies the same rules and has the last word (an address another account uses, for one). */
export function emailProblem(raw: string): string | null {
  const email = raw.trim().toLowerCase();
  if (!email) return "Enter your email address";
  if (RESERVED.test(email)) return "Use a real email address. Names ending in localhost, .local or .invalid are reserved";
  if (!ADDRESS.test(email)) return "Enter an address like name@example.com";
  return null;
}
