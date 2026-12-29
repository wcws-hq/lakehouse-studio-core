// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useImperativeHandle, useRef, useState, type CSSProperties, type ReactNode, type Ref } from "react";
import type { ECharts, EChartsCoreOption } from "echarts/core";
import { Spinner } from "@/components/shell";
import { useChartEnv } from "./context";
import { buildTheme, themeName } from "./theme";

export type ChartEvents = Record<string, (params: never, chart: ECharts) => void>;

export type ChartHandle = {
  instance(): ECharts | null;
  /** Downloads the chart as a PNG file. */
  png(filename?: string): void;
  /** PNG data URL, used by the dashboard PDF export. */
  dataUrl(): string | null;
  resetZoom(): void;
};

export type ChartProps = {
  /** Full ECharts option. `null` shows the empty state. Build it with `buildOption`. */
  option: EChartsCoreOption | null;
  /** Series colors for this chart only; beats the dashboard theme. */
  palette?: string[];
  loading?: boolean;
  error?: string | null;
  /** Shown instead of the chart while `option` is null. */
  empty?: ReactNode;
  renderer?: "canvas" | "svg";
  className?: string;
  style?: CSSProperties;
  ariaLabel?: string;
  onEvents?: ChartEvents;
  onReady?: (chart: ECharts | null) => void;
  ref?: Ref<ChartHandle>;
};

function download(url: string, filename: string) {
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
}

const MESSAGE = "flex h-full w-full items-center justify-center px-3 text-center text-[12px] text-[var(--muted)]";

/**
 * ECharts in a div that fills its parent. ECharts is imported lazily on the client (so server rendering never loads it),
 * the chart resizes with its container, is disposed on unmount and re-created when the app or dashboard theme changes.
 */
export function Chart({ option, palette, loading, error, empty, renderer = "canvas", className, style, ariaLabel, onEvents, onReady, ref }: ChartProps) {
  const host = useRef<HTMLDivElement>(null);
  const env = useChartEnv();
  const [chart, setChart] = useState<ECharts | null>(null);
  const handlers = useRef<ChartEvents | undefined>(onEvents);
  const ready = useRef(onReady);
  const colors = palette ?? env?.palette;
  const colorKey = colors?.join(",") ?? "";
  const envKey = env?.key ?? "";
  const eventNames = onEvents ? Object.keys(onEvents).sort().join(",") : "";
  const wantsChart = option !== null && !error;

  useEffect(() => {
    handlers.current = onEvents;
    ready.current = onReady;
  });

  useImperativeHandle(ref, () => ({
    instance: () => chart,
    png: (filename = "chart") => {
      if (chart && !chart.isDisposed()) download(chart.getDataURL({ type: "png", pixelRatio: 2, backgroundColor: env?.tokens.bg }), `${filename}.png`);
    },
    dataUrl: () => (chart && !chart.isDisposed() ? chart.getDataURL({ type: "png", pixelRatio: 2, backgroundColor: env?.tokens.bg }) : null),
    resetZoom: () => !chart?.isDisposed() && chart?.dispatchAction({ type: "dataZoom", start: 0, end: 100 }),
  }), [chart, env]);

  // Create the chart once the container exists and the tokens are known; recreate when the look or renderer changes.
  useEffect(() => {
    const el = host.current;
    if (!el || !env || !wantsChart) return;
    let disposed = false;
    let instance: ECharts | null = null;
    let observer: ResizeObserver | null = null;
    void import("./echarts-setup").then(({ echarts }) => {
      if (disposed) return;
      const palette = colorKey ? colorKey.split(",") : env.palette;
      const name = themeName(env.tokens, palette);
      echarts.registerTheme(name, buildTheme(env.tokens, palette));
      instance = echarts.init(el, name, { renderer });
      observer = new ResizeObserver(() => {
        if (instance && !instance.isDisposed()) instance.resize();
      });
      observer.observe(el);
      setChart(instance);
      ready.current?.(instance);
    });
    return () => {
      disposed = true;
      observer?.disconnect();
      instance?.dispose();
      setChart(null);
      ready.current?.(null);
    };
    // env.key covers tokens and palette; colorKey covers the per-chart override.
  }, [envKey, colorKey, renderer, wantsChart]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!chart || chart.isDisposed() || !option) return;
    chart.setOption(colorKey ? { color: colorKey.split(","), ...option } : option, { notMerge: true, lazyUpdate: true });
  }, [chart, option, colorKey]);

  useEffect(() => {
    if (!chart || eventNames === "") return;
    const names = eventNames.split(",");
    const bound = names.map((n) => {
      const fn = (p: unknown) => (handlers.current?.[n] as ((p: unknown, c: ECharts) => void) | undefined)?.(p, chart);
      chart.on(n, fn);
      return [n, fn] as const;
    });
    return () => {
      if (!chart.isDisposed()) bound.forEach(([n, fn]) => chart.off(n, fn));
    };
  }, [chart, eventNames]);

  if (error) return <div className={`${MESSAGE} text-[var(--err)] ${className ?? ""}`} style={style}>{error}</div>;
  if (option === null && !loading) return <div className={`${MESSAGE} ${className ?? ""}`} style={style}>{empty ?? "No data"}</div>;

  return (
    <div className={`relative h-full w-full min-h-0 min-w-0 ${className ?? ""}`} style={style}>
      {wantsChart && <div ref={host} role="img" aria-label={ariaLabel ?? "Chart"} className="absolute inset-0" />}
      {loading && (
        <div className="absolute inset-0 flex items-center justify-center bg-[color-mix(in_srgb,var(--panel)_60%,transparent)]">
          <Spinner size={18} />
        </div>
      )}
    </div>
  );
}
