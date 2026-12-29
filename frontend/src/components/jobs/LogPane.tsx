// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { Check, Copy } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, copyText } from "@/components/shell";
import { ErrorBox } from "./extra";

/** The log pane keeps this many trailing characters; longer logs would stall the page. */
const SHOWN_LOG_CHARS = 500_000;

type LogChunk = { status: string; offset: number; text: string; more: boolean };

/** Live log of one task (or one for each iteration, which has a task key of its own): polls from the last returned offset and follows the tail unless the user scrolled up. */
export function LogPane({ runId, taskKey, polling, finished }: { runId: number; taskKey: string; polling: boolean; finished: boolean }) {
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const offset = useRef(0);
  const shown = useRef("");
  const stick = useRef(true);
  const box = useRef<HTMLDivElement>(null);
  const [copied, setCopied] = useState(false);
  const [clipped, setClipped] = useState(false);
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      let more = false;
      try {
        const chunk = await api<LogChunk>(`/api/jobs/runs/${runId}/tasks/${encodeURIComponent(taskKey)}/log?offset=${offset.current}`);
        if (!alive) return;
        if (chunk.text) {
          const next = shown.current + chunk.text;
          shown.current = next.length > SHOWN_LOG_CHARS ? next.slice(next.length - SHOWN_LOG_CHARS) : next;
          if (next.length > SHOWN_LOG_CHARS) setClipped(true);
          setText(shown.current);
        }
        offset.current = chunk.offset;
        more = chunk.more;
        setError(null);
        setLoaded(true);
      } catch (e) {
        if (!alive) return;
        setError((e as Error).message);
      }
      if (alive && (more || polling)) timer = setTimeout(tick, more ? 0 : 1000);
    };
    void tick();
    return () => { alive = false; clearTimeout(timer); };
  }, [runId, taskKey, polling]);

  useEffect(() => {
    const el = box.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [text]);

  const lines = text ? text.split("\n").length - (text.endsWith("\n") ? 1 : 0) : 0;
  return (
    <div>
      {error && <div className="mb-2"><ErrorBox>{error}</ErrorBox></div>}
      <div className="overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--bg)]">
        <div className="flex items-center gap-2 border-b border-[var(--divider)] bg-[var(--surface-1)] px-3 py-1.5 text-[12px] text-[var(--muted)]">
          {polling ? <Badge tone="info" dot>Live</Badge> : <Badge>Finished</Badge>}
          <span className="tnum">{clipped ? "Last " : ""}{lines} line{lines === 1 ? "" : "s"}</span>
          <Button size="sm" variant="ghost" className="ml-auto" disabled={!text} icon={copied ? <Check /> : <Copy />}
            onClick={() => { void copyText(text, "Log"); setCopied(true); setTimeout(() => setCopied(false), 1500); }}>{copied ? "Copied" : "Copy log"}</Button>
        </div>
        <div ref={box} onScroll={(e) => { const el = e.currentTarget; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24; }}
          className="mono h-80 overflow-auto whitespace-pre-wrap break-words p-3 text-[12px] leading-5">
          {text || <span className="text-[var(--muted)]">{!loaded ? "Loading log..." : finished ? "This task produced no output." : "Waiting for output..."}</span>}
        </div>
      </div>
    </div>
  );
}
