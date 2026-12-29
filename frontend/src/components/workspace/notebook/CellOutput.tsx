// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { AlertCircle, ChevronDown, ChevronRight, Copy, Sparkles, Wrench } from "lucide-react";
import { Button, IconButton, copyText } from "@/components/shell";
import type { CellOutput, Viz } from "../types";
import ResultBlock from "./ResultBlock";
import { showBidiControls } from "./lang";

export type LiveOutput = { stdout: string; stderr: string; items: CellOutput["items"] };

/** A text stream. Bidirectional override characters are written out, and the conversion is kept while the text does not change (outputs can be a million characters). */
function OutText({ text, className }: { text: string; className: string }) {
  const shown = useMemo(() => showBidiControls(text), [text]);
  return <pre className={className}>{shown}</pre>;
}

function ErrorLine({ error, onDiagnose, onFix }: { error: NonNullable<CellOutput["error"]>; onDiagnose?: () => void; onFix?: () => void }) {
  const [open, setOpen] = useState(false);
  const refused = error.ename === "SandboxRefused"; // the administrator's setting at work, not a bug in the cell: just its sentence, nothing to diagnose or fix
  const summary = showBidiControls(refused ? error.evalue : error.evalue ? `${error.ename}: ${error.evalue}` : error.ename);
  const full = showBidiControls(error.traceback || summary);
  return (
    <div role="alert" className="m-3 overflow-hidden rounded-lg border border-[var(--accent-6-line)] bg-[var(--err-bg)]">
      <div className="flex items-start gap-2 px-3 py-2.5">
        <AlertCircle size={16} className="mt-0.5 shrink-0 text-[var(--err)]" />
        <div className="mono min-w-0 flex-1 whitespace-pre-wrap break-words text-[12px] leading-5 text-[var(--err)]">{summary.split("\n")[0]}</div>
        <IconButton size="sm" label={open ? "Collapse error" : "Expand error"} icon={open ? <ChevronDown /> : <ChevronRight />} onClick={() => setOpen(!open)} className="-my-0.5 text-[var(--err)]!" />
      </div>
      {open && <pre className="mono max-h-[360px] overflow-auto whitespace-pre-wrap break-words border-t border-[var(--accent-6-line)] px-3 py-2.5 text-[12px] leading-5">{full}</pre>}
      <div className="flex flex-wrap gap-2 border-t border-[var(--accent-6-line)] px-3 py-2">
        {!refused && onDiagnose && <Button size="sm" icon={<Sparkles className="text-[var(--accent-2)]" />} onClick={onDiagnose}>Diagnose with Vyx</Button>}
        {!refused && onFix && <Button size="sm" icon={<Wrench />} onClick={onFix}>Fix</Button>}
        <Button size="sm" variant="ghost" icon={<Copy />} onClick={() => copyText(full, "Error")}>Copy error</Button>
      </div>
    </div>
  );
}

/** `displayHTML` output. It runs in a sandboxed frame without access to the page, and the frame grows to fit its content. The frame is a white sheet in every theme because HTML written for a light page sets its own colors. */
function HtmlFrame({ html }: { html: string }) {
  const frame = useRef<HTMLIFrameElement>(null);
  const [height, setHeight] = useState(60);
  useEffect(() => {
    const onMessage = (e: MessageEvent) => {
      const h = (e.data as { lakehouseHeight?: unknown } | null)?.lakehouseHeight;
      if (e.source === frame.current?.contentWindow && typeof h === "number") setHeight(Math.min(Math.max(Math.ceil(h), 24), 1600));
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, []);
  const doc = `<!doctype html><html><head><meta charset="utf-8"><meta name="color-scheme" content="light"><style>body{margin:8px;font:13px system-ui,sans-serif}</style></head><body>${html}`
    + `<script>new ResizeObserver(function(){parent.postMessage({lakehouseHeight:document.documentElement.scrollHeight},"*")}).observe(document.body)</script></body></html>`;
  return (
    <div className="px-3 py-2">
      <iframe ref={frame} title="HTML output" sandbox="allow-scripts" srcDoc={doc} style={{ height }} className="block w-full rounded-md border-0 bg-[Canvas] shadow-[0_0_0_1px_var(--line)] [color-scheme:light]" />
    </div>
  );
}

/** The output area of a cell: text streams, tables with their charts, images, HTML and the error. Used for finished and running cells. */
export default function CellOutputView({ output, live, views, sqlNote, fileName, onViews, onDiagnose, onFix }: {
  output: CellOutput | null; live: LiveOutput | null; views: Viz[]; sqlNote: boolean; fileName: string; onViews: (views: Viz[]) => void;
  /** Vyx actions offered under an error. Left out when the notebook has no assistant for this cell. */
  onDiagnose?: () => void; onFix?: () => void;
}) {
  const data = live ?? output;
  if (!data) return null;
  const finished = live ? null : output;
  const items = data.items;
  const restarted = finished?.restarted === true;
  const empty = !data.stdout && !data.stderr && items.length === 0 && !finished?.error && !restarted;
  return (
    <div className="overflow-hidden rounded-b-[7px] border-t border-[var(--divider)] bg-[var(--surface-1)] text-[13px]">
      {data.stdout && <OutText text={data.stdout} className="mono max-h-[400px] overflow-auto whitespace-pre-wrap break-words px-4 py-3 text-[12px] leading-5" />}
      {data.stderr && <OutText text={data.stderr} className="mono max-h-[300px] overflow-auto whitespace-pre-wrap break-words border-l-2 border-[var(--warn)] bg-[var(--warn-bg)] px-4 py-3 text-[12px] leading-5 text-[var(--warn)]" />}
      {items.map((it, i) => {
        if (it.type === "table") {
          return <ResultBlock key={i} table={it} tableIndex={i} views={views.filter((v) => v.table === i)}
            durationMs={finished?.duration_ms ?? 0} ranAt={finished?.ran_at ?? 0} fileName={items.length > 1 ? `${fileName}-${i + 1}` : fileName}
            note={sqlNote && i === items.length - 1} onViews={(next) => onViews([...views.filter((v) => v.table !== i), ...next])} />;
        }
        if (it.type === "image") return /^image\/(png|jpeg|gif)$/.test(it.mime)
          // eslint-disable-next-line @next/next/no-img-element
          ? <div key={i} className="px-4 py-3"><img src={`data:${it.mime};base64,${it.data}`} alt="Cell output" className="max-w-full rounded-md bg-[Canvas] shadow-[0_0_0_1px_var(--line)] [color-scheme:light]" /></div>
          : null;
        if (it.type === "html") return <HtmlFrame key={i} html={it.html} />;
        return <OutText key={i} text={it.text} className="mono max-h-[400px] overflow-auto whitespace-pre-wrap break-words px-4 py-3 text-[12px] leading-5" />;
      })}
      {restarted && <div role="status" className="border-t border-[var(--divider)] px-4 py-2.5 text-[13px] text-[var(--muted)]">Python restarted, variables were cleared.</div>}
      {finished?.error && <ErrorLine error={finished.error} onDiagnose={onDiagnose} onFix={onFix} />}
      {empty && finished && <div className="px-4 py-3 text-[var(--muted)]">Cell ran with no output</div>}
    </div>
  );
}
