// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useFetch } from "@/components/admin/ui";
import { ErrorBox } from "@/components/ml/ui";
import RunsSection from "./evals/RunsSection";
import SetsSection from "./evals/SetsSection";
import type { AgentsStatus } from "./evals/types";
import { ChatSetup } from "./evals/ui";

/** AI Gateway tab body: eval sets to author and runs that score an agent or model against them. */
export default function EvalsTab() {
  const { data: status, error } = useFetch<AgentsStatus>("/api/agents/status");
  return (
    <div className="space-y-8">
      {error && <ErrorBox>{error}</ErrorBox>}
      {status && !status.chat_ready && <ChatSetup status={status} />}
      <SetsSection status={status} />
      <RunsSection status={status} />
    </div>
  );
}
