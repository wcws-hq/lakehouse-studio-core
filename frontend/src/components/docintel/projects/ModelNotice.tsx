// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useFetch } from "../api";
import { Notice } from "../ui";
import type { DocMeta } from "../types";

/**
 * Tells the truth about the language model Document Intelligence can use right now: none (rules only), only this machine's models, or
 * external ones allowed. Renders nothing while loading or when a model is ready and nothing needs saying.
 */
export function ModelNotice() {
  const meta = useFetch<DocMeta>("/api/docintel/meta");
  const m = meta.data?.models;
  if (!m) return null;
  if (m.chat.length === 0) {
    return (
      <Notice tone="warn">
        <span className="font-medium">No language model is available.</span>{" "}
        {m.chat_error ?? "Rule based extraction and the local classifier still work, but model extraction and model classification do not."}{" "}
        Add a model to the Document Intelligence route in the <Link href="/ai-gateway" className="text-[var(--accent-text)] underline">AI Gateway</Link>.
      </Notice>
    );
  }
  if (!m.allow_external) {
    return (
      <Notice tone="info">
        Documents are sent only to models that run on this machine ({m.chat.join(", ")}). An administrator can allow external models in the <span className="font-medium">Settings</span> tab of a project.
      </Notice>
    );
  }
  return null;
}
