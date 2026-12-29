// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";

export function Message({ children }: { children: ReactNode }) {
  return <div className="flex h-full w-full items-center justify-center px-3 text-center text-[12px] text-[var(--muted)]">{children}</div>;
}
