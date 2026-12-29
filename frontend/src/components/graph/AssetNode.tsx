// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import { BadgeCheck, Lock, Plus } from "lucide-react";
import { cx, hueBg, hueColor, hueLine } from "@/components/shell";
import { styleOf } from "./kinds";
import type { Severity } from "./types";
import type { ExNode } from "./viewTypes";
import { NODE_H, NODE_W } from "./layout";

export type AssetData = { n: ExNode; selected: boolean; dim: boolean; focus: boolean; severity: Severity | null; onExpand: (id: string) => void };
export type AssetFlowNode = Node<AssetData, "asset">;
export type ClusterData = { label: string };
export type ClusterFlowNode = Node<ClusterData, "cluster">;

const RING: Record<Severity, string> = { breaks: "var(--err)", cascades: "var(--warn)", may_break: "var(--warn)", unverified: "var(--muted)" };

function subtitle(n: ExNode): string {
  if (n.kind === "column") return `Column of ${String(n.fqn ?? "").split(".").slice(-2, -1)[0] ?? ""}`;
  const schema = typeof n.props.schema === "string" ? n.props.schema : null;
  return schema ?? n.fqn ?? n.kind_label;
}

function AssetNodeView({ data }: NodeProps<AssetFlowNode>) {
  const { n, selected, dim, focus, severity, onExpand } = data;
  const { icon: Icon, hue } = styleOf(n.kind);
  const color = hueColor(hue);
  const ring = severity ? RING[severity] : selected ? "var(--accent)" : focus ? color : hueLine(hue);
  const glow = selected ? "0 0 0 1px var(--accent), 0 0 24px -4px var(--accent)" : severity ? `0 0 16px -4px ${ring}` : focus ? `0 0 18px -6px ${color}` : undefined;
  return (
    <div className={cx("relative flex items-center gap-2 rounded-lg border bg-[var(--panel)] px-2.5 transition-[opacity,box-shadow,border-color] duration-150", dim && "opacity-25", severity === "unverified" && "border-dashed")}
      style={{ width: NODE_W, height: NODE_H, borderColor: ring, boxShadow: glow, backgroundImage: `linear-gradient(110deg, ${hueBg(hue)}, transparent 70%)` }} title={n.fqn ?? n.name}>
      <span aria-hidden className="absolute inset-y-0 left-0 w-[3px] rounded-l-lg" style={{ background: color }} />
      <Handle type="target" position={Position.Left} className="!size-1.5 !border-0" style={{ background: color }} />
      <span className="grid size-8 shrink-0 place-items-center rounded-md" style={{ background: hueBg(hue), color, boxShadow: `inset 0 0 0 1px ${hueLine(hue)}` }}><Icon size={16} /></span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[13px] font-semibold leading-[18px]">{n.name}</span>
        <span className="block truncate text-[11px] leading-4 text-[var(--muted)]">{n.kind_label} · {subtitle(n)}</span>
      </span>
      {n.props.certified === true && <BadgeCheck size={14} className="shrink-0 text-[var(--ok)]" aria-label="Certified" />}
      {n.props.restricted === true && <Lock size={13} className="shrink-0 text-[var(--muted)]" aria-label="A data policy applies to you" />}
      {(n.more ?? 0) > 0 && (
        <button type="button" aria-label={`Show ${n.more} more related assets of ${n.name}`} title={`Show ${n.more} more`} onClick={(e) => { e.stopPropagation(); onExpand(n.id); }}
          className="nodrag nopan absolute right-1 top-1 inline-flex h-5 min-w-5 cursor-pointer items-center justify-center gap-0.5 rounded-full border border-[var(--accent-line)] bg-[var(--accent-bg)] px-1 text-[10px] text-[var(--accent-text)] hover:bg-[var(--selected)]">
          <Plus size={10} />{n.more}
        </button>
      )}
      <Handle type="source" position={Position.Right} className="!size-1.5 !border-0" style={{ background: color }} />
    </div>
  );
}

function ClusterView({ data }: NodeProps<ClusterFlowNode>) {
  return <div className="size-full rounded-xl border border-dashed border-[var(--divider)] bg-[var(--surface-1)]/50 px-3 py-1.5 text-[11px] font-medium uppercase tracking-wide text-[var(--muted)]">{data.label}</div>;
}

export const nodeTypes = { asset: AssetNodeView, cluster: ClusterView };
