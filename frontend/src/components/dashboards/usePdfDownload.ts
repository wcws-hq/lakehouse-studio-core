// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { API, ApiError, responseError } from "@/app/lib";
import { saveBlob } from "@/components/export";
import { toast } from "@/components/shell";
import type { FilterValues } from "./types";

export type PdfRequest = {
  /** Only this dashboard page; missing means every page. */
  pageId?: string;
  /** The filter selections to print (the server keeps each filter's saved default for those not named). */
  filters: FilterValues;
};

/** Downloads the published dashboard as a PDF made by the server. One download at a time: a second press while one runs does nothing. A failure offers Retry. */
export function usePdfDownload(dashId: string) {
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  const again = useRef<(req: PdfRequest) => void>(() => undefined);

  const download = useCallback(async (req: PdfRequest) => {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    try {
      const params = new URLSearchParams();
      if (req.pageId) params.append("page", req.pageId);
      if (Object.keys(req.filters).length > 0) params.set("filters", JSON.stringify(req.filters));
      const res = await fetch(`${API}/api/dashboards/${dashId}/pdf?${params}`, { credentials: "include" });
      if (!res.ok) throw await responseError(res);
      const name = /filename="([^"]+)"/.exec(res.headers.get("content-disposition") ?? "")?.[1] ?? "dashboard.pdf";
      saveBlob(name, await res.blob());
      toast.success(`Saved ${name}`);
    } catch (e) {
      const retryable = !(e instanceof ApiError) || e.status !== 403 && e.status !== 404;
      toast.error(e, retryable ? { action: { label: "Retry", onClick: () => { again.current(req); } } } : undefined);
    } finally {
      running.current = false;
      setBusy(false);
    }
  }, [dashId]);
  useEffect(() => { again.current = (req) => { void download(req); }; }, [download]);

  return { busy, download };
}
