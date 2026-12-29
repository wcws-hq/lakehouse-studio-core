// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowDownToLine, Eraser, RefreshCw, Repeat } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Chip } from "@/components/shell";
import { ErrorBanner, errorMessage } from "@/components/workspace/ui";
import type { AppInfo } from "./types";

type LogChunk = { text: string; offset: number; reset: boolean };
const MAX_CHARS = 500_000;
// Terminal color codes the app's own libraries print; shown as plain text they only add noise.
const ANSI = new RegExp(`${String.fromCharCode(27)}\\[[0-9;?]*[A-Za-z]`, "g");
const ERROR_LINE = /\b(ERROR|CRITICAL|FATAL|Traceback|Exception)\b/;
const WARN_LINE = /\b(WARN|WARNING)\b/;

function lineClass(line: string): string | undefined {
  if (line.startsWith("--- ")) return "text-[var(--accent-text)]";
  if (ERROR_LINE.test(line)) return "text-[var(--err)]";
  if (WARN_LINE.test(line)) return "text-[var(--warn)]";
  return undefined;
}

export function LogsTab({ app }: { app: AppInfo }) {
  const [text, setText] = useState("");
  const [auto, setAuto] = useState(true);
  const [follow, setFollow] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [ready, setReady] = useState(false); // false until the first answer, so an empty log is not shown while it is still being fetched
  const offset = useRef<number | null>(null);
  const inflight = useRef(false); // two requests with the same offset would append the same chunk twice
  const box = useRef<HTMLPreElement>(null);

  const load = useCallback(async () => {
    if (inflight.current) return;
    inflight.current = true;
    try {
      const url = offset.current == null ? `/api/apps/${app.id}/logs?tail=500` : `/api/apps/${app.id}/logs?offset=${offset.current}`;
      const chunk = await api<LogChunk>(url);
      offset.current = chunk.offset;
      const clean = chunk.text.replace(ANSI, "");
      if (chunk.reset) setText(clean.slice(-MAX_CHARS));
      else if (clean) setText((t) => (t + clean).slice(-MAX_CHARS));
      setError(null);
      setReady(true);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      inflight.current = false;
    }
  }, [app.id]);

  useEffect(() => {
    offset.current = null;
    load();
    if (!auto) return;
    const timer = setInterval(load, 1500);
    return () => clearInterval(timer);
  }, [load, auto]);

  useEffect(() => {
    if (follow && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [text, follow]);

  const lines = useMemo(() => text.split("\n"), [text]);

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Chip selected={auto} icon={<Repeat />} onClick={() => setAuto((v) => !v)}>Auto-refresh</Chip>
        <Chip selected={follow} icon={<ArrowDownToLine />} onClick={() => setFollow((v) => !v)}>Scroll to newest</Chip>
        <Button icon={<RefreshCw />} onClick={load}>Refresh</Button>
        <Button icon={<Eraser />} onClick={() => setText("")}>Clear view</Button>
        <span className="ml-auto text-[var(--muted)]">stdout and stderr, kept in app.log</span>
      </div>
      <div className="mb-3"><ErrorBanner message={error} /></div>
      <pre ref={box} aria-label="Application log"
        className="mono h-[calc(100vh-340px)] min-h-[360px] overflow-auto whitespace-pre-wrap break-words rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 text-[12px] leading-5 shadow-[var(--shadow-card)]">
        {text ? lines.map((line, i) => <span key={i} className={lineClass(line)}>{line}{i < lines.length - 1 ? "\n" : ""}</span>)
          : <span className="text-[var(--muted)]">{ready ? "No output yet. Start the app and its output shows up here." : "Loading the log..."}</span>}
      </pre>
    </div>
  );
}
