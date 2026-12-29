// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Sparkles } from "lucide-react";
import { Button, IconTile } from "@/components/shell";
import type { AiStatus } from "./types";

/** Shown instead of a chat box when the gateway serves no model yet. Steps come from the API so they match what is installed here. */
export default function SetupState({ status, what }: { status: AiStatus; what: string }) {
  return (
    <div className="mx-auto max-w-[620px] rounded-xl border border-[var(--line)] bg-[var(--panel)] p-6 shadow-[var(--shadow-card)]">
      <div className="flex items-center gap-3 text-[16px] font-semibold"><IconTile icon={<Sparkles />} hue="violet" size="md" glow />No model is configured yet</div>
      <p className="mt-3 text-[var(--muted)]">{what} talks to models through the AI Gateway, which has no models right now.</p>
      <ol className="mt-4 list-decimal space-y-2 pl-5 marker:text-[var(--accent-2)]">
        {status.setup.map((s) => <li key={s}>{s}</li>)}
      </ol>
      <Button variant="primary" href="/ai-gateway" className="mt-5">Open AI Gateway</Button>
    </div>
  );
}
