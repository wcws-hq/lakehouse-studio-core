// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState, type ReactNode } from "react";
import { Eye, Minus, Plus, X } from "lucide-react";
import { Badge, Button, Dialog, EmptyState, IconButton, IconTile, Input, Select, Tabs } from "@/components/shell";
import { SCALES, paletteColor, scaleColors, useChartPalette, vizPalette, type ScaleId } from "@/components/charts";
import { ColumnGlyph } from "@/components/grid";
import type { Agg, ExecResult, Viz, VizConfig, VizType } from "../types";
import VizChart from "./VizChart";
import { PalettePicker } from "./PalettePicker";
import { VIZ_LOOK } from "./vizLook";
import { AGGS, VIZ_TYPES, aggTitle, buildCategoryData, buildScatterData, buildPie, columnKind, defaultConfig } from "./model";

type Result = Pick<ExecResult, "columns" | "rows">;
type TabId = "general" | "x" | "y" | "series" | "colors" | "labels";

const TABS: Record<VizType, { id: TabId; label: string }[]> = {
  bar: [{ id: "general", label: "General" }, { id: "x", label: "X axis" }, { id: "y", label: "Y axis" }, { id: "series", label: "Series" }, { id: "colors", label: "Colors" }, { id: "labels", label: "Data labels" }],
  line: [{ id: "general", label: "General" }, { id: "x", label: "X axis" }, { id: "y", label: "Y axis" }, { id: "series", label: "Series" }, { id: "colors", label: "Colors" }, { id: "labels", label: "Data labels" }],
  area: [{ id: "general", label: "General" }, { id: "x", label: "X axis" }, { id: "y", label: "Y axis" }, { id: "series", label: "Series" }, { id: "colors", label: "Colors" }, { id: "labels", label: "Data labels" }],
  scatter: [{ id: "general", label: "General" }, { id: "x", label: "X axis" }, { id: "y", label: "Y axis" }, { id: "colors", label: "Colors" }],
  bubble: [{ id: "general", label: "General" }, { id: "x", label: "X axis" }, { id: "y", label: "Y axis" }, { id: "colors", label: "Colors" }],
  pie: [{ id: "general", label: "General" }, { id: "colors", label: "Colors" }, { id: "labels", label: "Data labels" }],
  histogram: [{ id: "general", label: "General" }, { id: "x", label: "X axis" }, { id: "y", label: "Y axis" }, { id: "colors", label: "Colors" }, { id: "labels", label: "Data labels" }],
  heatmap: [{ id: "general", label: "General" }, { id: "colors", label: "Colors" }],
  counter: [{ id: "general", label: "General" }],
  box: [{ id: "general", label: "General" }, { id: "x", label: "X axis" }, { id: "y", label: "Y axis" }, { id: "colors", label: "Colors" }],
  cohort: [{ id: "general", label: "General" }, { id: "colors", label: "Colors" }],
  combo: [{ id: "general", label: "General" }, { id: "x", label: "X axis" }, { id: "y", label: "Y axis" }, { id: "series", label: "Series" }, { id: "colors", label: "Colors" }, { id: "labels", label: "Data labels" }],
  funnel: [{ id: "general", label: "General" }, { id: "colors", label: "Colors" }, { id: "labels", label: "Data labels" }],
  map: [{ id: "general", label: "General" }, { id: "colors", label: "Colors" }],
  pivot: [{ id: "general", label: "General" }],
  sankey: [{ id: "general", label: "General" }, { id: "colors", label: "Colors" }],
  sunburst: [{ id: "general", label: "General" }, { id: "colors", label: "Colors" }],
  wordcloud: [{ id: "general", label: "General" }, { id: "colors", label: "Colors" }],
};

const LEGEND = [
  { value: "auto", label: "Automatic (Flexible)" }, { value: "right", label: "Right" }, { value: "bottom", label: "Bottom" }, { value: "hidden", label: "Hidden" },
] as const;

function Label({ children }: { children: ReactNode }) {
  return <div className="mb-1.5 text-[13px] font-semibold">{children}</div>;
}

function Check({ checked, onChange, children }: { checked: boolean; onChange: (v: boolean) => void; children: ReactNode }) {
  return (
    <label className="flex cursor-pointer items-center gap-2.5">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="size-4 cursor-pointer" />
      <span>{children}</span>
    </label>
  );
}

/** The types whose columns have their own roles (not an X and Y), each laid out by `ownGeneral`. */
const OWN_GENERAL: VizType[] = ["box", "cohort", "funnel", "map", "pivot", "sankey", "sunburst", "wordcloud"];
/** Types that look alike enough to keep the picked columns when switching between them. */
const LEGACY_TYPES: VizType[] = ["bar", "line", "area", "pie", "scatter", "bubble", "histogram", "heatmap", "counter"];
const CARTESIAN_TYPES: VizType[] = ["bar", "line", "area", "combo"];
/** Types whose colors are one palette and a scale, with no per series colors to pick. */
const NO_SERIES_COLORS: VizType[] = ["cohort", "map", "pivot", "sankey", "sunburst", "wordcloud"];

type ColumnOption = { value: string; label: ReactNode };

/** One labelled column dropdown. `optional` adds a clear button once a column is chosen. */
function Pick({ label, value, onChange, options, optional }: { label: string; value: string | null | undefined; onChange: (v: string | null) => void; options: ColumnOption[]; optional?: boolean }) {
  return (
    <div>
      <Label>{label}</Label>
      <div className="flex gap-2">
        <Select value={value} onChange={(v) => onChange(v)} options={options} placeholder="Choose column..." className="min-w-0 flex-1" aria-label={label} />
        {optional && value && <IconButton label={`Clear ${label.toLowerCase()}`} icon={<X />} onClick={() => onChange(null)} />}
      </div>
    </div>
  );
}

/** A list of one to a few column dropdowns that can grow and shrink (pivot rows, sunburst levels). */
function ColumnList({ label, values, onChange, options, min, max }: { label: string; values: string[]; onChange: (v: string[]) => void; options: ColumnOption[]; min: number; max: number }) {
  return (
    <div>
      <Label>{label}</Label>
      <div className="flex flex-col gap-2">
        {values.map((v, i) => (
          <div key={i} className="flex items-center gap-2">
            <Select value={v} onChange={(n) => onChange(values.map((o, k) => (k === i ? n : o)))} options={options} className="min-w-0 flex-1" aria-label={`${label} ${i + 1}`} />
            {values.length > min && <IconButton label={`Remove ${label.toLowerCase()} ${i + 1}`} icon={<Minus />} onClick={() => onChange(values.filter((_, k) => k !== i))} />}
          </div>
        ))}
        {values.length < max && options.length > 0 && (
          <Button size="sm" variant="ghost" icon={<Plus />} className="w-fit" onClick={() => onChange([...values, (options.find((o) => !values.includes(o.value)) ?? options[0]).value])}>Add column</Button>
        )}
      </div>
    </div>
  );
}

export default function VizEditor({ initial, type: initialType, name, result, onSave, onCancel }: {
  initial: VizConfig | null; type: VizType; name: string; result: Result; onSave: (v: Pick<Viz, "type" | "config" | "name">) => void; onCancel: () => void;
}) {
  const [type, setType] = useState<VizType>(initialType);
  const [cfg, setCfg] = useState<VizConfig>(() => initial ?? defaultConfig(initialType, result.columns));
  const [tab, setTab] = useState<TabId>("general");
  const patch = (p: Partial<VizConfig>) => setCfg((c) => ({ ...c, ...p }));
  const tabs = TABS[type];
  const activeTab = tabs.some((t) => t.id === tab) ? tab : "general";

  const colOptions = useMemo(() => result.columns.map((c) => ({ value: c.name, label: <span className="flex items-center gap-2"><ColumnGlyph type={c.type} />{c.name}</span> })), [result.columns]);
  const numericOptions = useMemo(() => colOptions.filter((_, i) => columnKind(result.columns[i]) === "number" || type === "pie" || type === "counter" || type === "heatmap" || type === "pivot"), [colOptions, result.columns, type]);
  const numberOptions = useMemo(() => colOptions.filter((_, i) => columnKind(result.columns[i]) === "number"), [colOptions, result.columns]);

  function changeType(next: VizType) {
    setType(next);
    setCfg((c) => {
      const fresh = defaultConfig(next, result.columns);
      const carry = { palette: c.palette, colors: c.colors, series: c.series };
      const family = (LEGACY_TYPES.includes(type) && LEGACY_TYPES.includes(next)) || (CARTESIAN_TYPES.includes(type) && CARTESIAN_TYPES.includes(next));
      if (!family) return { ...fresh, ...carry };
      // keep what the user already picked when the new type understands it
      const kept = c.x ? result.columns.find((col) => col.name === c.x) : undefined;
      const needsNumericX = next === "scatter" || next === "bubble" || next === "histogram";
      const needsCategoryX = next === "pie" || next === "heatmap";
      return { ...fresh, ...carry, x: kept && (!needsNumericX || columnKind(kept) === "number") && (!needsCategoryX || columnKind(kept) === "text") ? kept.name : fresh.x, ys: c.ys.length > 0 && next !== "histogram" ? c.ys.slice(0, CARTESIAN_TYPES.includes(next) ? 10 : 1) : fresh.ys, group: next === "pie" || next === "histogram" || next === "counter" || next === "combo" ? null : c.group ?? fresh.group };
    });
  }

  const seriesKeys = useMemo(() => {
    if (type === "scatter" || type === "bubble") return buildScatterData(cfg, result).map((g) => ({ key: g.key, label: g.label }));
    if (type === "pie") return buildPie({ ...cfg, series: {} }, result).map((d) => ({ key: d.name, label: d.name }));
    if (type === "histogram") return [{ key: "count", label: "Count" }];
    if (type === "combo") return cfg.ys.map((y) => ({ key: aggTitle(y.agg, y.column), label: aggTitle(y.agg, y.column) }));
    if (type === "box") return cfg.ys[0] ? [{ key: cfg.ys[0].column, label: cfg.ys[0].column }] : [];
    if (type === "funnel") return cfg.x && cfg.ys[0] ? buildCategoryData({ ...cfg, group: null, ys: cfg.ys.slice(0, 1), series: {} }, result).rows.slice(0, 30).map((r) => ({ key: String(r.x), label: String(r.x) })) : [];
    if (NO_SERIES_COLORS.includes(type)) return [];
    return buildCategoryData({ ...cfg, series: {} }, result).series.map((s) => ({ key: s.key, label: s.key }));
  }, [cfg, result, type]);

  const setY = (i: number, p: Partial<{ column: string; agg: Agg }>) => patch({ ys: cfg.ys.map((y, k) => (k === i ? { ...y, ...p } : y)) });
  const multiY = type === "bar" || type === "line" || type === "area" || type === "combo";

  const legacyGeneral = (
    <div className="flex flex-col gap-4">
      {type === "bar" && <Check checked={cfg.horizontal} onChange={(v) => patch({ horizontal: v })}>Horizontal chart</Check>}
      {type !== "counter" && (
        <div>
          <Label>{type === "pie" ? "Slice labels" : "X column"}</Label>
          <Select value={cfg.x} onChange={(v) => patch({ x: v })} options={colOptions} placeholder="Choose column..." className="w-full" aria-label={type === "pie" ? "Slice labels" : "X column"} />
        </div>
      )}
      {type === "heatmap" && (
        <div>
          <Label>Y column</Label>
          <Select value={cfg.group} onChange={(v) => patch({ group: v })} options={colOptions} placeholder="Choose column..." className="w-full" aria-label="Y column" />
        </div>
      )}
      {type !== "histogram" && (
        <div>
          <Label>{type === "pie" ? "Slice sizes" : type === "heatmap" ? "Color column" : type === "counter" ? "Value column" : multiY ? "Y columns" : "Y column"}</Label>
          <div className="flex flex-col gap-2">
            {cfg.ys.map((y, i) => (
              <div key={i} className="flex items-center gap-2">
                <Select value={y.column} onChange={(v) => setY(i, { column: v })} options={numericOptions.length > 0 ? numericOptions : colOptions} className="min-w-0 flex-1" aria-label="Y column" />
                {type !== "scatter" && type !== "bubble" && (
                  <Select value={y.agg} onChange={(v) => setY(i, { agg: v })} options={AGGS.map((a) => ({ value: a.value, label: a.label })).filter((a) => type === "counter" || type === "pie" || a.value !== "first")} className="w-[150px]" aria-label="Aggregation" />
                )}
                {multiY && cfg.ys.length > 1 && <IconButton label="Remove column" icon={<Minus />} onClick={() => patch({ ys: cfg.ys.filter((_, k) => k !== i) })} />}
              </div>
            ))}
            {(multiY || cfg.ys.length === 0) && (
              <Button size="sm" variant="ghost" icon={<Plus />} className="w-fit" onClick={() => patch({ ys: [...cfg.ys, { column: (numericOptions[0]?.value ?? result.columns[0]?.name) as string, agg: "sum" }] })}>Add column</Button>
            )}
          </div>
        </div>
      )}
      {(type === "bar" || type === "line" || type === "area" || type === "scatter" || type === "bubble") && (
        <div>
          <Label>Group by</Label>
          <div className="flex gap-2">
            <Select value={cfg.group} onChange={(v) => patch({ group: v })} options={colOptions} placeholder="Choose column..." className="min-w-0 flex-1" aria-label="Group by" />
            {cfg.group && <IconButton label="Clear group by" icon={<X />} onClick={() => patch({ group: null })} />}
          </div>
        </div>
      )}
      {type === "bubble" && (
        <div>
          <Label>Bubble size column</Label>
          <Select value={cfg.size} onChange={(v) => patch({ size: v })} options={colOptions.filter((_, i) => columnKind(result.columns[i]) === "number")} placeholder="Choose column..." className="w-full" aria-label="Bubble size column" />
        </div>
      )}
      {type === "histogram" && (
        <div>
          <Label>Number of bins</Label>
          <Input type="number" min={1} max={200} value={cfg.bins} onChange={(e) => patch({ bins: Number(e.target.value) })} wrapperClassName="w-full" aria-label="Number of bins" />
        </div>
      )}
      {type !== "counter" && type !== "heatmap" && type !== "histogram" && (
        <div>
          <Label>Legend placement</Label>
          <Select value={cfg.legend} onChange={(v) => patch({ legend: v })} options={LEGEND.map((l) => ({ value: l.value, label: l.label }))} className="w-full" aria-label="Legend placement" />
        </div>
      )}
      {(type === "bar" || type === "line" || type === "area") && (
        <>
          <div>
            <Label>Legend items order</Label>
            <Select value={cfg.legendOrder} onChange={(v) => patch({ legendOrder: v })} options={[{ value: "normal", label: "Normal" }, { value: "reverse", label: "Reversed" }]} className="w-full" aria-label="Legend items order" />
          </div>
          {(type === "bar" || type === "area") && (
            <div>
              <Label>Stacking</Label>
              <Select value={cfg.stacking} onChange={(v) => patch({ stacking: v })} options={[{ value: "stack", label: "Stack" }, { value: "group", label: type === "bar" ? "Group" : "Overlay" }]} className="w-full" aria-label="Stacking" />
            </div>
          )}
          <Check checked={cfg.normalize} onChange={(v) => patch({ normalize: v })}>Normalize values to percentage</Check>
          <div>
            <Label>Missing and NULL values</Label>
            <Select value={cfg.missing} onChange={(v) => patch({ missing: v })} options={[{ value: "zero", label: "Convert to 0 and display in chart" }, { value: "gap", label: "Leave as gaps" }]} className="w-full" aria-label="Missing and NULL values" />
          </div>
        </>
      )}
      {type === "counter" && (
        <div>
          <Label>Counter label</Label>
          <Input value={cfg.counterLabel} onChange={(e) => patch({ counterLabel: e.target.value })} placeholder="Defaults to the column name" wrapperClassName="w-full" aria-label="Counter label" />
        </div>
      )}
    </div>
  );

  const setValue = (p: Partial<{ column: string; agg: Agg }>) => patch({ ys: [{ column: cfg.ys[0]?.column ?? "", agg: cfg.ys[0]?.agg ?? "sum", ...p }] });
  const valuePick = (label: string, optional = false) => (
    <Pick label={label} optional={optional} value={cfg.ys[0]?.column} options={numberOptions} onChange={(v) => (v === null ? patch({ ys: [] }) : setValue({ column: v }))} />
  );

  /** The General tab of the types whose columns have their own roles. */
  function ownGeneral(): ReactNode {
    switch (type) {
      case "box": return (
        <div className="flex flex-col gap-4">
          <Pick label="Category column (optional)" optional value={cfg.x} options={colOptions} onChange={(v) => patch({ x: v })} />
          {valuePick("Value column")}
          <Check checked={cfg.outliers !== false} onChange={(v) => patch({ outliers: v })}>Show outliers</Check>
        </div>
      );
      case "cohort": return (
        <div className="flex flex-col gap-4">
          <Pick label="Date (bucket)" value={cfg.x} options={colOptions} onChange={(v) => patch({ x: v })} />
          <Pick label="Stage" value={cfg.group} options={numberOptions} onChange={(v) => patch({ group: v })} />
          <Pick label="Bucket population size" optional value={cfg.size} options={numberOptions} onChange={(v) => patch({ size: v })} />
          {valuePick("Stage value")}
          <div>
            <Label>Time interval</Label>
            <Select value={cfg.interval ?? "month"} onChange={(v) => patch({ interval: v })} options={[{ value: "day", label: "Daily" }, { value: "week", label: "Weekly" }, { value: "month", label: "Monthly" }]} className="w-full" aria-label="Time interval" />
          </div>
          <div>
            <Label>Mode</Label>
            <Select value={cfg.missing} onChange={(v) => patch({ missing: v })} options={[{ value: "zero", label: "Fill gaps with zeros" }, { value: "gap", label: "Show data as is" }]} className="w-full" aria-label="Mode" />
          </div>
          <Check checked={cfg.normalize} onChange={(v) => patch({ normalize: v })}>Normalize values to percentage</Check>
        </div>
      );
      case "funnel": return (
        <div className="flex flex-col gap-4">
          <Pick label="Step column" value={cfg.x} options={colOptions} onChange={(v) => patch({ x: v })} />
          {valuePick("Value column")}
          <p className="text-[12px] text-[var(--muted)]">Rows with the same step add up.</p>
        </div>
      );
      case "map": return (
        <div className="flex flex-col gap-4">
          <div>
            <Label>Map type</Label>
            <Select value={cfg.mapMode ?? "points"} onChange={(v) => patch({ mapMode: v })} options={[{ value: "points", label: "Markers" }, { value: "choropleth", label: "Regions (choropleth)" }]} className="w-full" aria-label="Map type" />
          </div>
          {cfg.mapMode === "choropleth" ? (
            <>
              <div>
                <Label>Map</Label>
                <Select value={cfg.geometry ?? "world"} onChange={(v) => patch({ geometry: v })} options={[{ value: "world", label: "Countries" }, { value: "us-states", label: "US states" }]} className="w-full" aria-label="Map" />
              </div>
              <Pick label="Region column" value={cfg.x} options={colOptions} onChange={(v) => patch({ x: v })} />
              {valuePick("Value column")}
              <p className="text-[12px] text-[var(--muted)]">Regions match by name, 2 letter or 3 letter code. Rows for the same region add up.</p>
            </>
          ) : (
            <>
              <Pick label="Latitude column" value={cfg.lat} options={numberOptions} onChange={(v) => patch({ lat: v })} />
              <Pick label="Longitude column" value={cfg.lon} options={numberOptions} onChange={(v) => patch({ lon: v })} />
              <Pick label="Label column (optional)" optional value={cfg.x} options={colOptions} onChange={(v) => patch({ x: v })} />
              {valuePick("Value column (optional)", true)}
            </>
          )}
        </div>
      );
      case "pivot": return (
        <div className="flex flex-col gap-4">
          <ColumnList label="Rows" values={cfg.pivotRows ?? []} onChange={(v) => patch({ pivotRows: v })} options={colOptions} min={0} max={3} />
          <ColumnList label="Columns" values={cfg.pivotCols ?? []} onChange={(v) => patch({ pivotCols: v })} options={colOptions} min={0} max={2} />
          <div>
            <Label>Cell value</Label>
            <div className="flex items-center gap-2">
              <Select value={cfg.ys[0]?.column} onChange={(v) => setValue({ column: v })} options={numericOptions.length > 0 ? numericOptions : colOptions} placeholder="Choose column..." className="min-w-0 flex-1" aria-label="Cell value column" />
              <Select value={cfg.ys[0]?.agg ?? "sum"} onChange={(v) => setValue({ agg: v })} options={AGGS.map((a) => ({ value: a.value, label: a.label }))} className="w-[150px]" aria-label="Aggregation" />
            </div>
          </div>
          <Check checked={cfg.pivotTotals ?? false} onChange={(v) => patch({ pivotTotals: v })}>Show totals</Check>
        </div>
      );
      case "sankey": return (
        <div className="flex flex-col gap-4">
          <Pick label="Source column" value={cfg.x} options={colOptions} onChange={(v) => patch({ x: v })} />
          <Pick label="Target column" value={cfg.group} options={colOptions} onChange={(v) => patch({ group: v })} />
          {valuePick("Value column")}
          <p className="text-[12px] text-[var(--muted)]">Flows between the same two steps add up. A flow that loops back to an earlier step is left out.</p>
        </div>
      );
      case "sunburst": return (
        <div className="flex flex-col gap-4">
          <ColumnList label="Hierarchy levels" values={cfg.levels ?? []} onChange={(v) => patch({ levels: v })} options={colOptions} min={1} max={3} />
          {valuePick("Value column")}
          <p className="text-[12px] text-[var(--muted)]">The first level is the center ring. Rows with the same path add up.</p>
        </div>
      );
      case "wordcloud": return (
        <div className="flex flex-col gap-4">
          <Pick label="Words column" value={cfg.x} options={colOptions} onChange={(v) => patch({ x: v })} />
          {valuePick("Frequency column (optional)", true)}
          <p className="text-[12px] text-[var(--muted)]">{cfg.ys.length > 0 ? "Each row is one word or phrase, sized by its frequency." : "Without a frequency column, every cell is split into words and each word is counted."}</p>
          <div className="grid grid-cols-2 gap-3">
            <div><Label>Shortest word</Label><Input type="number" min={1} value={cfg.minLength ?? 1} onChange={(e) => patch({ minLength: Number(e.target.value) })} wrapperClassName="w-full" aria-label="Shortest word" /></div>
            <div><Label>Least frequency</Label><Input type="number" min={1} value={cfg.minFrequency ?? 1} onChange={(e) => patch({ minFrequency: Number(e.target.value) })} wrapperClassName="w-full" aria-label="Least frequency" /></div>
          </div>
        </div>
      );
      default: return null;
    }
  }
  const general = OWN_GENERAL.includes(type) ? ownGeneral() : legacyGeneral;

  const xAxis = (
    <div className="flex flex-col gap-4">
      {(type === "bar" || type === "line" || type === "area") && (
        <div>
          <Label>Scale</Label>
          <Select value={cfg.xAxis.scale} onChange={(v) => patch({ xAxis: { ...cfg.xAxis, scale: v } })}
            options={[{ value: "auto", label: "Automatic" }, { value: "categorical", label: "Categorical" }, { value: "linear", label: "Linear" }]} className="w-full" aria-label="X axis scale" />
        </div>
      )}
      <div><Label>Name</Label><Input value={cfg.xAxis.name} onChange={(e) => patch({ xAxis: { ...cfg.xAxis, name: e.target.value } })} placeholder={cfg.x ?? ""} wrapperClassName="w-full" aria-label="X axis name" /></div>
      {(type === "bar" || type === "line" || type === "area" || type === "histogram") && <Check checked={!cfg.xAxis.hideLabels} onChange={(v) => patch({ xAxis: { ...cfg.xAxis, hideLabels: !v } })}>Show labels</Check>}
      {type !== "box" && type !== "combo" && <Check checked={cfg.xAxis.hide} onChange={(v) => patch({ xAxis: { ...cfg.xAxis, hide: v } })}>Hide axis</Check>}
    </div>
  );

  const yAxis = (
    <div className="flex flex-col gap-4">
      <div>
        <Label>Scale</Label>
        <Select value={cfg.yAxis.scale} onChange={(v) => patch({ yAxis: { ...cfg.yAxis, scale: v } })}
          options={[{ value: "auto", label: "Automatic (Linear)" }, { value: "linear", label: "Linear" }, { value: "log", label: "Logarithmic" }]} className="w-full" aria-label="Y axis scale" />
      </div>
      <div><Label>Name</Label><Input value={cfg.yAxis.name} onChange={(e) => patch({ yAxis: { ...cfg.yAxis, name: e.target.value } })} wrapperClassName="w-full" aria-label="Y axis name" /></div>
      <div className="grid grid-cols-2 gap-3">
        <div><Label>Start value</Label><Input type="number" value={cfg.yAxis.min} onChange={(e) => patch({ yAxis: { ...cfg.yAxis, min: e.target.value } })} placeholder="Automatic" wrapperClassName="w-full" aria-label="Y axis start value" /></div>
        <div><Label>End value</Label><Input type="number" value={cfg.yAxis.max} onChange={(e) => patch({ yAxis: { ...cfg.yAxis, max: e.target.value } })} placeholder="Automatic" wrapperClassName="w-full" aria-label="Y axis end value" /></div>
      </div>
      {type !== "box" && type !== "combo" && <Check checked={cfg.yAxis.hide} onChange={(v) => patch({ yAxis: { ...cfg.yAxis, hide: v } })}>Hide axis</Check>}
    </div>
  );

  const setSeriesKind = (key: string, v: "auto" | "bar" | "line" | "area") => {
    const next = { ...cfg.seriesKind };
    if (v === "auto") delete next[key]; else next[key] = v;
    patch({ seriesKind: next });
  };
  const setSeriesAxis = (key: string, v: "auto" | "left" | "right") => {
    const next = { ...cfg.seriesAxis };
    if (v === "auto") delete next[key]; else next[key] = v;
    patch({ seriesAxis: next });
  };

  const seriesTab = (
    <div className="flex flex-col gap-2">
      {type !== "combo" && <div className="grid grid-cols-[28px_1fr] gap-2 text-[12px] text-[var(--muted)]"><span>Order</span><span>Label</span></div>}
      {seriesKeys.map((s, i) => type === "combo" ? (
        <div key={s.key} className="flex flex-col gap-2 rounded-lg border border-[var(--line)] p-3">
          <div className="mono truncate text-[12px] text-[var(--muted)]">{s.key}</div>
          <Input value={cfg.series[s.key] ?? ""} placeholder={s.key} onChange={(e) => patch({ series: { ...cfg.series, [s.key]: e.target.value } })} wrapperClassName="w-full" aria-label={`Label of ${s.key}`} />
          <div className="grid grid-cols-2 gap-2">
            <Select value={cfg.seriesKind?.[s.key] ?? "auto"} onChange={(v) => setSeriesKind(s.key, v)} options={[{ value: "auto", label: "Type: automatic" }, { value: "bar", label: "Type: bar" }, { value: "line", label: "Type: line" }, { value: "area", label: "Type: area" }]} className="min-w-0" aria-label={`Type of ${s.key}`} />
            <Select value={cfg.seriesAxis?.[s.key] ?? "auto"} onChange={(v) => setSeriesAxis(s.key, v)} options={[{ value: "auto", label: "Axis: automatic" }, { value: "left", label: "Axis: left" }, { value: "right", label: "Axis: right" }]} className="min-w-0" aria-label={`Y axis of ${s.key}`} />
          </div>
        </div>
      ) : (
        <div key={s.key} className="grid grid-cols-[28px_1fr] items-center gap-2">
          <span className="tnum text-[var(--muted)]">{i + 1}</span>
          <Input value={cfg.series[s.key] ?? ""} placeholder={s.key} onChange={(e) => patch({ series: { ...cfg.series, [s.key]: e.target.value } })} wrapperClassName="w-full" aria-label={`Label of ${s.key}`} />
        </div>
      ))}
      {seriesKeys.length === 0 && <div className="text-[var(--muted)]">Choose columns on the General tab to see the series.</div>}
    </div>
  );

  const themeColors = useChartPalette();
  const effective = vizPalette(cfg.palette) ?? themeColors;
  const scaleOptions = Object.entries(SCALES).map(([id, def]) => ({
    value: id as ScaleId,
    label: <span className="flex items-center gap-3"><span className="min-w-0 flex-1 truncate">{def.label}</span><span className="h-3 w-24 shrink-0 rounded-sm" style={{ background: `linear-gradient(to right, ${scaleColors(id, 7).join(",")})` }} /></span>,
  }));
  const heatmapColors = (
    <div className="flex flex-col gap-4">
      <div>
        <Label>Color scale</Label>
        <Select value={(cfg.scale && cfg.scale in SCALES ? cfg.scale : "blues") as ScaleId} onChange={(scale) => patch({ scale })} options={scaleOptions} className="w-full" aria-label="Color scale" />
      </div>
      {type === "cohort" && <Check checked={cfg.heatLabels !== false} onChange={(v) => patch({ heatLabels: v })}>Show cell values</Check>}
      {type === "heatmap" && <Check checked={cfg.heatLabels !== false} onChange={(v) => patch({ heatLabels: v })}>Show cell values</Check>}
    </div>
  );
  const colorsTab = type === "heatmap" || type === "cohort" || type === "map" ? heatmapColors : (
    <div className="flex flex-col gap-4">
      <div>
        <Label>Color palette</Label>
        <PalettePicker value={cfg.palette} onChange={(palette) => patch({ palette: palette === "default" ? undefined : palette })} />
      </div>
      {seriesKeys.length > 0 || !NO_SERIES_COLORS.includes(type) ? <div className="flex flex-col gap-2">
        <Label>Series colors</Label>
        {seriesKeys.map((s, i) => (
          <div key={s.key} className="flex items-center gap-3">
            <input type="color" aria-label={`Color of ${s.label}`} value={cfg.colors[s.key] ?? paletteColor(effective, i)}
              onChange={(e) => patch({ colors: { ...cfg.colors, [s.key]: e.target.value } })} className="size-7 cursor-pointer rounded-md border border-[var(--control-border)] bg-transparent p-0.5" />
            <span className="min-w-0 flex-1 truncate">{s.label}</span>
            <span className="mono text-[12px] text-[var(--muted)]">{cfg.colors[s.key] ? cfg.colors[s.key] : "Automatic"}</span>
            {cfg.colors[s.key] && <Button size="sm" variant="link" onClick={() => { const next = { ...cfg.colors }; delete next[s.key]; patch({ colors: next }); }}>Reset</Button>}
          </div>
        ))}
        {seriesKeys.length === 0 && <div className="text-[var(--muted)]">Choose columns on the General tab to see the series.</div>}
      </div> : null}
    </div>
  );

  const labelsTab = <Check checked={cfg.labels} onChange={(v) => patch({ labels: v })}>Show data labels</Check>;

  const panels: Record<TabId, ReactNode> = { general, x: xAxis, y: yAxis, series: seriesTab, colors: colorsTab, labels: labelsTab };
  const configured = ((): boolean => {
    const hasValue = cfg.ys.length > 0;
    switch (type) {
      case "counter": case "box": return hasValue;
      case "histogram": case "wordcloud": return !!cfg.x;
      case "cohort": return !!cfg.x && !!cfg.group && hasValue && (!cfg.normalize || !!cfg.size);
      case "map": return cfg.mapMode === "choropleth" ? !!cfg.x && hasValue : !!cfg.lat && !!cfg.lon;
      case "pivot": return (cfg.pivotRows ?? []).length + (cfg.pivotCols ?? []).length > 0 && hasValue;
      case "sankey": return !!cfg.x && !!cfg.group && hasValue;
      case "sunburst": return (cfg.levels ?? []).length > 0 && hasValue;
      default: return !!cfg.x && hasValue;
    }
  })();
  const TypeIcon = VIZ_LOOK[type].icon;

  return (
    <Dialog title="Visualization editor" description="Pick a chart type, map the columns and style it. The preview updates as you go." width={1240} dismissOnBackdrop={false} onClose={onCancel}
      footer={<><Button onClick={onCancel}>Cancel</Button><Button variant="primary" disabled={!configured} onClick={() => onSave({ type, config: cfg, name })}>Save</Button></>}>
      <div className="flex max-h-[calc(76vh-190px)] flex-col gap-4 overflow-auto md:h-[min(560px,calc(76vh-190px))] md:flex-row md:gap-6 md:overflow-visible">
        <div className="flex w-full min-w-0 shrink-0 flex-col md:w-[420px]">
          <div>
            <Label>Visualization type</Label>
            <Select value={type} onChange={changeType} className="w-full" aria-label="Visualization type"
              options={VIZ_TYPES.map((t) => {
                const { icon: Glyph, hue: h } = VIZ_LOOK[t.type];
                return { value: t.type, label: <span className="flex items-center gap-2"><IconTile icon={<Glyph />} hue={h} size="sm" />{t.label}</span> };
              })} />
          </div>
          <Tabs className="mt-4" tabs={tabs.map((t) => ({ value: t.id, label: t.label }))} value={activeTab} onChange={setTab} />
          <div className="min-h-0 flex-1 overflow-auto py-4 pr-1">{panels[activeTab]}</div>
        </div>
        <div className="flex h-[420px] min-w-0 shrink-0 flex-col overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)] md:h-auto md:min-h-0 md:flex-1 md:shrink">
          <div className="flex h-10 shrink-0 items-center gap-2 border-b border-[var(--divider)] px-3">
            <Eye size={14} className="text-[var(--muted)]" />
            <span className="font-semibold">Preview</span>
            <Badge tone="info" icon={<TypeIcon />}>{VIZ_TYPES.find((t) => t.type === type)?.label}</Badge>
          </div>
          <div className="min-h-0 flex-1 p-3">
            {configured
              ? <VizChart type={type} config={cfg} result={result} actions={false} />
              : <div className="grid h-full place-items-center"><EmptyState compact art="chart" title="Choose columns to preview" description="Pick the columns on the General tab." /></div>}
          </div>
        </div>
      </div>
    </Dialog>
  );
}
