// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { ArrowLeftRight, Info, RefreshCw, TrendingUp, TriangleAlert } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, EmptyState, Skeleton, Spinner, type BadgeTone } from "@/components/shell";
import { errorMessage } from "@/components/workspace/ui";
import { VyxIcon } from "@/components/ai/vyx/VyxIcon";
import { AI_NAME } from "@/lib/brand";
import type { InsightCard, Insights, InsightsRequest } from "./types";

type State = { status: "loading" } | { status: "ok"; result: Insights } | { status: "error"; message: string };

const KIND: Record<InsightCard["kind"], { label: string; tone: BadgeTone; icon: React.ReactNode }> = {
  trend: { label: "Trend", tone: "info", icon: <TrendingUp /> },
  outlier: { label: "Outlier", tone: "warn", icon: <TriangleAlert /> },
  comparison: { label: "Comparison", tone: "ok", icon: <ArrowLeftRight /> },
  note: { label: "Note", tone: "neutral", icon: <Info /> },
};

function Card({ card, chart }: { card: InsightCard; chart: string | null }) {
  const kind = KIND[card.kind];
  return (
    <li className="rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-3">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={kind.tone} icon={kind.icon}>{kind.label}</Badge>
        <h3 className="min-w-0 flex-1 text-[14px] font-semibold leading-5 text-[var(--text)]">{card.title}</h3>
      </div>
      <p className="mt-1.5 text-[13px] leading-5 text-[var(--text)]">{card.text}</p>
      {card.evidence.length > 0 && (
        <ul aria-label="Figures behind this finding" className="mt-2 flex flex-wrap gap-1.5">
          {card.evidence.map((e, i) => <li key={i} className="rounded-md bg-[var(--tag-bg)] px-2 py-0.5 text-[12px] text-[var(--muted)]">{e}</li>)}
        </ul>
      )}
      {chart && <div className="mt-2 text-[12px] text-[var(--muted)]">Chart: {chart}</div>}
    </li>
  );
}

function Loading() {
  return (
    <div role="status" aria-label="Reading the charts" className="flex flex-col gap-3">
      <div className="flex items-center gap-2 text-[13px] text-[var(--muted)]"><Spinner />{AI_NAME} is reading the charts</div>
      {[0, 1, 2].map((i) => <Skeleton key={i} className="h-20 w-full rounded-lg" />)}
    </div>
  );
}

/** Findings the AI model wrote about one page or one chart of the published dashboard. The server runs the datasets again with the filters sent, so what is described is what the viewer may see. */
export default function InsightsPanel({ dashId, request, onClose }: { dashId: string; request: InsightsRequest; onClose: () => void }) {
  const [state, setState] = useState<State>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let live = true;
    api<Insights>(`/api/dashboards/${dashId}/insights`, {
      method: "POST", quiet: true,
      body: JSON.stringify({ version: "published", page_id: request.pageId, widget_id: request.widget?.id ?? "", filters: request.filters }),
    })
      .then((result) => { if (live) setState({ status: "ok", result }); })
      .catch((e: unknown) => { if (live) setState({ status: "error", message: errorMessage(e) }); });
    return () => { live = false; };
  }, [dashId, request, attempt]);

  const again = () => { setState({ status: "loading" }); setAttempt((a) => a + 1); };
  const subject = request.widget ? `Chart: ${request.widget.title || "Untitled chart"}` : `Page: ${request.pageName}`;

  return (
    <Dialog title={<span className="inline-flex items-center gap-2"><VyxIcon className="size-4 text-[var(--accent-text)]" />Insights</span>} onClose={onClose} width={680}
      description={`${subject}. Uses the filters selected now. Chart selections made by clicking are not included.`}
      footer={(
        <div className="flex w-full items-center gap-2">
          <span className="min-w-0 flex-1 text-[12px] text-[var(--muted)]">
            {state.status === "ok" ? `Written by ${state.result.model}. Check the figures against the charts.` : `Written by the ${AI_NAME} model. Check the figures against the charts.`}
          </span>
          <Button icon={<RefreshCw />} onClick={again} disabled={state.status === "loading"}>Run again</Button>
          <Button variant="primary" onClick={onClose}>Close</Button>
        </div>
      )}>
      <div className="max-h-[60vh] overflow-auto">
        {state.status === "loading" && <Loading />}
        {state.status === "error" && (
          <div role="alert" className="rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)] px-3 py-2.5 text-[13px] text-[var(--err)]">
            <div className="font-medium">Insights could not be made</div>
            <div className="mt-0.5 break-words">{state.message}</div>
          </div>
        )}
        {state.status === "ok" && state.result.cards.length === 0 && (
          <EmptyState compact art="chart" title="Nothing stands out" description="No clear trend, outlier or comparison was found, or the answer could not be read. Run it again or change the filters." />
        )}
        {state.status === "ok" && state.result.cards.length > 0 && (
          <ul className="flex flex-col gap-2.5">
            {state.result.cards.map((c, i) => <Card key={i} card={c} chart={c.widget_id ? request.charts[c.widget_id] ?? null : null} />)}
          </ul>
        )}
        {state.status === "ok" && state.result.notes.length > 0 && (
          <ul aria-label="How this was made" className="mt-3 flex flex-col gap-1 text-[12px] text-[var(--muted)]">
            {state.result.notes.map((n, i) => <li key={i}>{n}</li>)}
          </ul>
        )}
      </div>
    </Dialog>
  );
}
