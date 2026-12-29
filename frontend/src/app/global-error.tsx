// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import "./globals.css";
import { useEffect, useRef, useState } from "react";
import { TriangleAlert } from "lucide-react";
import { buttonClass } from "@/components/shell/Button";
import { StatusPanel } from "@/components/auth/StatusPanel";
import { ErrorReference } from "@/components/diagnostics/ErrorReference";
import { REPORT_ATTACHMENT, diag, randomId, sendReport } from "@/lib/diagnostics";
import { API } from "./lib";

/** Same theme boot as the root layout (this file replaces it): the saved theme, else oled. */
const THEME_SCRIPT = `(function(){var d=document.documentElement;try{var t=localStorage.getItem("ls-theme");if(t!=="dark"&&t!=="light"&&t!=="system")t="oled";if(t==="system")t=matchMedia("(prefers-color-scheme: light)").matches?"light":"oled";d.dataset.theme=t}catch(e){d.dataset.theme="oled"}})()`;

type Report = { state: "idle" | "sending" } | { state: "sent"; id: number } | { state: "failed"; message: string };

/**
 * The root layout itself failed, so there is no app, no session context and no router: plain controls only. The crash is captured and sent at once
 * with the transport's own fetch (no provider started capture), and "Report a problem" sends a report the same way.
 */
export default function GlobalError({ error, retry }: { error: Error & { digest?: string }; retry: () => void }) {
  const [report, setReport] = useState<Report>({ state: "idle" });
  const [traceId] = useState(() => diag.traceId());
  const clientId = useRef(randomId(24)); // one id per page: pressing the button again can only ever create one report
  useEffect(() => { diag.crash(API, error, "global", error.digest); }, [error]);

  const send = () => {
    if (report.state === "sending") return;
    setReport({ state: "sending" });
    sendReport(API, clientId.current, "").then(
      (receipt) => setReport({ state: "sent", id: receipt.id }),
      (e: unknown) => setReport({ state: "failed", message: e instanceof Error ? e.message : "The report could not be sent." }),
    );
  };

  const press = "ls-auth-press h-10! rounded-lg! px-5";
  return (
    <html lang="en" data-theme="oled" suppressHydrationWarning>
      <head>
        <title>Something went wrong | Lakehouse Studio</title>
        <script dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} />
      </head>
      <body className="flex h-screen flex-col overflow-hidden">
        <StatusPanel icon={<TriangleAlert size={22} />} tone="err" title="Lakehouse Studio could not load"
          actions={<>
            <button type="button" onClick={() => retry()} className={buttonClass("primary", "md", press)}>Try again</button>
            <button type="button" onClick={send} disabled={report.state === "sending" || report.state === "sent"} className={buttonClass("default", "md", press)}>
              {report.state === "sending" ? "Sending..." : "Report a problem"}
            </button>
            {/* the root layout is gone here, so the router is not available: a plain link reloads the app */}
            {/* eslint-disable-next-line @next/next/no-html-link-for-pages */}
            <a href="/" className={buttonClass("default", "md", press)}>Reload</a>
          </>}>
          Something went wrong while starting the app. Try again, or reload the page.
          <ErrorReference digest={error.digest} traceId={traceId} />
          <span className="mt-3 block text-[12px] leading-5 text-[var(--faint)]">{REPORT_ATTACHMENT}</span>
          <span role="status" aria-live="polite" className="mt-2 block text-[13px]">
            {report.state === "sent" && <span className="text-[var(--ok)]">Report sent. Reference {report.id}</span>}
            {report.state === "failed" && <span className="text-[var(--err)]">{report.message}</span>}
          </span>
        </StatusPanel>
      </body>
    </html>
  );
}
