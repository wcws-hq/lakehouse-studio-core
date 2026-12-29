// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { TriangleAlert } from "lucide-react";
import type { AgentsStatus } from "./types";

/** Shown while the gateway has no enabled chat model: what is missing, with the steps the API reports for this install. */
export default function SetupBanner({ status }: { status: AgentsStatus }) {
  return (
    <div role="status" className="mb-4 rounded-xl border border-[var(--accent-5-line)] bg-[var(--warn-bg)] p-4">
      <div className="flex items-center gap-2 font-semibold"><TriangleAlert size={16} className="text-[var(--warn)]" />Agents cannot run yet: no chat model is enabled</div>
      <p className="mt-1 text-[var(--muted)]">Agents call models through the AI Gateway. You can still create and edit agents, but a run needs a model.</p>
      {status.setup.length > 0 && <ol className="mt-3 list-decimal space-y-1 pl-5">{status.setup.map((s) => <li key={s}>{s}</li>)}</ol>}
      <Link href="/ai-gateway" className="mt-3 inline-block text-[var(--link)] hover:underline">Open the AI Gateway</Link>
    </div>
  );
}
