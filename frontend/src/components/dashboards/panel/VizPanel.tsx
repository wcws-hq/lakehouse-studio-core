// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ArrowUpDown, Table2 } from "lucide-react";
import { useChartPalette } from "@/components/charts";
import { IconButton, Select } from "@/components/shell";
import { ChartIcon } from "../charts/ChartIcon";
import { CHART_LABELS, defaultFormat, emptyViz, requiredEncodings } from "../charts/defaults";
import type { ChartType, ColorScheme, DataStates, Dataset, FieldRef, SeriesKind, TableColumn, Viz, Widget } from "../types";
import EncodingSlot from "./EncodingSlot";
import type { FieldChoice } from "./FieldPicker";
import { CheckRow, PANEL_INPUT, Section, Switch, columnKinds } from "./ui";

const CHART_ORDER: ChartType[] = ["area", "bar", "box", "cohort", "combo", "counter", "funnel", "heatmap", "histogram", "line", "map", "pie", "pivot", "sankey", "scatter", "sunburst", "table", "treemap", "wordcloud"];
const SCHEMES: { value: ColorScheme; label: string }[] = [
  { value: "blues", label: "Blues" }, { value: "greens", label: "Greens" }, { value: "heat", label: "Heat" }, { value: "viridis", label: "Viridis" }, { value: "diverging", label: "Diverging" },
];
const CARTESIAN: ChartType[] = ["bar", "line", "area", "combo", "scatter", "heatmap", "histogram", "funnel"];
const AXIS_TITLES: ChartType[] = [...CARTESIAN, "box"];
/** Charts with no tooltip fields, labels, legend or series colors of their own. */
const PLAIN: ChartType[] = ["box", "treemap", "sankey", "wordcloud"];
/** Charts whose series take their colors from the palette or a scheme, so the series color pickers do not apply. */
const NO_SERIES_COLORS: ChartType[] = ["pie", "treemap", "sankey", "cohort", "wordcloud"];

/** Encoding slot titles per chart type: [x, y, color]. */
function slotTitles(chart: ChartType): [string, string, string] {
  switch (chart) {
    case "pie": return ["Angle", "Value", "Color"];
    case "box": return ["Group (optional)", "Value", "Color"];
    case "treemap": return ["Category", "Size", "Parent group (optional)"];
    case "sankey": return ["Source", "Flow", "Target"];
    case "cohort": return ["Cohort", "Value", "Period"];
    case "wordcloud": return ["Word", "Frequency", "Color"];
    default: return ["X axis", "Y axis", "Color"];
  }
}

function NumberField({ label, value, onChange, placeholder }: { label: string; value: number | null; onChange: (v: number | null) => void; placeholder?: string }) {
  return (
    <label className="flex min-w-0 flex-1 flex-col gap-1 text-[12px] text-[var(--muted)]">{label}
      <input type="number" value={value ?? ""} placeholder={placeholder} onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))} className={PANEL_INPUT} />
    </label>
  );
}

function TableColumns({ viz, columns, onChange, onPageSize }: { viz: Viz; columns: string[]; onChange: (c: TableColumn[]) => void; onPageSize: (n: number) => void }) {
  const cols: TableColumn[] = viz.columns.length > 0 ? viz.columns : columns.map((field) => ({ field, title: "", visible: true, align: "left", format: defaultFormat(), display: "text" }));
  const patch = (i: number, p: Partial<TableColumn>) => onChange(cols.map((c, j) => (j === i ? { ...c, ...p } : c)));
  return (
    <Section title="Columns">
      {cols.length === 0 && <div className="text-[var(--muted)]">Run the dataset to list its columns.</div>}
      {cols.map((c, i) => (
        <details key={c.field} className="mb-1 rounded-md border border-[var(--line)] bg-[var(--surface-2)]">
          <summary className="flex h-8 cursor-pointer items-center gap-2 px-2">
            <input type="checkbox" checked={c.visible} aria-label={`Show ${c.field}`} onClick={(e) => e.stopPropagation()} onChange={(e) => patch(i, { visible: e.target.checked })} className="size-4 accent-[var(--accent)]" />
            <span className="min-w-0 flex-1 truncate font-semibold">{c.title || c.field}</span>
          </summary>
          <div className="flex flex-col gap-2 px-2 pb-2">
            <label className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">Title
              <input value={c.title} placeholder={c.field} onChange={(e) => patch(i, { title: e.target.value })} className={PANEL_INPUT} />
            </label>
            <div className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">Align
              <Select value={c.align} onChange={(v) => patch(i, { align: v })} className="w-full" options={[{ value: "left", label: "Left" }, { value: "center", label: "Center" }, { value: "right", label: "Right" }]} />
            </div>
            <div className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">Display as
              <Select value={c.display} onChange={(v) => patch(i, { display: v })} className="w-full"
                options={[{ value: "text", label: "Text" }, { value: "bar", label: "Data bar" }, { value: "heat", label: "Heat cell" }, { value: "link", label: "Link" }, { value: "boolean", label: "Boolean" }]} />
            </div>
            <div className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">Format
              <Select value={c.format.type} onChange={(v) => patch(i, { format: { ...c.format, type: v } })} className="w-full"
                options={[{ value: "auto", label: "Automatic" }, { value: "number", label: "Number" }, { value: "percent", label: "Percent" }, { value: "currency", label: "Currency" }, { value: "date", label: "Date" }, { value: "datetime", label: "Date and time" }, { value: "text", label: "Text" }]} />
            </div>
            <div className="flex gap-2">
              <label className="flex min-w-0 flex-1 flex-col gap-1 text-[12px] text-[var(--muted)]">Decimals
                <input type="number" min={0} max={10} value={c.format.decimals ?? ""} onChange={(e) => patch(i, { format: { ...c.format, decimals: e.target.value === "" ? null : Number(e.target.value) } })} className={PANEL_INPUT} />
              </label>
              <label className="flex min-w-0 flex-1 flex-col gap-1 text-[12px] text-[var(--muted)]">Prefix
                <input value={c.format.prefix} onChange={(e) => patch(i, { format: { ...c.format, prefix: e.target.value } })} className={PANEL_INPUT} />
              </label>
              <label className="flex min-w-0 flex-1 flex-col gap-1 text-[12px] text-[var(--muted)]">Suffix
                <input value={c.format.suffix} onChange={(e) => patch(i, { format: { ...c.format, suffix: e.target.value } })} className={PANEL_INPUT} />
              </label>
            </div>
          </div>
        </details>
      ))}
      <label className="mt-2 flex flex-col gap-1 text-[12px] text-[var(--muted)]">Rows per page
        <input type="number" min={1} max={500} value={viz.page_size} onChange={(e) => onPageSize(Math.max(1, Math.min(500, Number(e.target.value) || 25)))} className={PANEL_INPUT} />
      </label>
    </Section>
  );
}

/** Configuration of a visualization widget: chart type, dataset fields for each encoding and chart specific settings. */
export default function VizPanel({ widget, datasets, states, onChange }: {
  widget: Widget;
  datasets: Dataset[];
  states: DataStates;
  onChange: (patch: Partial<Widget>) => void;
}) {
  const viz = widget.viz ?? emptyViz("bar");
  const palette = useChartPalette();
  const [xTitle, yTitle, colorTitle] = slotTitles(viz.chart);
  const dsState = widget.dataset_id ? states[widget.dataset_id] : undefined;
  const data = dsState?.status === "ok" ? dsState.data : null;
  const kinds = columnKinds(data);
  const ds = datasets.find((d) => d.id === widget.dataset_id);
  const offered = ds ? [ds] : datasets;
  const spec = requiredEncodings(viz.chart);
  const setViz = (p: Partial<Viz>) => onChange({ viz: { ...viz, ...p } });
  const pick = (c: FieldChoice) => { if (widget.dataset_id !== c.datasetId) onChange({ dataset_id: c.datasetId, viz: { ...emptyViz(viz.chart) } }); };
  const slot = { datasets: offered, states, kinds, onPick: pick };
  const one = (f: FieldRef | null) => (f ? [f] : []);

  const changeChart = (chart: ChartType) => {
    const next = { ...emptyViz(chart), x: viz.x, y: viz.y, color: viz.color, tooltip: viz.tooltip, x_title: viz.x_title, y_title: viz.y_title, columns: viz.columns, pivot_rows: viz.pivot_rows, pivot_cols: viz.pivot_cols, pivot_values: viz.pivot_values };
    if (requiredEncodings(chart).y === "one") next.y = viz.y.slice(0, 1);
    onChange({ viz: next });
  };

  return (
    <>
      <Section title="Visualization">
        <Select value={viz.chart} onChange={changeChart} className="w-full" aria-label="Visualization type"
          options={CHART_ORDER.map((c) => ({ value: c, label: <span className="flex items-center gap-2"><ChartIcon chart={c} size={16} />{CHART_LABELS[c]}</span> }))} />
        {ds && <div className="mt-3 flex items-center gap-2 text-[var(--muted)]"><Table2 size={14} /><span className="truncate" title={ds.name}>{ds.name}</span></div>}
      </Section>

      {viz.chart === "counter" && (
        <>
          <EncodingSlot title="Value" fields={viz.y.slice(0, 1)} max={1} {...slot} sortable={false} onChange={(y) => setViz({ y })} />
          <EncodingSlot title="Comparison" fields={one(viz.counter_compare)} max={1} {...slot} sortable={false} onChange={(f) => setViz({ counter_compare: f[0] ?? null })} />
          <Section title="Row"><Select value={viz.counter_row} onChange={(v) => setViz({ counter_row: v })} className="w-full" options={[{ value: "first", label: "First row" }, { value: "last", label: "Last row" }]} /></Section>
        </>
      )}

      {viz.chart === "table" && <TableColumns viz={viz} columns={data?.columns ?? []} onPageSize={(page_size) => setViz({ page_size })} onChange={(columns) => { if (!widget.dataset_id && datasets[0]) onChange({ dataset_id: datasets[0].id, viz: { ...viz, columns } }); else setViz({ columns }); }} />}
      {viz.chart === "table" && !widget.dataset_id && (
        <Section title="Dataset"><Select value="" placeholder="Select a dataset" onChange={(v) => onChange({ dataset_id: v })} className="w-full" options={datasets.map((d) => ({ value: d.id, label: d.name }))} /></Section>
      )}

      {viz.chart === "pivot" && (
        <>
          <EncodingSlot title="Rows" fields={viz.pivot_rows} max={4} {...slot} aggregate={false} onChange={(f) => setViz({ pivot_rows: f })} />
          <EncodingSlot title="Columns" fields={viz.pivot_cols} max={2} {...slot} aggregate={false} onChange={(f) => setViz({ pivot_cols: f })} />
          <EncodingSlot title="Values" fields={viz.pivot_values} max={6} {...slot} sortable={false} onChange={(f) => setViz({ pivot_values: f })} />
          <Section title="Totals" action={<Switch checked={viz.pivot_totals} onChange={(v) => setViz({ pivot_totals: v })} label="Show totals" />} />
        </>
      )}

      {viz.chart === "sunburst" && (
        <>
          <EncodingSlot title="Levels (center ring first)" fields={viz.levels} max={3} {...slot} aggregate={false} sortable={false} onChange={(levels) => setViz({ levels })} />
          <EncodingSlot title="Size" fields={viz.y.slice(0, 1)} max={1} {...slot} sortable={false} onChange={(y) => setViz({ y })} />
        </>
      )}

      {viz.chart === "map" && (
        <>
          <Section title="Map type">
            <Select value={viz.map_mode} onChange={(v) => setViz({ map_mode: v })} className="w-full" aria-label="Map type"
              options={[{ value: "choropleth", label: "Choropleth (shaded regions)" }, { value: "points", label: "Point map (latitude and longitude)" }]} />
          </Section>
          {viz.map_mode === "choropleth" ? (
            <>
              <Section title="Regions">
                <Select value={viz.map_geometry} onChange={(v) => setViz({ map_geometry: v })} className="w-full" aria-label="Regions"
                  options={[{ value: "world", label: "World countries" }, { value: "us-states", label: "US states" }]} />
              </Section>
              <EncodingSlot title="Region" fields={one(viz.region)} max={1} {...slot} aggregate={false} sortable={false} onChange={(f) => setViz({ region: f[0] ?? null })}>
                <div className="text-[12px] text-[var(--muted)]">{viz.map_geometry === "world" ? "Country names or ISO codes (US, USA)." : "State names or two letter codes (CA, California)."}</div>
              </EncodingSlot>
              <EncodingSlot title="Value" fields={viz.y.slice(0, 1)} max={1} {...slot} sortable={false} onChange={(y) => setViz({ y })} />
              <Section title="Color scheme"><Select value={viz.color_scheme} onChange={(v) => setViz({ color_scheme: v })} options={SCHEMES} className="w-full" aria-label="Color scheme" /></Section>
            </>
          ) : (
            <>
              <EncodingSlot title="Latitude" fields={one(viz.lat)} max={1} {...slot} aggregate={false} sortable={false} onChange={(f) => setViz({ lat: f[0] ?? null })} />
              <EncodingSlot title="Longitude" fields={one(viz.lon)} max={1} {...slot} aggregate={false} sortable={false} onChange={(f) => setViz({ lon: f[0] ?? null })} />
              <EncodingSlot title="Label (optional)" fields={one(viz.region)} max={1} {...slot} aggregate={false} sortable={false} onChange={(f) => setViz({ region: f[0] ?? null })} />
              <EncodingSlot title="Size (optional)" fields={viz.y.slice(0, 1)} max={1} {...slot} aggregate={false} sortable={false} onChange={(y) => setViz({ y })} />
            </>
          )}
        </>
      )}

      {viz.chart !== "counter" && viz.chart !== "table" && viz.chart !== "pivot" && viz.chart !== "sunburst" && viz.chart !== "map" && (
        <>
          {spec.x && <EncodingSlot title={xTitle} fields={one(viz.x)} max={1} {...slot} aggregate={false} onChange={(f) => setViz({ x: f[0] ?? null })} />}
          {CARTESIAN.includes(viz.chart) && viz.chart !== "histogram" && (
            <div className="relative h-0 border-b border-[var(--divider)]">
              <div className="absolute inset-x-0 -top-3 flex justify-center">
                <IconButton label="Swap axes" icon={<ArrowUpDown />} size="sm" active={viz.swap_axes} className="bg-[var(--surface-1)]" onClick={() => setViz({ swap_axes: !viz.swap_axes })} />
              </div>
            </div>
          )}
          {spec.y !== "none" && (
            <EncodingSlot title={yTitle} fields={viz.y} max={spec.y === "many" ? 8 : 1} {...slot} aggregate={viz.chart !== "box"} sortable={false} onChange={(y) => setViz({ y })}>
              {viz.chart === "combo" && viz.y.map((y) => (
                <div key={y.field} className="mb-1 flex items-center gap-2">
                  <span className="min-w-0 flex-1 truncate text-[12px] text-[var(--muted)]">{y.label || y.field}</span>
                  <Select value={viz.series_kind[y.field] ?? "bar"} onChange={(v: SeriesKind) => setViz({ series_kind: { ...viz.series_kind, [y.field]: v } })} className="w-[110px] min-w-0" aria-label={`Draw ${y.field} as`}
                    options={[{ value: "bar", label: "Bar" }, { value: "line", label: "Line" }, { value: "area", label: "Area" }]} />
                </div>
              ))}
            </EncodingSlot>
          )}
          {spec.color !== "none" && (
            <EncodingSlot title={colorTitle} fields={one(viz.color)} max={1} {...slot} aggregate={viz.chart === "heatmap"} sortable={false} onChange={(f) => setViz({ color: f[0] ?? null })}>
              {(viz.chart === "heatmap" || viz.chart === "cohort") && <Select value={viz.color_scheme} onChange={(v) => setViz({ color_scheme: v })} options={SCHEMES} className="w-full" aria-label="Color scheme" />}
            </EncodingSlot>
          )}
          {spec.size && <EncodingSlot title={viz.chart === "cohort" ? "Cohort size (optional)" : "Size"} fields={one(viz.size)} max={1} {...slot} onChange={(f) => setViz({ size: f[0] ?? null })} />}
          {!PLAIN.includes(viz.chart) && <EncodingSlot title="Tooltip" fields={viz.tooltip} max={6} {...slot} sortable={false} onChange={(tooltip) => setViz({ tooltip })} />}
          {!PLAIN.includes(viz.chart) && <Section title="Labels" action={<Switch checked={viz.labels} onChange={(v) => setViz({ labels: v })} label="Show labels" />} />}
          {(viz.chart === "bar" || viz.chart === "area") && (
            <Section title="Stacking"><Select value={viz.stacking} onChange={(v) => setViz({ stacking: v })} className="w-full" options={[{ value: "grouped", label: viz.chart === "bar" ? "Grouped" : "Overlapping" }, { value: "stacked", label: "Stacked" }, { value: "percent", label: "100% stacked" }]} /></Section>
          )}
          {viz.chart === "histogram" && <Section title="Bins"><input type="number" min={2} max={100} value={viz.bins} onChange={(e) => setViz({ bins: Math.max(2, Math.min(100, Number(e.target.value) || 10)) })} className={PANEL_INPUT} aria-label="Number of bins" /></Section>}
          <EncodingSlot title="Facet" fields={one(viz.facet)} max={1} {...slot} aggregate={false} onChange={(f) => setViz({ facet: f[0] ?? null })} />
          <Section title="Axes and legend" collapsible defaultOpen={false}>
            <div className="flex flex-col gap-2">
              {AXIS_TITLES.includes(viz.chart) && (
                <>
                  <label className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">X axis title<input value={viz.x_title} onChange={(e) => setViz({ x_title: e.target.value })} className={PANEL_INPUT} /></label>
                  <label className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">Y axis title<input value={viz.y_title} onChange={(e) => setViz({ y_title: e.target.value })} className={PANEL_INPUT} /></label>
                  <div className="flex gap-2"><NumberField label="Y min" value={viz.y_min} onChange={(v) => setViz({ y_min: v })} /><NumberField label="Y max" value={viz.y_max} onChange={(v) => setViz({ y_max: v })} /></div>
                  <CheckRow checked={viz.y_log} onChange={(v) => setViz({ y_log: v })}>Logarithmic Y axis</CheckRow>
                </>
              )}
              {!PLAIN.includes(viz.chart) && (
                <div className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">Legend
                  <Select value={viz.legend} onChange={(v) => setViz({ legend: v })} className="w-full" options={[{ value: "auto", label: "Automatic" }, { value: "right", label: "Right" }, { value: "bottom", label: "Bottom" }, { value: "hidden", label: "Hidden" }]} />
                </div>
              )}
              {viz.y.length > 0 && !NO_SERIES_COLORS.includes(viz.chart) && (
                <div className="flex flex-col gap-1 text-[12px] text-[var(--muted)]">Series colors
                  {viz.y.map((y, i) => (
                    <label key={y.field} className="flex items-center gap-2 text-[13px] text-[var(--text)]">
                      <input type="color" value={viz.series_colors[y.label || y.field] ?? palette[i % palette.length]} onChange={(e) => setViz({ series_colors: { ...viz.series_colors, [y.label || y.field]: e.target.value } })} className="h-6 w-8 cursor-pointer rounded border border-[var(--border)] bg-transparent p-0" />
                      <span className="truncate">{y.label || y.field}</span>
                    </label>
                  ))}
                </div>
              )}
            </div>
          </Section>
        </>
      )}
    </>
  );
}
