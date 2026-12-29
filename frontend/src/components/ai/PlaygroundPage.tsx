// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { MessagesSquare } from "lucide-react";
import { api } from "@/app/lib";
import { Page, PageHeader, Skeleton } from "@/components/shell";
import { FeedbackLink } from "@/components/ml/FeedbackLink";
import { ErrorState } from "@/components/ml/experiments/parts";
import SetupState from "./SetupState";
import History from "./playground/History";
import Panel from "./playground/Panel";
import { usePlayground } from "./playground/usePlayground";
import type { ModelCatalog } from "./playground/types";
import { useAiStatus } from "./useAiStatus";

const DESCRIPTION = "Chat with your AI Gateway models side by side, and try prompts, tools and generation settings before you build on them.";

export default function PlaygroundPage() {
  const status = useAiStatus();
  const [catalog, setCatalog] = useState<ModelCatalog | null>(null);
  const [error, setError] = useState<string | null>(null);
  const ready = status.data?.ready;
  const preferred = useSearchParams().get("model");
  const pg = usePlayground(catalog, preferred);

  const load = useCallback(() => {
    api<ModelCatalog>("/api/playground/models").then((c) => { setCatalog(c); setError(null); }).catch((e: Error) => setError(e.message));
  }, []);
  useEffect(() => { if (ready) load(); }, [ready, load]);

  if (status.data && !status.data.ready) {
    return (
      <Page>
        <PageHeader icon={<MessagesSquare />} iconHue="violet" title="Playground" description={DESCRIPTION} />
        <SetupState status={status.data} what="The Playground" />
      </Page>
    );
  }
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="shrink-0 border-b border-[var(--divider)] px-4 pt-4">
        <PageHeader icon={<MessagesSquare />} iconHue="violet" title="Playground" description={DESCRIPTION}
          actions={<>
            <FeedbackLink area="Playground" label="Provide feedback" />
            {pg.cfg && catalog && <History pg={pg} />}
          </>} />
      </div>
      {error && <ErrorState title="Could not load the models" message={error} onRetry={() => { setError(null); load(); }} />}
      {!pg.cfg || !catalog ? (
        !error && (
          <div role="status" aria-label="Loading models" className="mx-auto flex w-full max-w-[920px] flex-1 flex-col justify-end gap-3 px-4 pb-6">
            <Skeleton className="h-24 w-full" /><Skeleton className="h-24 w-full" /><Skeleton className="h-16 w-full" />
          </div>
        )
      ) : (
        <div className="flex min-h-0 flex-1 overflow-x-auto">
          {pg.cfg.panels.map((_, i) => <Panel key={i} i={i} pg={pg} catalog={catalog} />)}
        </div>
      )}
      <div className="shrink-0 px-4 pb-2 pt-1 text-center text-[12px] leading-4 text-[var(--muted)]">
        Models called in Playground are served through AI Gateway and may be subject to license requirements and the policies of their providers.{" "}
        <Link href="/ai-gateway" className="text-[var(--link)] hover:underline">Open AI Gateway</Link>
      </div>
    </div>
  );
}
